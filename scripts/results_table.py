"""Print the README results table from output/*/run_report.json and dist/MANIFEST.json.

usage: python scripts/results_table.py [--not-run-reason TEXT]
Every task profile gets a row. Incomplete ones say why; profiles never crawled say so.
"""
import argparse
import json
from pathlib import Path

# the 8 task profiles (docs/ASSIGNMENT.md), by output folder name
TASK = ["TinyTrouble3", "digitalsophiaaa", "61596767847159", "Alexander.Blake5p", "61596822062123",
        "alexnazarovfilm", "100046911284829", "61595419017309"]
CORE = ("reels", "posts", "photos", "about")


PLAIN = {"running": "paused at page cap (resumable)", "stopped": "stopped (resumable)",
         "stalled": "stalled (resumable)", "blocked": "blocked by a guard page",
         "no_progress": "scroll added nothing (end not confirmed)",
         "not checkpointed": "loaded before checkpoints existed (end not confirmed)"}


def why_partial(r: dict) -> str:
    secs = r["sections"]
    by_state: dict[str, list[str]] = {}
    for s, v in secs.items():
        if v.get("end_of_feed") or v.get("status") == "done":
            continue
        by_state.setdefault(PLAIN.get(v.get("status"), v.get("status")), []).append(s)
    parts = [f"{', '.join(ss)}: {state}" for state, ss in by_state.items()]
    missing = [s for s in CORE if s not in secs]
    if missing:
        parts.append("not crawled: " + ", ".join(missing))
    stop = r.get("last_stop_reason")
    if stop and stop != "finished":
        parts.append(f"last stop: {stop}")
    return "; ".join(parts) or "–"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--not-run-reason", default="not started: crawling stopped by the operator on 2026-12-03 "
                                                "(low disk space)")
    args = ap.parse_args()
    manifest = {}
    if Path("dist/MANIFEST.json").exists():
        manifest = {p["profile"]: p for p in json.loads(Path("dist/MANIFEST.json").read_text())["profiles"]}

    print("| Profile | Status | Reels | Posts | Photos | Bio / cover | End of feed reached | Incomplete because | Media | Zip |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for name in TASK + sorted(p.name for p in Path("output").iterdir() if p.is_dir() and p.name not in TASK):
        f = Path("output") / name / "run_report.json"
        if not f.exists():
            print(f"| `{name}` | **not run** | – | – | – | – | – | {args.not_run_reason} | – | – |")
            continue
        r = json.loads(f.read_text())
        c, a, m = r["counts"], r.get("about") or {}, r.get("media")
        eof = ", ".join(k for k, v in r["sections"].items() if v.get("end_of_feed")) or "none yet"
        status = "complete" if r["complete"] else f"**partial** ({r['status']})"
        media = f"{m['ok']}/{m['files']} files, {round(m['bytes'] / 1e6)} MB" if m else "not downloaded"
        z = manifest.get(name)
        zipped = ("–" if not z else f"{z['zip_bytes'] / 1e6:.1f} MB, " +
                  ("with media" if z["media_included"] else "metadata only" + (" (media skipped: disk)" if z.get("media_skipped_reason") else "")))
        extra = "" if name in TASK else " (extra: schema capture, not a task profile)"
        print(f"| `{name}`{extra} | {status} | {c['reels']} | {c['posts']} | {c['photos']} "
              f"| {'yes' if a.get('bio') else 'no'} / {'yes' if a.get('cover_photo') else 'no'} | {eof} "
              f"| {why_partial(r)} | {media} | {zipped} |")


if __name__ == "__main__":
    main()
