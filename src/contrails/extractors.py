"""Pure functions: raw Facebook responses -> records. Every path used here is documented in docs/SCHEMA.md.

Decoding (bytes/str -> merged JSON) and extraction (merged JSON -> records) are both side-effect free.
Only load_responses() touches the filesystem, to read the raw/ folder.
"""
import gzip
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCRIPT_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)

# ---------- decoding (SCHEMA.md §1) ----------


def graphql_lines(body: bytes) -> list[dict]:
    """A GraphQL body: one JSON object per line, sometimes prefixed with 'for (;;);'."""
    out = []
    for line in body.decode("utf-8", "replace").splitlines():
        line = line.removeprefix("for (;;);").strip()
        if line:
            out.append(json.loads(line))
    return out


def _prefetch_entries(o: Any, out: list) -> None:
    if isinstance(o, list):
        if len(o) >= 4 and o[0] == "RelayPrefetchedStreamCache" and isinstance(o[3], list):
            out.append(o[3])
            return
        for v in o:
            _prefetch_entries(v, out)
    elif isinstance(o, dict):
        for v in o.values():
            _prefetch_entries(v, out)


def html_queries(html: str) -> dict[str, list[dict]]:
    """Query name -> results (root and deferred/stream chunks) prefetched into the page HTML."""
    by_query: dict[str, list[dict]] = {}
    for block in SCRIPT_RE.findall(html):
        if "RelayPrefetchedStreamCache" not in block:
            continue
        entries: list = []
        _prefetch_entries(json.loads(block), entries)
        for key, payload in entries:
            name = re.sub(r"_[0-9a-f]{16,}$", "", key).removeprefix("adp_")
            result = (payload.get("__bbox") or {}).get("result")
            if result:
                by_query.setdefault(name, []).append(result)
    return by_query


def viewer_identity(html: str) -> list[str]:
    """The logged-in viewer's own id/name (CurrentUserInitialData), for redaction."""
    m = re.search(r'\["CurrentUserInitialData",\[\],(\{.*?\}),\d+\]', html)
    if not m:
        return []
    d = json.loads(m.group(1))
    return [str(d[k]) for k in ("USER_ID", "ACCOUNT_ID", "NAME", "SHORT_NAME") if d.get(k) and str(d[k]) != "0"]


def deep_merge(dst: dict, src: dict) -> None:
    """Relay fragments add fields to the same records: merge nested dicts (and same-length lists) instead of replacing."""
    for k, v in src.items():
        old = dst.get(k)
        if isinstance(old, dict) and isinstance(v, dict):
            deep_merge(old, v)
        elif isinstance(old, list) and isinstance(v, list) and len(old) == len(v):
            for i, (a, b) in enumerate(zip(old, v)):
                if isinstance(a, dict) and isinstance(b, dict):
                    deep_merge(a, b)
                else:
                    old[i] = b
        else:
            dst[k] = v


def merge(results: list[dict]) -> dict:
    """Root data with $defer$ chunks merged at `path` and $stream$ chunks filling list slot path[-1]."""
    roots = [r for r in results if not r.get("path")]
    root = json.loads(json.dumps(roots[0].get("data") or {})) if roots else {}
    for r in results:
        if not r.get("path") or not isinstance(r.get("data"), dict):
            continue
        *parents, last = r["path"]
        node = root
        try:
            for step in parents:
                node = node[step]
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(node, list) and isinstance(last, int) and last == len(node):
            node.append(json.loads(json.dumps(r["data"])))
        elif isinstance(node, (list, dict)):
            try:
                target = node[last]
            except (KeyError, IndexError, TypeError):
                continue
            if isinstance(target, dict):
                deep_merge(target, json.loads(json.dumps(r["data"])))
    return root


def decode(name: str, raw: bytes) -> list[tuple[str, dict]]:
    """(query name, merged data) pairs from one raw file's bytes. `name` is the GraphQL friendly name or ''."""
    if raw[:1] == b"<" or b"<html" in raw[:2000]:
        return [(q, merge(res)) for q, res in html_queries(raw.decode("utf-8", "replace")).items()]
    return [(name, merge(graphql_lines(raw)))]


def load_responses(raw_root: Path) -> Iterator[tuple[str, dict]]:
    """Every captured response under output/<profile>/raw/, all sections, in capture order."""
    for f in sorted(raw_root.glob("*/*.gz")):
        name = ""
        if f.name.endswith(".json.gz"):
            meta = f.with_name(f.name.removesuffix(".json.gz") + ".meta.json")
            name = json.loads(meta.read_text()).get("fb_api_req_friendly_name", "") if meta.exists() else ""
        yield from decode(name, gzip.decompress(f.read_bytes()))


