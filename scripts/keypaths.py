"""Print the key paths of captured raw responses, for schema inspection (Phase 2).

usage: python scripts/keypaths.py output/<profile>/raw/<section> [--query SUBSTR] [--depth N] [--redact]

Decodes both raw formats:
  NNNN.json.gz  GraphQL: one root object plus deferred {label, path, data} lines, merged at `path`
  NNNN.html.gz  page HTML: RelayPrefetchedStreamCache entries inside <script type="application/json">
Lists show only their first element (with the list length). Keys starting with __module or
containing "tracking" are hidden. --redact swaps the viewing account's own id and name for <VIEWER>.
"""
import argparse
import gzip
import json
import re
from collections import defaultdict
from pathlib import Path

SCRIPT_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)
HIDE_RE = re.compile(r"^__module|tracking", re.I)


def graphql_lines(path: Path) -> list[dict]:
    out = []
    for line in gzip.decompress(path.read_bytes()).decode("utf-8", "replace").splitlines():
        line = line.removeprefix("for (;;);").strip()
        if line:
            out.append(json.loads(line))
    return out


def _prefetch_entries(o, out: list) -> None:
    if isinstance(o, list):
        if len(o) >= 4 and o[0] == "RelayPrefetchedStreamCache" and isinstance(o[3], list):
            out.append(o[3])
            return
        for v in o:
            _prefetch_entries(v, out)
    elif isinstance(o, dict):
        for v in o.values():
            _prefetch_entries(v, out)


def html_queries(path: Path) -> dict[str, list[dict]]:
    """query name -> list of results (root first, then deferred), as embedded in the page."""
    html = gzip.decompress(path.read_bytes()).decode("utf-8", "replace")
    by_query: dict[str, list[dict]] = defaultdict(list)
    for block in SCRIPT_RE.findall(html):
        entries: list = []
        _prefetch_entries(json.loads(block), entries)
        for key, payload in entries:
            name = re.sub(r"_[0-9a-f]{16,}$", "", key).removeprefix("adp_")
            result = (payload.get("__bbox") or {}).get("result")
            if result:
                by_query[name].append(result)
    return by_query


def viewer_identity(path: Path) -> list[str]:
    """The viewing account's own id/name values from CurrentUserInitialData, for redaction."""
    html = gzip.decompress(path.read_bytes()).decode("utf-8", "replace")
    m = re.search(r'\["CurrentUserInitialData",\[\],(\{.*?\}),\d+\]', html)
    if not m:
        return []
    d = json.loads(m.group(1))
    return [str(d[k]) for k in ("USER_ID", "ACCOUNT_ID", "NAME", "SHORT_NAME") if d.get(k) and str(d[k]) != "0"]


def merge(results: list[dict]) -> dict:
    """Merge chunks into the root result's data: $defer$ chunks update the object at `path`,
    $stream$ chunks fill list slot path[-1] (appending when it is the next index)."""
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
                target.update(r["data"])
    return root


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
            secrets = viewer_identity(html)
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
            meta = json.loads(f.with_name(f.name.replace(".json.gz", ".meta.json")).read_text())
            name = meta.get("fb_api_req_friendly_name", "?")
            if args.query not in name:
                continue
            lines = graphql_lines(f)
            labels = sorted({(r.get("label") or "").split("$defer$")[-1] for r in lines if r.get("label")})
            emit(f"\n##### {f.name} graphql {name} doc_id={meta.get('doc_id')} lines={len(lines)} deferred_labels={labels}")
            emit(f"  variables keys: {sorted(json.loads(meta.get('variables', '{}')))}")
            skeleton(merge(lines), "data", 0, args.depth, emit)
        elif f.name.endswith(".html.gz"):
            for name, results in html_queries(f).items():
                if args.query not in name:
                    continue
                emit(f"\n##### {f.name} html-prefetch {name} results={len(results)}")
                skeleton(merge(results), "data", 0, args.depth, emit)


if __name__ == "__main__":
    main()
