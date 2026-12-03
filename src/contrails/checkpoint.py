"""Per-profile crawl checkpoint (SQLite): one row per section, committed after every page."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BLOCK_STATES = ("checkpoint", "login wall", "blocked")  # guard page states that mean the account is challenged


def stop_kind(reason: str | None) -> str:
    """'blocked' only for guard stops on a checkpoint, login wall or block page; every other stop is 'stopped'."""
    r = (reason or "").lower()
    return "blocked" if r.startswith("guard:") and any(f"guard: {s} at" in r for s in BLOCK_STATES) else "stopped"


DEFAULTS = {"cursor": None, "has_next": 1, "pages": 0, "items": 0, "status": "new",
            "stalls": 0, "recoveries": 0, "resumes": 0, "updated_at": None}


class Checkpoint:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS sections (
            section TEXT PRIMARY KEY, cursor TEXT, has_next INTEGER, pages INTEGER, items INTEGER,
            status TEXT, stalls INTEGER, recoveries INTEGER, resumes INTEGER, updated_at TEXT)""")
        self.db.commit()

    def get(self, section: str) -> dict:
        row = self.db.execute("SELECT * FROM sections WHERE section = ?", (section,)).fetchone()
        return {**DEFAULTS, **dict(row)} if row else {**DEFAULTS, "section": section}

    def save(self, section: str, **fields) -> dict:
        """Upsert the section row with these fields and commit immediately."""
        unknown = set(fields) - set(DEFAULTS)
        if unknown:
            raise ValueError(f"unknown checkpoint fields: {unknown}")
        row = {**self.get(section), **fields, "section": section,
               "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        cols = ["section", *DEFAULTS]
        self.db.execute(f"INSERT OR REPLACE INTO sections ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                        [row[c] for c in cols])
        self.db.commit()
        return row

    def all(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM sections ORDER BY section")]

    def close(self) -> None:
        self.db.close()