# ---------- helpers ----------


def dig(o: Any, *path: Any) -> Any:
    for k in path:
        if isinstance(o, dict):
            o = o.get(k)
        elif isinstance(o, list) and isinstance(k, int) and -len(o) <= k < len(o):
            o = o[k]
        else:
            return None
    return o


def find_all(o: Any, key: str) -> Iterator[Any]:
    """Every value stored under `key`, anywhere in the tree."""
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                yield v
            yield from find_all(v, key)
    elif isinstance(o, list):
        for v in o:
            yield from find_all(v, key)


_REDUCED = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([KMB])?(?![a-z])", re.I)


def parse_reduced(text: Any) -> int | None:
    """'453K followers' -> 453000, '1.2M' -> 1200000, '5' -> 5. Facebook rounds these, so they are approximate."""
    if isinstance(text, int):
        return text
    m = _REDUCED.search(str(text)) if text is not None else None
    if not m:
        return None
    mult = {"K": 1e3, "M": 1e6, "B": 1e9}.get((m.group(2) or "").upper(), 1)
    return int(round(float(m.group(1).replace(",", "")) * mult))


def iso(ts: Any) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if isinstance(ts, (int, float)) else None


def links(message: Any) -> list[str]:
    out = []
    for r in dig(message, "ranges") or []:
        url = dig(r, "entity", "external_url") or dig(r, "entity", "web_link", "url")
        if url and url not in out:
            out.append(url)
    return out


def owner(actor: Any) -> dict:
    return {"id": dig(actor, "id"), "name": dig(actor, "name"), "url": dig(actor, "url")}


def video(m: dict) -> dict:
    """SCHEMA.md §4: video fields shared by reels and video attachments of posts."""
    res = dig(m, "videoDeliveryResponseFragment", "videoDeliveryResponseResult") or {}
    return {
        "type": "video",
        "id": m.get("id"),
        "url": m.get("permalink_url"),
        "duration_s": m.get("length_in_second"),
        "width": m.get("width"),
        "height": m.get("height"),
        "thumbnail": dig(m, "preferred_thumbnail", "image", "uri") or dig(m, "thumbnailImage", "uri"),
        "progressive": [{"quality": dig(p, "metadata", "quality"), "url": p["progressive_url"]}
                        for p in res.get("progressive_urls") or [] if p.get("progressive_url")],
        "dash_manifest": dig(res, "dash_manifests", 0, "manifest_xml"),
    }


def attachment_media(a: dict) -> dict:
    m = dig(a, "styles", "attachment", "media") or a.get("media") or {}
    if m.get("__typename") == "Video":
        return video(m)
    if m.get("__typename") == "Photo" and dig(m, "photo_image", "uri"):
        # SCHEMA.md §5b: the only image URL in a photo post is the feed-size photo_image (~526 px wide);
        # viewer_image carries the full size but no URL, so the file is flagged low_res.
        return {"type": "photo", "id": m.get("id"), "url": dig(m, "photo_image", "uri"),
                "width": dig(m, "photo_image", "width"), "height": dig(m, "photo_image", "height"),
                "full_width": dig(m, "viewer_image", "width"), "full_height": dig(m, "viewer_image", "height"),
                "page_url": m.get("url"), "low_res": True}
    # shortcut: only video and photo attachments are verified (SCHEMA.md §5); others keep type + id until a sample exists.
    return {"type": (m.get("__typename") or "unknown").lower(), "id": m.get("id"), "unverified": True}


# ---------- extractors ----------


def extract_reels(data: dict) -> list[dict]:
    """SCHEMA.md §4."""
    out = []
    for conn in find_all(data, "aggregated_fb_shorts"):
        for e in dig(conn, "edges") or []:
            s = dig(e, "profile_reel_node", "node") or {}
            if not s.get("post_id"):
                continue
            m = dig(s, "attachments", 0, "media") or {}
            shares = dig(s, "feedback", "share_count_reduced")
            out.append({
                "id": s["post_id"],
                "kind": "reel",
                "url": m.get("permalink_url"),
                "created_time": s.get("creation_time"),
                "created_at": iso(s.get("creation_time")),
                "text": dig(s, "message", "text"),
                "links": links(s.get("message")),
                "owner": owner(dig(s, "actors", 0) or m.get("owner")),
                "reactions": dig(s, "fb_reel_react_button", "story", "feedback", "unified_reactors", "count"),
                "comments": dig(s, "feedback", "total_comment_count"),
                "shares": parse_reduced(shares),
                "shares_text": shares,
                "plays": parse_reduced(m.get("play_count_reduced")),
                "plays_text": m.get("play_count_reduced"),
                "audio": {"title": m.get("track_title"), "id": dig(m, "soundtrack_info", "id")},
                "media": [video(m)] if m else [],
            })
    return out


