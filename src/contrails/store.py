"""Per-profile output: profile.json plus append-only, id-deduplicated JSONL files."""
import json
import os
from pathlib import Path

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
