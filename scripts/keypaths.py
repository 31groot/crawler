"""Print the key paths of captured raw responses, for schema inspection.

usage: python scripts/keypaths.py output/<profile>/raw/<section> [--query SUBSTR] [--depth N] [--redact]

Decoding is shared with the extractors (contrails.extractors): GraphQL lines are merged with their
$defer$/$stream$ chunks; HTML pages yield their RelayPrefetchedStreamCache queries.
Lists show only their first element (with the list length). Keys starting with __module or
containing "tracking" are hidden. --redact swaps the viewing account's own id and name for <VIEWER>.
"""
import argparse
import gzip
import json
import re
from pathlib import Path

from contrails.extractors import decode, graphql_lines, viewer_identity

HIDE_RE = re.compile(r"^__module|tracking", re.I)


def skeleton(o, path: str, depth: int, max_depth: int, emit) -> None:
    if depth > max_depth:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if HIDE_RE.search(k):
                continue
            p = f"{path}.{k}"
            if isinstance(v, dict):
                emit(f"{p} {{{len(v)}}}")
                skeleton(v, p, depth + 1, max_depth, emit)
            elif isinstance(v, list):
                emit(f"{p} [{len(v)}]")
                if v:
                    skeleton(v[0], f"{p}[0]", depth + 1, max_depth, emit)
            else:
                emit(f"{p} = {json.dumps(v)[:80]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw_dir", type=Path)
    ap.add_argument("--query", default="", help="only queries whose name contains this")
    ap.add_argument("--depth", type=int, default=12)
    ap.add_argument("--redact", action="store_true")
    args = ap.parse_args()

    secrets: list[str] = []
    if args.redact:
        for html in sorted(args.raw_dir.parent.glob("*/*.html.gz")):
            secrets = viewer_identity(gzip.decompress(html.read_bytes()).decode("utf-8", "replace"))
            if secrets:
                break
        if not secrets:
            raise SystemExit("--redact: could not find the viewer identity in any captured HTML; refusing to print")

    def emit(line: str) -> None:
        for s in secrets:
            line = line.replace(s, "<VIEWER>")
        print(line)

    for f in sorted(args.raw_dir.iterdir()):
        if f.name.endswith(".json.gz"):
            meta = json.loads(f.with_name(f.name.removesuffix(".json.gz") + ".meta.json").read_text())
            name = meta.get("fb_api_req_friendly_name", "?")
            if args.query not in name:
                continue
            raw = gzip.decompress(f.read_bytes())
            lines = graphql_lines(raw)
            labels = sorted({(r.get("label") or "").split("$defer$")[-1] for r in lines if r.get("label")})
            emit(f"\n##### {f.name} graphql {name} doc_id={meta.get('doc_id')} lines={len(lines)} deferred_labels={labels}")
            emit(f"  variables keys: {sorted(json.loads(meta.get('variables', '{}')))}")
            for _, data in decode(name, raw):
                skeleton(data, "data", 0, args.depth, emit)
        elif f.name.endswith(".html.gz"):
            for name, data in decode("", gzip.decompress(f.read_bytes())):
                if args.query in name:
                    emit(f"\n##### {f.name} html-prefetch {name}")
                    skeleton(data, "data", 0, args.depth, emit)


if __name__ == "__main__":
    main()