def extract_posts(data: dict) -> list[dict]:
    """SCHEMA.md §5."""
    out = []
    for conn in find_all(data, "timeline_list_feed_units"):
        for e in dig(conn, "edges") or []:
            p = dig(e, "node") or {}
            if p.get("__typename") != "Story" or not p.get("post_id"):
                continue
            story = dig(p, "comet_sections", "content", "story") or {}
            fb = dig(p, "comet_sections", "feedback", "story", "story_ufi_container", "story",
                     "feedback_context", "feedback_target_with_context") or {}
            ar = dig(fb, "comet_ufi_summary_and_actions_renderer", "feedback") or {}
            renderers = {r.get("__typename"): r.get("feedback") or {} for r in ar.get("adaptive_ufi_action_renderers") or []}
            out.append({
                "id": p["post_id"],
                "kind": "post",
                "url": p.get("permalink_url"),
                "created_time": p.get("creation_time"),
                "created_at": iso(p.get("creation_time")),
                "text": dig(story, "message", "text"),
                "links": links(story.get("message")),
                "owner": owner(dig(story, "actors", 0) or dig(p, "feedback", "owning_profile")),
                "reactions": dig(renderers.get("UFIStoryReactActionRenderer"), "reaction_count", "count"),
                "reactions_by_type": {dig(t, "node", "localized_name"): t.get("reaction_count")
                                      for t in dig(ar, "top_reactions", "edges") or []},
                "comments": dig(fb, "comment_rendering_instance", "comments", "total_count"),
                "shares": dig(renderers.get("XFBUFIAdaptiveShareActionRenderer"), "share_count", "count"),
                "media": [attachment_media(a) for a in p.get("attachments") or []],
            })
    return out


def extract_photos(data: dict) -> list[dict]:
    """SCHEMA.md §6."""
    out = []
    for conn in find_all(data, "pageItems"):
        for e in dig(conn, "edges") or []:
            item = dig(e, "node") or {}
            ph = item.get("node") or {}
            if ph.get("__typename") != "Photo" or not ph.get("id"):
                continue
            img = ph.get("viewer_image") or {}
            out.append({
                "id": ph["id"],
                "kind": "photo",
                "url": item.get("url"),
                "caption": ph.get("accessibility_caption"),
                "media": [{"type": "photo", "id": ph["id"], "url": img.get("uri") or dig(item, "image", "uri"),
                           "width": img.get("width"), "height": img.get("height")}],
            })
    return out


def _tile_sections(data: dict, kind: str) -> Iterator[dict]:
    for ts in find_all(data, "profile_tile_sections"):
        for e in dig(ts, "edges") or []:
            if dig(e, "node", "profile_tile_section_type") == kind:
                yield e["node"]


def extract_tile_photos(data: dict) -> list[dict]:
    """SCHEMA.md §6b: the PHOTOS intro tile (profile_tile_items.nodes[].node, __typename Photo)."""
    out = []
    for tile in _tile_sections(data, "PHOTOS"):
        for items in find_all(tile, "profile_tile_items"):
            for n in dig(items, "nodes") or []:
                ph = n.get("node") or {}
                if ph.get("__typename") != "Photo" or not ph.get("id"):
                    continue
                img = ph.get("viewer_image") or {}
                out.append({"id": ph["id"], "kind": "photo", "url": f"https://www.facebook.com/photo/?fbid={ph['id']}",
                            "caption": ph.get("accessibility_caption"),
                            "media": [{"type": "photo", "id": ph["id"], "url": img.get("uri"),
                                       "width": img.get("width"), "height": img.get("height")}]})
    return out


def extract_links(data: dict) -> list[str]:
    """SCHEMA.md §3: external links from the LINKS intro tile."""
    out: list[str] = []
    for tile in _tile_sections(data, "LINKS"):
        for url in find_all(tile, "external_url"):
            if isinstance(url, str) and url not in out:
                out.append(url)
    return out


