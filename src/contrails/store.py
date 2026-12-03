"""Per-profile output: profile.json plus append-only, id-deduplicated JSONL files."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from contrails.checkpoint import Checkpoint, stop_kind
from contrails.extractors import (EXTRACTORS, extract_about, extract_links, extract_profile, load_responses,
                                  merge_about)


class Store:
    def __init__(self, profile_dir: Path):
        self.dir = profile_dir
        self.dir.mkdir(parents=True, exist_ok=True)

    def write_profile(self, profile: dict) -> None:
        tmp = self.dir / "profile.json.tmp"
        tmp.write_text(json.dumps(profile, indent=2, ensure_ascii=False))
        os.replace(tmp, self.dir / "profile.json")  # atomic: never a half-written profile.json

    def ids(self, kind: str) -> set[str]:
        path = self.dir / f"{kind}.jsonl"
        if not path.exists():
            return set()
        return {json.loads(line)["id"] for line in path.read_text().splitlines() if line.strip()}

    def append(self, kind: str, records: list[dict]) -> int:
        """Append records whose id is not stored yet; returns how many were new."""
        seen = self.ids(kind)
        new = []
        for r in records:
            if r["id"] not in seen:
                seen.add(r["id"])
                new.append(r)
        if new:
            with (self.dir / f"{kind}.jsonl").open("a") as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in new)
        return len(new)


def rebuild(profile_dir: Path) -> dict[str, int]:
    """Regenerate profile.json and every JSONL file from raw/ alone. Safe to run any time."""
    profile, abouts, links = None, [], []
    records: dict[str, list[dict]] = {kind: [] for kind in EXTRACTORS}
    for name, data in load_responses(profile_dir / "raw"):
        links += [u for u in extract_links(data) if u not in links]
        if profile is None and "ProfileCometHeaderQuery" in name:
            profile = extract_profile(data)
        if "ProfileCometAboutAppSectionQuery" in name:
            abouts.append(extract_about(data))
        for kind, fn in EXTRACTORS.items():
            records[kind].extend(fn(data))

    store = Store(profile_dir)
    for kind in EXTRACTORS:
        (profile_dir / f"{kind}.jsonl").unlink(missing_ok=True)
    counts = {kind: store.append(kind, recs) for kind, recs in records.items()}
    if profile is not None:
        about = merge_about(abouts)
        store.write_profile({**profile, "bio": about.pop("bio"), "links": links, "about": about})
    counts["profile"] = int(profile is not None)
    return counts


def profile_status(reason: str | None, total_items: int) -> str:
    """ok / empty / unavailable / blocked. 'blocked' only for guard stops on a checkpoint, login wall or
    block page; other stops (caps, GraphQL errors, unknown pages) keep ok/empty and show in last_stop_reason."""
    r = (reason or "").lower()
    if r.startswith("guard: unavailable"):
        return "unavailable"
    if stop_kind(reason) == "blocked":
        return "blocked"
    return "empty" if total_items == 0 else "ok"


def write_run_report(profile_dir: Path, reason: str | None = None, run_id: str | None = None) -> dict:
    """output/<key>/run_report.json. Counts come from the JSONL files; the checkpoint supplies per-section state.
    With no reason (e.g. reextract), the previous report's last stop reason and run id are kept."""
    path = profile_dir / "run_report.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    reason = reason if reason is not None else previous.get("last_stop_reason")
    run_id = run_id or previous.get("last_run_id")
    counts = {}
    for kind in EXTRACTORS:
        f = profile_dir / f"{kind}.jsonl"
        counts[kind] = sum(1 for line in f.read_text().splitlines() if line.strip()) if f.exists() else 0
    sections = {}
    if (profile_dir / "state.sqlite").exists():
        ckpt = Checkpoint(profile_dir / "state.sqlite")
        for row in ckpt.all():
            sections[row["section"]] = {"status": row["status"], "end_of_feed": row["status"] == "done" and row["has_next"] == 0,
                                        "pages_replayed": row["pages"], "resumes": row["resumes"], "stalls": row["stalls"],
                                        "recoveries": row["recoveries"]}
        ckpt.close()
    raw = profile_dir / "raw"
    for d in sorted(p for p in raw.iterdir() if p.is_dir()) if raw.is_dir() else []:
        # sections crawled before scroll sections were checkpointed show up from their raw files alone
        s = sections.setdefault(d.name, {"status": "not checkpointed", "end_of_feed": None})
        s["raw_files"] = sum(1 for f in d.glob("*.gz"))
    profile = json.loads((profile_dir / "profile.json").read_text()) if (profile_dir / "profile.json").exists() else {}
    about = profile.get("about") or {}
    media = None
    if (profile_dir / "media_index.jsonl").exists():
        entries = [json.loads(line) for line in (profile_dir / "media_index.jsonl").read_text().splitlines() if line.strip()]
        files = {e["file"]: e for e in entries}
        media = {"files": len(files), "ok": sum(e["status"] == "ok" for e in files.values()),
                 "missing": sum(e["status"] != "ok" for e in files.values()),
                 "low_res": sum(bool(e.get("low_res")) for e in files.values()),
                 "bytes": sum(e.get("bytes", 0) for e in files.values() if e["status"] == "ok")}
    report = {
        "profile": profile_dir.name,
        "status": profile_status(reason, sum(counts.values())),
        "complete": bool(sections) and all(s["end_of_feed"] for s in sections.values()),  # None (unknown) counts as no
        "last_stop_reason": reason,
        "last_run_id": run_id,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "profile_captured": (profile_dir / "profile.json").exists(),
        "counts": counts,
        "about": {"bio": bool(profile.get("bio")), "fields": len(about.get("fields") or []),
                  "links": len(profile.get("links") or []), "cover_photo": bool(profile.get("cover_photo"))},
        "media": media,
        "sections": sections,
    }
    tmp = profile_dir / "run_report.json.tmp"
    tmp.write_text(json.dumps(report, indent=2))
    os.replace(tmp, path)
    return report
