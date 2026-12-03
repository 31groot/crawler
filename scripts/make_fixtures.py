"""Build small, safe test fixtures from captured raw responses.

usage: python scripts/make_fixtures.py output/<profile>/raw tests/fixtures [rich|photo_post]

For each chosen raw file it keeps only the queries the extractors read, drops `extensions`
(the 89% video-prefetch blob, unused), replaces the viewing account's own id/name with fake values,
and refuses to write if any session token or viewer value survives.
"""
import gzip
import json
import re
import sys
from pathlib import Path

from contrails.extractors import SCRIPT_RE, graphql_lines, viewer_identity

FAKE_ID, FAKE_NAME = "100000000000001", "Viewer Fixture"
# (source file, fixture name, query names kept for HTML)
PICKS = [
    ("reels/0000.html.gz", "reels_page.html.gz", ("ProfileCometHeaderQuery", "ProfileCometTopAppSectionQuery")),
    ("reels/0011.json.gz", "reels_0011.json.gz", ()),
    ("posts/0000.html.gz", "posts_page.html.gz", ("ProfileCometTimelineFeedQuery",)),
    ("posts/0010.json.gz", "posts_0010.json.gz", ()),
    ("about/0000.html.gz", "about_page.html.gz", ("ProfileCometAboutAppSectionQuery",)),
    ("photos/0000.html.gz", "photos_page.html.gz", ("ProfileCometTopAppSectionQuery",)),
]
# richer profile (100046911284829): verified, cover photo, bio, About details/contact
RICH_PICKS = [
    ("posts/0000.html.gz", "rich_header.html.gz", ("ProfileCometHeaderQuery", "ProfileCometTimelineListViewRootQuery")),
    ("posts/0011.json.gz", "rich_tiles_0011.json.gz", ()),
    ("about/0000.html.gz", "rich_about.html.gz", ("ProfileCometAboutAppSectionQuery",)),
    ("about_details/0000.html.gz", "rich_about_details.html.gz", ("ProfileCometAboutAppSectionQuery",)),
    ("about_contact/0000.html.gz", "rich_about_contact.html.gz", ("ProfileCometAboutAppSectionQuery",)),
]
# 61596767847159: a posts page containing a photo post (StoryAttachmentCoverPhotoStyleRenderer)
PHOTO_POST_PICKS = [("posts/0013.json.gz", "photo_post_0013.json.gz", ())]


def strip_extensions(o):
    if isinstance(o, dict):
        return {k: strip_extensions(v) for k, v in o.items() if k != "extensions"}
    if isinstance(o, list):
        return [strip_extensions(v) for v in o]
    return o


def tokens(html: str) -> list[str]:
    found = []
    for name in ("DTSGInitialData", "LSD", "DTSGInitData"):
        m = re.search(r'\["%s",\[\],\{"token":"([^"]+)"' % name, html)
        if m:
            found.append(m.group(1))
    return found


def main() -> None:
    raw, out = Path(sys.argv[1]), Path(sys.argv[2])
    picks = {"rich": RICH_PICKS, "photo_post": PHOTO_POST_PICKS}.get(sys.argv[3] if sys.argv[3:] else "", PICKS)
    out.mkdir(parents=True, exist_ok=True)
    html0 = next(gzip.decompress(p.read_bytes()).decode("utf-8", "replace") for p in sorted(raw.glob("*/*.html.gz")))
    viewer = viewer_identity(html0)
    if not viewer:
        raise SystemExit("viewer identity not found; refusing to build fixtures")
    secrets = [s for s in viewer if len(s) >= 4] + tokens(html0)
    replacements = [(s, FAKE_ID if s.isdigit() else FAKE_NAME) for s in viewer if len(s) >= 4]

    for src, name, queries in picks:
        data = gzip.decompress((raw / src).read_bytes()).decode("utf-8", "replace")
        if src.endswith(".json.gz"):
            text = "\n".join(json.dumps(strip_extensions(o)) for o in graphql_lines(data.encode()))
            meta = (raw / src.replace(".json.gz", ".meta.json")).read_text()
            (out / name.replace(".json.gz", ".meta.json")).write_text(meta)
        else:
            blocks = [b for b in SCRIPT_RE.findall(data)
                      if "RelayPrefetchedStreamCache" in b and any(f"adp_{q}" in b for q in queries)]
            text = "<!DOCTYPE html><html><body>" + "".join(
                f'<script type="application/json" data-sjs>{json.dumps(strip_extensions(json.loads(b)))}</script>'
                for b in blocks) + "</body></html>"
        for old, new in replacements:
            text = text.replace(old, new)
        leaked = [s[:4] + "…" for s in secrets if s in text] + [k for k in ("DTSGInitialData", '"LSD"', "jazoest") if k in text]
        if leaked:
            raise SystemExit(f"{name}: refusing to write, still contains {leaked}")
        (out / name).write_bytes(gzip.compress(text.encode(), compresslevel=9))
        print(f"{name:22} {len(text):>9} bytes raw -> {(out / name).stat().st_size:>8} gz")


if __name__ == "__main__":
    main()
