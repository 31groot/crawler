"""Extractors and store, tested on redacted real responses (built by scripts/make_fixtures.py)."""
import gzip
import json
from pathlib import Path

import pytest

from contrails.extractors import (decode, deep_merge, extract_about, extract_photos, extract_posts, extract_profile,
                                  extract_reels, item_ids, merge, parse_reduced)
from contrails.store import Store, rebuild

FX = Path(__file__).parent / "fixtures"


def load(name: str, query: str = "") -> list[tuple[str, dict]]:
    raw = gzip.decompress((FX / name).read_bytes())
    meta = FX / name.replace(".json.gz", ".meta.json")
    gql_name = json.loads(meta.read_text())["fb_api_req_friendly_name"] if meta.exists() and name.endswith(".json.gz") else ""
    return [(q, d) for q, d in decode(gql_name, raw) if query in q]


def only(name: str, query: str) -> dict:
    found = load(name, query)
    assert len(found) == 1, f"{query} not found exactly once in {name}"
    return found[0][1]


@pytest.mark.parametrize("text,want", [
    ("453K followers", 453000), ("0 following", 0), ("1.2M", 1200000), ("4.5K", 4500),
    ("28K", 28000), ("5", 5), ("1,234 likes", 1234), (7, 7), (None, None), ("no digits", None),
])
def test_parse_reduced(text, want):
    assert parse_reduced(text) == want


def test_merge_deep_merges_defer_and_appends_stream():
    results = [
        {"data": {"feed": {"edges": [{"node": {"id": "a", "media": [{"id": "m", "url": "u"}]}}]}}},
        {"label": "x$defer$y", "path": ["feed", "edges", 0, "node"], "data": {"media": [{"id": "m"}], "count": 3}},
        {"label": "x$stream$y", "path": ["feed", "edges", 1], "data": {"node": {"id": "b"}}},
    ]
    feed = merge(results)["feed"]
    assert feed["edges"][0]["node"] == {"id": "a", "media": [{"id": "m", "url": "u"}], "count": 3}  # url kept
    assert feed["edges"][1]["node"]["id"] == "b"


def test_deep_merge_replaces_scalars_and_mismatched_lists():
    d = {"a": 1, "l": [1, 2]}
    deep_merge(d, {"a": 2, "l": [3]})
    assert d == {"a": 2, "l": [3]}


def test_profile_from_header():
    p = extract_profile(only("reels_page.html.gz", "ProfileCometHeaderQuery"))
    assert (p["id"], p["name"]) == ("61596822062123", "Grand Nova Spring")
    assert (p["followers"], p["followers_text"], p["following"]) == (453000, "453K followers", 0)
    assert p["category"] == ["Personal blog"] and p["verified"] is False and p["cover_photo"] is None
    assert p["profile_picture"].startswith("https://scontent")
    assert {t["key"] for t in p["tabs"]} >= {"about", "reels_tab", "photos"}


def test_about():
    a = extract_about(only("about_page.html.gz", "ProfileCometAboutAppSectionQuery"))
    assert a["fields"] == [{"section": "directory_category", "field_type": "category", "text": "Personal blog"}]
    assert [s["name"] for s in a["subpages"]] == ["Category", "Details", "Contact info"]


def test_reels_first_page_from_html():
    reels = extract_reels(only("reels_page.html.gz", "ProfileCometTopAppSectionQuery"))
    assert len(reels) == 10 and len({r["id"] for r in reels}) == 10
    for r in reels:  # deferred chunks merged: counts present, and media not clobbered by partial chunks
        assert r["owner"]["id"] == "61596822062123"
        assert isinstance(r["reactions"], int) and isinstance(r["comments"], int) and r["shares"] is not None
        assert r["url"].startswith("https://www.facebook.com/reel/") and r["plays"] is not None
        v = r["media"][0]
        assert v["type"] == "video" and {p["quality"] for p in v["progressive"]} == {"SD", "HD"}
        assert v["dash_manifest"].startswith("<?xml") and v["duration_s"] > 0


def test_reels_last_page():
    (name, data), = load("reels_0011.json.gz")
    assert name == "ProfileCometAppCollectionReelsRendererPaginationQuery"
    reels = extract_reels(data)
    assert len(reels) == 1 and reels[0]["created_at"].startswith("20")
    assert data["node"]["aggregated_fb_shorts"]["page_info"]["has_next_page"] is False


def test_posts_page_with_stream_chunks():
    (_, data), = load("posts_0010.json.gz")
    posts = extract_posts(data)
    assert len(posts) == 3  # 1 root edge + 2 $stream$ edges
    for p in posts:
        assert p["text"] and p["owner"]["id"] == "61596822062123"
        assert sum(p["reactions_by_type"].values()) == p["reactions"]
        assert isinstance(p["comments"], int) and isinstance(p["shares"], int)
        assert p["media"][0]["type"] == "video" and p["media"][0]["progressive"]


def test_posts_first_page_from_html():
    posts = extract_posts(only("posts_page.html.gz", "ProfileCometTimelineFeedQuery"))
    assert len(posts) == 1 and posts[0]["reactions"] is not None


def test_photos():
    photos = extract_photos(only("photos_page.html.gz", "ProfileCometTopAppSectionQuery"))
    assert len(photos) == 1
    m = photos[0]["media"][0]
    assert (photos[0]["id"], m["width"], m["height"]) == ("122098068897560735", 1290, 1290)
    assert m["url"].startswith("https://scontent")


def test_extractors_ignore_unrelated_queries():
    for name, data in load("reels_page.html.gz", "ProfileCometHeaderQuery"):
        assert extract_reels(data) == extract_posts(data) == extract_photos(data) == []


def test_item_ids_counts_across_kinds():
    assert len(item_ids(load("reels_0011.json.gz") + load("posts_0010.json.gz"))) == 4


