"""Print the README results table from output/*/run_report.json (usage: python scripts/results_table.py)."""
import json
from pathlib import Path

print("| Profile | Status | Complete | Reels | Posts | Photos | Bio / cover | End of feed reached | Last stop | Media ok | Media MB |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
for f in sorted(Path("output").glob("*/run_report.json")):
    r = json.loads(f.read_text())
    c, a, m = r["counts"], r.get("about") or {}, r.get("media") or {}
    eof = ", ".join(k for k, v in r["sections"].items() if v.get("end_of_feed")) or "–"
    media = f"{m['ok']}/{m['files']}" if m else "not run"
    mb = round(m["bytes"] / 1e6) if m else "–"
    print(f"| `{r['profile']}` | {r['status']} | {'yes' if r['complete'] else 'no'} | {c['reels']} | {c['posts']} | {c['photos']} "
          f"| {'yes' if a.get('bio') else 'no'} / {'yes' if a.get('cover_photo') else 'no'} | {eof} "
          f"| {(r.get('last_stop_reason') or '–')[:40]} | {media} | {mb} |")
