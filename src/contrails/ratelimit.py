"""Per-account rate limiter and the JSONL run log it reads its history from."""
import asyncio
import json
import math
import random
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

WAIT_SIGMA = 0.5  # log-normal spread: with median 4.5 s, p90 is about 8.5 s


class StopCrawl(Exception):
    """Raised to end a crawl cleanly (guard, rate cap, capture safety signal). Never retried."""


class RunLog:
    """Append-only JSONL event log, one file per account, shared by all runs."""

    def __init__(self, path: Path, run_id: str | None = None):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self._f = path.open("a")

    def __call__(self, type: str, **fields) -> None:
        now = time.time()
        at = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds")
        self._f.write(json.dumps({"ts": round(now, 3), "at": at, "run_id": self.run_id, "type": type, **fields}) + "\n")
        self._f.flush()

    def timestamps(self, type: str) -> list[float]:
        # shortcut: rereads the whole file, fine for one account's history; move to SQLite with the phase 4 checkpoints.
        out = []
        for line in self.path.read_text().splitlines():
            ev = json.loads(line)
            if ev["type"] == type:
                out.append(ev["ts"])
        return out


class RateLimiter:
    def __init__(self, cfg: dict, log: RunLog, rng: random.Random | None = None, sleep=asyncio.sleep,
                 max_run_actions: int | None = None, min_free: tuple[Path, float] | None = None):
        self.cfg, self.log, self.sleep = cfg, log, sleep
        self.max_run_actions = max_run_actions  # hard per-run budget (--max-actions)
        self.min_free = min_free  # (output dir, GB): stop before any action when the disk is nearly full
        self.rng = rng or random.Random()
        now = time.time()
        self.actions = [t for t in log.timestamps("action") if now - t < 86400]
        self.waits: list[float] = []

    def draw(self) -> float:
        c = self.cfg
        x = self.rng.lognormvariate(math.log(c["median_wait_s"]), WAIT_SIGMA)
        return min(max(x, c["min_wait_s"]), c["max_wait_s"])

    async def acquire(self, kind: str, target: str, factor: float = 1.0, during=None) -> None:
        """Wait a human-like pause (times `factor`), then record the action.
        `during(seconds)`, if given, fills the pause (e.g. idle mouse movement) instead of a plain sleep.
        Raises StopCrawl instead of sleeping through a cap."""
        if self.min_free is not None:
            free_gb = free_space_gb(self.min_free[0])
            if free_gb < self.min_free[1]:
                self.log("warning", what="disk space low", free_gb=round(free_gb, 2), min_gb=self.min_free[1])
                raise StopCrawl(f"disk space low ({free_gb:.2f} GB free, minimum {self.min_free[1]} GB)")
        if self.max_run_actions is not None and len(self.waits) >= self.max_run_actions:
            self.log("warning", what="action cap", actions=len(self.waits))
            raise StopCrawl(f"action cap reached ({len(self.waits)} actions)")
        now = time.time()
        hour = sum(1 for t in self.actions if now - t < 3600)
        day = len([t for t in self.actions if now - t < 86400])
        if hour >= self.cfg["max_actions_per_hour"] or day >= self.cfg["max_actions_per_day"]:
            self.log("warning", what="rate cap", hour=hour, day=day)
            raise StopCrawl(f"rate cap reached ({hour}/hour, {day}/day)")
        planned = self.draw() * factor
        t0 = time.monotonic()
        await (during or self.sleep)(planned)
        actual = time.monotonic() - t0
        self.waits.append(actual)
        self.log("wait", planned_s=round(planned, 2), actual_s=round(actual, 2), before=kind, factor=factor)
        self.actions.append(time.time())
        self.log("action", kind=kind, target=target)


def free_space_gb(path: Path) -> float:
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free / 1e9


def percentile(xs: list[float], q: float) -> float | None:
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(q * len(s)))], 2) if s else None