def test_store_append_dedupes(tmp_path):
    s = Store(tmp_path)
    assert s.append("posts", [{"id": "1"}, {"id": "2"}, {"id": "1"}]) == 2
    assert s.append("posts", [{"id": "2"}, {"id": "3"}]) == 1
    assert [json.loads(line)["id"] for line in (tmp_path / "posts.jsonl").read_text().splitlines()] == ["1", "2", "3"]


def test_rebuild_from_raw_layout(tmp_path):
    raw = tmp_path / "raw" / "reels"
    raw.mkdir(parents=True)
    for name, target in (("reels_page.html.gz", "0000.html.gz"), ("reels_0011.json.gz", "0001.json.gz")):
        (raw / target).write_bytes((FX / name).read_bytes())
    (raw / "0001.meta.json").write_text((FX / "reels_0011.meta.json").read_text())
    assert rebuild(tmp_path) == {"reels": 11, "posts": 0, "photos": 0, "profile": 1}
    assert rebuild(tmp_path)["reels"] == 11  # idempotent: rebuilt, not appended twice
    assert json.loads((tmp_path / "profile.json").read_text())["name"] == "Grand Nova Spring"


class _Frame:
    parent_frame = None


class _Req:
    resource_type, frame = "xhr", _Frame()
    post_data = "fb_api_req_friendly_name=ProfileCometTimelineFeedRefetchQuery&doc_id=1&variables=%7B%7D&fb_dtsg=SECRET"

    async def all_headers(self) -> dict:
        return {"content-type": "application/x-www-form-urlencoded", "x-fb-lsd": "tok", "cookie": "c_user=1"}


class _Resp:
    url, status, request = "https://www.facebook.com/api/graphql/", 200, _Req()

    def __init__(self, body: bytes):
        self._body = body

    async def body(self) -> bytes:
        return self._body


def test_capture_saves_raw_then_counts_items(tmp_path):
    import asyncio
    from contrails.capture import Capture
    from contrails.ratelimit import RunLog
    body = gzip.decompress((FX / "posts_0010.json.gz").read_bytes())
    cap = Capture(tmp_path, RunLog(tmp_path / "log.jsonl"))
    cap.set_section("posts")
    cap.recording = True
    asyncio.run(cap._on_response(_Resp(body)))
    assert gzip.decompress((tmp_path / "raw/posts/0000.json.gz").read_bytes()) == body  # byte-exact raw
    assert "SECRET" not in (tmp_path / "raw/posts/0000.meta.json").read_text()
    assert len(cap.item_ids) == 3 and cap.stop_reason is None
    assert len((tmp_path / "posts.jsonl").read_text().splitlines()) == 3  # records appended live
    res = cap.results[None]  # keyed by the request's cursor (none in this fake request)
    assert res.new_items == 3 and res.has_next is True and res.end_cursor
    t = cap.templates["ProfileCometTimelineFeedRefetchQuery"]  # replay template, memory only
    assert t["headers"] == {"content-type": "application/x-www-form-urlencoded", "x-fb-lsd": "tok"}  # no cookie
    assert not any("SECRET" in p.read_text(errors="ignore") for p in tmp_path.rglob("*.json"))


def test_rich_profile_header():
    p = extract_profile(only("rich_header.html.gz", "ProfileCometHeaderQuery"))
    assert (p["name"], p["verified"], p["followers"], p["followers_text"]) == ("Johnny Valentine", True, 8_000_000, "8M followers")
    c = p["cover_photo"]
    assert c["id"] == "1317772393129791" and c["url"].startswith("https://scontent") and c["width"] == 640
    assert c["page_url"].startswith("https://www.facebook.com/photo/") and c["focus"]["x"] == 0.5
    assert p["category"] == ["Musician/band"]


def test_rich_about_merges_overview_details_contact():
    from contrails.extractors import merge_about
    pages = [extract_about(only(f"rich_{n}.html.gz", "ProfileCometAboutAppSectionQuery"))
             for n in ("about", "about_details", "about_contact")]
    a = merge_about(pages)
    assert a["bio"].startswith("I create music")
    assert [f["field_type"] for f in a["fields"]] == ["bio", "ratings", "address", "business_hours", "business_messenger"]
    assert [s["name"] for s in a["subpages"]] == ["Intro", "Category", "Details", "Links", "Contact info"]


def test_rich_tiles_links_and_photos():
    from contrails.extractors import EXTRACTORS, extract_links, extract_tile_photos
    links = extract_links(only("rich_header.html.gz", "ProfileCometTimelineListViewRootQuery"))
    assert links == ["https://hoo.be/johnnyvalentinee", "https://staryo.com/johnnyvalentine/message"]
    (_, tiles), = load("rich_tiles_0011.json.gz")
    photos = extract_tile_photos(tiles)
    assert len(photos) == 9 and photos[0]["id"] == "1689867469253613"
    m = photos[0]["media"][0]
    assert (m["width"], m["height"]) == (896, 1200) and m["url"].startswith("https://scontent")
    assert len(EXTRACTORS["photos"](tiles)) == 9  # tile photos flow into photos.jsonl


def test_photo_post_media_is_low_res():
    (_, data), = load("photo_post_0013.json.gz")
    posts = {p["id"]: p for p in extract_posts(data)}
    p = posts["122103340245558928"]
    m = p["media"][0]
    assert m == {"type": "photo", "id": "122103340245558928", "url": m["url"], "width": 526, "height": 701,
                 "full_width": 1086, "full_height": 1448, "page_url": m["page_url"], "low_res": True}
    assert m["url"].startswith("https://scontent") and m["page_url"].startswith("https://www.facebook.com/photo/")
    assert "unverified" not in m
