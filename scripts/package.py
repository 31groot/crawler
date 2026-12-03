"""Zip each crawled profile into dist/<profile>.zip, with dist/MANIFEST.json describing sizes and gaps.

usage: python scripts/package.py [--min-free-gb 1.0]

- raw/ is always excluded: raw responses contain the viewing (demo) account's own name and id.
- state.sqlite is excluded (resume bookkeeping only).
- media/ is included only while at least --min-free-gb would stay free after writing it; otherwise it is
  skipped and the manifest says so.
- Every zip is scanned for the viewing account's identity before it is kept.
"""
import argparse
import gzip
import json
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

OUT, DIST = Path("output"), Path("dist")
METADATA = ("profile.json", "reels.jsonl", "posts.jsonl", "photos.jsonl", "media_index.jsonl", "run_report.json")
STORED = {".mp4", ".jpg", ".jpeg", ".png", ".webp"}  # already compressed


def viewer_identity() -> list[str]:
    """The demo account's own id/name, from any captured page (CurrentUserInitialData)."""
    for html in sorted(OUT.glob("*/raw/*/*.html.gz")):
        m = re.search(r'\["CurrentUserInitialData",\[\],(\{.*?\}),\d+\]', gzip.decompress(html.read_bytes()).decode("utf-8", "replace"))
        if m:
            d = json.loads(m.group(1))
            vals = [str(d[k]) for k in ("USER_ID", "ACCOUNT_ID", "NAME", "SHORT_NAME") if d.get(k) and str(d[k]) != "0"]
            if vals:
                return [v for v in vals if len(v) >= 4]
    raise SystemExit("viewer identity not found in any raw page; refusing to package without a privacy check")


def dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-free-gb", type=float, default=1.0)
    args = ap.parse_args()
    secrets = viewer_identity()
    DIST.mkdir(exist_ok=True)
    manifest = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "excluded_everywhere": {
        "raw/": "contains the demo account's own name and id inside Facebook's responses",
        "state.sqlite": "resume bookkeeping only"}, "profiles": []}

    for prof in sorted(p for p in OUT.iterdir() if (p / "run_report.json").exists()):
        report = json.loads((prof / "run_report.json").read_text())
        media_bytes = dir_size(prof / "media")
        free = shutil.disk_usage(DIST).free
        include_media = media_bytes > 0 and free - media_bytes >= args.min_free_gb * 1e9
        files = [prof / n for n in METADATA if (prof / n).exists()]
        if include_media:
            files += sorted(f for f in (prof / "media").rglob("*") if f.is_file() and not f.name.endswith(".part"))
        dest = DIST / f"{prof.name}.zip"
        tmp = dest.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp, "w") as z:
            for f in files:
                z.write(f, f"{prof.name}/{f.relative_to(prof)}",
                        compress_type=zipfile.ZIP_STORED if f.suffix.lower() in STORED else zipfile.ZIP_DEFLATED)
        leaked = []  # privacy check on every text file actually written into the zip
        with zipfile.ZipFile(tmp) as z:
            for info in z.infolist():
                if info.filename.endswith((".json", ".jsonl")):
                    text = z.read(info).decode("utf-8", "replace")
                    leaked += [info.filename for s in secrets if s in text]
        if leaked:
            tmp.unlink()
            sys.exit(f"{prof.name}: viewer identity found in {sorted(set(leaked))}; zip not written")
        tmp.replace(dest)
        entry = {"profile": prof.name, "zip": str(dest), "zip_bytes": dest.stat().st_size, "files": len(files),
                 "status": report["status"], "complete": report["complete"], "last_stop_reason": report.get("last_stop_reason"),
                 "counts": report["counts"], "media_on_disk_bytes": media_bytes,
                 "media_included": include_media, "privacy_check": "passed"}
        if media_bytes and not include_media:
            entry["media_skipped_reason"] = (f"would leave {(free - media_bytes) / 1e9:.2f} GB free "
                                             f"(< {args.min_free_gb} GB floor); media stays in output/{prof.name}/media")
        manifest["profiles"].append(entry)
        print(f"{prof.name:18} {dest.stat().st_size / 1e6:8.1f} MB  files={len(files):4}  media={'yes' if include_media else 'no'}")

    (DIST / "MANIFEST.json").write_text(json.dumps(manifest, indent=2))
    print(f"free after packaging: {shutil.disk_usage(DIST).free / 1e9:.2f} GB")


if __name__ == "__main__":
    main()