def extract_about(data: dict) -> dict:
    """SCHEMA.md §3, ProfileCometAboutAppSectionQuery."""
    sec = dig(data, "user", "about_app_sections", "nodes", 0) or {}
    fields = []
    for c in dig(sec, "activeCollections", "nodes") or []:
        for s in dig(c, "style_renderer", "profile_field_sections") or []:
            for f in dig(s, "profile_fields", "nodes") or []:
                fields.append({"section": s.get("field_section_type"), "field_type": f.get("field_type"),
                               "text": dig(f, "title", "text")})
    subpages = [{"name": n.get("name"), "url": n.get("url")} for n in dig(sec, "all_collections", "nodes") or []]
    return {"fields": fields, "subpages": subpages}


def about_subpage_url(subpages: list[dict], which: str) -> str | None:
    """URL of the About 'details' or 'contact' sub-page, chosen by link name from the overview."""
    names = [(s.get("name") or "", s.get("url")) for s in subpages if s.get("url")]
    if which == "contact":
        return next((u for n, u in names if "contact" in n.lower()), None)
    return (next((u for n, u in names if "detail" in n.lower() and "contact" not in n.lower()), None)
            or next((u for n, u in names if "basic info" in n.lower()), None))


def cover_photo(c: Any) -> dict | None:
    """SCHEMA.md §3: null when the profile has no cover."""
    if not isinstance(c, dict) or not dig(c, "photo", "id"):
        return None
    return {"id": dig(c, "photo", "id"), "url": dig(c, "photo", "image", "uri"),
            "width": dig(c, "photo", "image", "width"), "height": dig(c, "photo", "image", "height"),
            "page_url": dig(c, "photo", "url"), "focus": c.get("focus")}


def merge_about(pages: list[dict]) -> dict:
    """Combine the fields of every About page (overview, details, contact), keeping first-seen order."""
    fields, seen, subpages = [], set(), []
    for a in pages:
        for f in a["fields"]:
            key = (f["section"], f["field_type"], f["text"])
            if key not in seen:
                seen.add(key)
                fields.append(f)
        subpages = subpages or a["subpages"]
    bio = next((f["text"] for f in fields if f["field_type"] == "bio"), None)
    return {"bio": bio, "fields": fields, "subpages": subpages}


def extract_profile(header: dict) -> dict:
    """SCHEMA.md §3, ProfileCometHeaderQuery."""
    u = dig(header, "user", "profile_header_renderer", "user") or {}
    pu = dig(u, "header_top_row", "profile_user") or {}
    social = [dig(c, "text", "text") for c in dig(pu, "profile_social_context", "content") or []]
    followers = next((s for s in social if s and "follower" in s.lower()), None)
    following = next((s for s in social if s and "following" in s.lower()), None)
    return {
        "id": u.get("id"),
        "name": u.get("name"),
        "url": u.get("url"),
        "profile_picture": dig(u, "profilePicLarge", "uri"),
        "profile_photo_page": dig(u, "profilePhoto", "url"),
        "cover_photo": cover_photo(u.get("cover_photo")),
        "followers": parse_reduced(followers),
        "followers_text": followers,
        "following": parse_reduced(following),
        "following_text": following,
        "category": [t for e in dig(pu, "profile_intro_card", "context_items", "edges") or []
                     if (t := dig(e, "node", "short_title", "text"))],
        "verified": u.get("show_verified_badge_on_profile"),
        "tabs": [{"key": dig(e, "node", "tab_key"), "name": dig(e, "node", "name"), "url": dig(e, "node", "url")}
                 for e in dig(u, "profile_tabs", "profile_user", "timeline_nav_app_sections", "edges") or []],
    }


EXTRACTORS = {"reels": extract_reels, "posts": extract_posts,
              "photos": lambda data: extract_photos(data) + extract_tile_photos(data)}


def item_ids(responses: list[tuple[str, dict]]) -> set[str]:
    """Ids of every reel/post/photo in these responses (used for the --max-items cap)."""
    return {r["id"] for _, data in responses for fn in EXTRACTORS.values() for r in fn(data)}


# ---------- pagination (SCHEMA.md §7-8) ----------

PAGINATION_QUERY = {
    "reels": "ProfileCometAppCollectionReelsRendererPaginationQuery",
    "posts": "ProfileCometTimelineFeedRefetchQuery",
}
_CONNECTION = {"reels": "aggregated_fb_shorts", "posts": "timeline_list_feed_units", "photos": "pageItems"}


def page_info(section: str, data: dict) -> dict | None:
    """The last {end_cursor, has_next_page} of this section's connection in a response, if any."""
    key = _CONNECTION.get(section)
    found = None
    for conn in find_all(data, key) if key else ():
        pi = dig(conn, "page_info")
        if isinstance(pi, dict) and "has_next_page" in pi:
            found = {"end_cursor": pi.get("end_cursor"), "has_next_page": bool(pi["has_next_page"])}
    return found
