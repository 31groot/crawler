"""Phase 4: replay request building, page_info, checkpoint, paging loop, stall ladder, kill-and-resume."""
import asyncio
import gzip
import json
import random
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from contrails.capture import PageResult
from contrails.checkpoint import Checkpoint
from contrails.extractors import about_subpage_url, decode, page_info
from contrails.ratelimit import RateLimiter, RunLog, StopCrawl
from contrails.store import Store
from contrails.worker import _b36, crawl_one, next_request

FX = Path(__file__).parent / "fixtures"


def test_next_request_changes_only_cursor_and_req():
    variables = {"count": 10, "cursor": "OLD", "id": "COLL", "scale": 1, "__relay_internal__pv__X": False}
    post = ("av=1&__user=1&__a=1&__req=1z&__dyn=abc&fb_dtsg=TOKEN&jazoest=123&lsd=L&"
            "fb_api_req_friendly_name=Q&variables=" + json.dumps(variables) + "&doc_id=99")
    before, after = parse_qs(post), parse_qs(next_request(post, "NEW"))
    assert after["__req"] == ["20"]  # base36 1z + 1
    assert json.loads(after["variables"][0]) == {**variables, "cursor": "NEW"}
    assert {k: v for k, v in after.items() if k not in ("__req", "variables")} == \
           {k: v for k, v in before.items() if k not in ("__req", "variables")}


def test_b36():
    assert [_b36(n) for n in (0, 35, 36, 71)] == ["0", "z", "10", "1z"]


def _data(name: str, query: str = "") -> dict:
    raw = gzip.decompress((FX / name).read_bytes())
    return next(d for q, d in decode("x", raw) if query in q)


def test_page_info_from_fixtures():
    assert page_info("reels", _data("reels_0011.json.gz"))["has_next_page"] is False
    pi = page_info("posts", _data("posts_0010.json.gz"))
    assert pi["has_next_page"] is True and pi["end_cursor"]
    assert page_info("reels", _data("reels_page.html.gz", "TopAppSection"))["has_next_page"] is True
    assert page_info("photos", _data("photos_page.html.gz", "TopAppSection"))["has_next_page"] is False
    assert page_info("posts", _data("reels_0011.json.gz")) is None  # other section's connection is ignored


def test_checkpoint_roundtrip(tmp_path):
    c = Checkpoint(tmp_path / "s.sqlite")
    assert c.get("reels")["status"] == "new"
    c.save("reels", cursor="c3", pages=3, status="running")
    c.close()
    c = Checkpoint(tmp_path / "s.sqlite")
    assert (c.get("reels")["cursor"], c.get("reels")["pages"], c.get("reels")["status"]) == ("c3", 3, "running")
    with pytest.raises(ValueError):
        c.save("reels", bogus=1)


class FakeSource:
    """Page N lives at cursor f"c{N}"; page 0 comes with open() like the HTML page.

    stalls: how many next_page calls return None before pages flow; kill_at: page index that raises CancelledError.
    """

    def __init__(self, store: Store, pages: list[list[str]], stalls: int = 0, kill_at: int | None = None,
                 block_at_level: int | None = None):
        self.store, self.pages, self.stalls, self.kill_at, self.block_at_level = store, pages, stalls, kill_at, block_at_level
        self.calls, self.recovers = [], []

    def _serve(self, n: int) -> PageResult:
        new = self.store.append("reels", [{"id": i} for i in self.pages[n]])
        return PageResult(end_cursor=f"c{n + 1}", has_next=n + 1 < len(self.pages), new_items=new)

    async def open(self, resume_cursor):
        if resume_cursor:
            return resume_cursor, True
        r = self._serve(0)
        return r.end_cursor, r.has_next

    async def next_page(self, cursor):
        n = int(cursor[1:])
        self.calls.append(n)
        if n == self.kill_at:
            raise asyncio.CancelledError
        if self.stalls:
            self.stalls -= 1
            return None
        return self._serve(n)

    async def recover(self, level):
        self.recovers.append(level)
        if level == self.block_at_level:
            raise StopCrawl("guard: checkpoint")


async def _no_sleep(_):
    pass


def _env(tmp_path):
    log = RunLog(tmp_path / "log.jsonl")
    lim = RateLimiter({"min_wait_s": 3, "max_wait_s": 10, "median_wait_s": 4.5, "max_actions_per_hour": 10_000,
                       "max_actions_per_day": 10_000}, log, random.Random(1), _no_sleep)
    return log, lim, Checkpoint(tmp_path / "state.sqlite"), Store(tmp_path)


PAGES = [[f"r{p}_{i}" for i in range(3)] for p in range(6)]  # 6 pages x 3 items


def _run(source, ckpt, lim, log, max_pages=100, max_items=10_000):
    return asyncio.run(crawl_one(source, ckpt, lim, log, "reels", max_pages, max_items, lambda: 0))


def _ids(tmp_path):
    return [json.loads(line)["id"] for line in (tmp_path / "reels.jsonl").read_text().splitlines()]


def _events(tmp_path, type_):
    return [e for e in map(json.loads, (tmp_path / "log.jsonl").read_text().splitlines()) if e["type"] == type_]


def test_full_crawl_reaches_end(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    assert _run(FakeSource(store, PAGES), ckpt, lim, log) == "end of feed"
    st = ckpt.get("reels")
    assert (st["status"], st["has_next"], st["pages"], len(_ids(tmp_path))) == ("done", 0, 5, 18)


def test_kill_and_resume(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    with pytest.raises(asyncio.CancelledError):
        _run(FakeSource(store, PAGES, kill_at=4), ckpt, lim, log)  # killed while fetching page 4
    st = ckpt.get("reels")
    assert (st["cursor"], st["status"], st["pages"]) == ("c4", "running", 3)  # pages 1-3 checkpointed

    src = FakeSource(store, PAGES)  # a fresh process
    assert _run(src, ckpt, lim, log) == "end of feed"
    assert src.calls == [4, 5]  # resumed at the saved cursor, not page 1
    st = ckpt.get("reels")
    ids = _ids(tmp_path)
    assert (st["status"], st["resumes"], st["pages"]) == ("done", 1, 5)
    assert len(ids) == len(set(ids)) == 18  # no duplicates, nothing missing
    assert _run(FakeSource(store, PAGES), ckpt, lim, log) == "already done"


def test_stall_ladder_recovers(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    src = FakeSource(store, PAGES, stalls=2)
    assert _run(src, ckpt, lim, log) == "end of feed"
    assert src.recovers == [2]  # rung 1: same cursor with a doubled wait; rung 2: reload
    st = ckpt.get("reels")
    assert (st["stalls"], st["recoveries"], st["status"]) == (2, 1, "done")
    assert [e["level"] for e in _events(tmp_path, "stall")] == [1, 2]
    assert [w["factor"] for w in _events(tmp_path, "wait")][:2] == [1.0, 2.0]


def test_stall_ladder_gives_up(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    src = FakeSource(store, PAGES, stalls=99)
    assert _run(src, ckpt, lim, log) == "stalled"
    assert src.recovers == [2, 3]
    st = ckpt.get("reels")
    assert (st["status"], st["stalls"], st["cursor"]) == ("stalled", 4, "c1")  # cursor kept for a later resume
    src = FakeSource(store, PAGES)  # next run resumes a stalled section from its cursor
    assert _run(src, ckpt, lim, log) == "end of feed" and src.calls[0] == 1


def test_guard_stop_during_ladder_is_not_retried(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    src = FakeSource(store, PAGES, stalls=99, block_at_level=2)
    with pytest.raises(StopCrawl):
        _run(src, ckpt, lim, log)
    assert src.recovers == [2] and src.calls == [1, 1]


def test_page_cap_keeps_cursor_for_next_run(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    assert _run(FakeSource(store, PAGES), ckpt, lim, log, max_pages=2) == "page cap reached"
    st = ckpt.get("reels")
    assert (st["cursor"], st["status"]) == ("c3", "running")
    src = FakeSource(store, PAGES)
    assert _run(src, ckpt, lim, log) == "end of feed" and src.calls == [3, 4, 5]


def test_replay_waits_are_filled_by_idle_gestures(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    src = FakeSource(store, PAGES)
    idles = []

    async def idle(seconds):
        idles.append(seconds)

    src.idle = idle
    assert _run(src, ckpt, lim, log) == "end of feed"
    assert len(idles) == len(src.calls) == 5 and all(3 <= s <= 10 for s in idles)


def test_about_subpage_url_from_links():
    page = [{"name": "Category", "url": "u/cat"}, {"name": "Details", "url": "u/basic"},
            {"name": "Contact info", "url": "u/contact"}]
    assert about_subpage_url(page, "details") == "u/basic" and about_subpage_url(page, "contact") == "u/contact"
    personal = [{"name": "Overview", "url": "u/ov"}, {"name": "Contact and basic info", "url": "u/cbi"},
                {"name": "Details about Ann", "url": "u/det"}]
    assert about_subpage_url(personal, "details") == "u/det" and about_subpage_url(personal, "contact") == "u/cbi"
    assert about_subpage_url([], "details") is None  # caller falls back to the planned slug


def test_action_cap_is_a_hard_stop(tmp_path):
    log = RunLog(tmp_path / "log.jsonl")
    lim = RateLimiter({"min_wait_s": 3, "max_wait_s": 10, "median_wait_s": 4.5, "max_actions_per_hour": 10_000,
                       "max_actions_per_day": 10_000}, log, random.Random(1), _no_sleep, max_run_actions=2)
    asyncio.run(lim.acquire("navigate", "a"))
    asyncio.run(lim.acquire("scroll", "b"))
    with pytest.raises(StopCrawl, match="action cap"):
        asyncio.run(lim.acquire("replay", "c"))


class _QuietCap:
    def __init__(self, busy: bool):
        self.busy, self.templates = busy, {}
        self.last_pagination_at = 0.0  # no pagination request yet

    async def drain(self):
        pass


def _quiet_source(busy: bool):
    from contrails.worker import BrowserSource
    src = BrowserSource.__new__(BrowserSource)
    src.cap, src.section, src.query = _QuietCap(busy), "posts", "Q"
    src.log = lambda *a, **k: None
    return src


def test_wait_quiet_returns_once_page_is_quiet(monkeypatch):
    import contrails.worker as w
    monkeypatch.setattr(w, "QUIET_S", 0.6)
    monkeypatch.setattr(w, "QUIET_MAX_S", 3.0)
    src = _quiet_source(busy=False)

    async def run():
        src.cap.last_pagination_at = asyncio.get_running_loop().time()  # a request just now, then silence
        await src.wait_quiet()
    asyncio.run(run())


def test_wait_quiet_stops_if_page_never_settles(monkeypatch):
    import contrails.worker as w
    monkeypatch.setattr(w, "QUIET_S", 0.6)
    monkeypatch.setattr(w, "QUIET_MAX_S", 1.5)
    src = _quiet_source(busy=True)

    async def run():
        async def keep_loading():
            while True:
                src.cap.last_pagination_at = asyncio.get_running_loop().time()
                await asyncio.sleep(0.2)
        src.cap.last_pagination_at = asyncio.get_running_loop().time()
        t = asyncio.ensure_future(keep_loading())
        try:
            await src.wait_quiet()
        finally:
            t.cancel()
    with pytest.raises(StopCrawl, match="kept sending"):
        asyncio.run(run())


@pytest.mark.parametrize("reason,items,want", [
    ("finished", 5, "ok"), ("finished", 0, "empty"), ("item cap reached", 5, "ok"),
    ("guard: unavailable at https://x", 0, "unavailable"), ("guard: checkpoint at https://x", 3, "blocked"),
    ("guard: login wall at https://x", 3, "blocked"), ("guard: blocked at https://x", 3, "blocked"),
    ("guard: unknown at https://x", 3, "ok"), ("rate cap reached (120/hour, 300/day)", 3, "ok"),
    ("GraphQL errors in 0012.json.gz", 3, "ok"), ("idle gesture scroll triggered page GraphQL requests: ['X']", 3, "ok"),
    ("interrupted", 3, "ok"), (None, 0, "empty"),
])
def test_profile_status(reason, items, want):
    from contrails.store import profile_status
    assert profile_status(reason, items) == want


def test_run_report_counts_from_jsonl_and_keeps_reason(tmp_path):
    from contrails.store import write_run_report
    Store(tmp_path).append("reels", [{"id": "a"}, {"id": "b"}])
    ckpt = Checkpoint(tmp_path / "state.sqlite")
    ckpt.save("reels", status="done", has_next=0, pages=4, items=999, resumes=1, stalls=2, recoveries=1)
    ckpt.save("posts", status="running", has_next=1, pages=2)
    ckpt.close()
    r = write_run_report(tmp_path, "finished", "run1")
    assert r["counts"] == {"reels": 2, "posts": 0, "photos": 0}  # from JSONL, not the checkpoint's items=999
    assert r["sections"]["reels"] == {"status": "done", "end_of_feed": True, "pages_replayed": 4, "resumes": 1,
                                      "stalls": 2, "recoveries": 1}
    assert r["sections"]["posts"]["end_of_feed"] is False and r["complete"] is False and r["status"] == "ok"
    r2 = write_run_report(tmp_path)  # reextract: keeps the last stop reason and run id
    assert (r2["last_stop_reason"], r2["last_run_id"]) == ("finished", "run1")
    assert json.loads((tmp_path / "run_report.json").read_text())["status"] == "ok"


@pytest.mark.parametrize("reason,want", [
    ("guard: checkpoint at https://www.facebook.com/checkpoint/1", "blocked"),
    ("guard: login wall at https://www.facebook.com/login", "blocked"),
    ("guard: blocked at https://www.facebook.com/", "blocked"),
    ("guard: unknown at https://www.facebook.com/x", "stopped"),
    ("guard: unavailable at https://www.facebook.com/x", "stopped"),
    ("rate cap reached (120/hour, 300/day)", "stopped"), ("action cap reached (12 actions)", "stopped"),
    ("GraphQL errors in 0012.json.gz", "stopped"), ("page kept sending Q for 30.0s; not starting replays", "stopped"),
    ("idle gesture scroll triggered page GraphQL requests: ['X']", "stopped"), (None, "stopped"),
])
def test_stop_kind(reason, want):
    from contrails.checkpoint import stop_kind
    assert stop_kind(reason) == want


def test_stopped_section_resumes_from_cursor(tmp_path):
    log, lim, ckpt, store = _env(tmp_path)
    ckpt.save("reels", cursor="c2", has_next=1, status="stopped", pages=1)
    src = FakeSource(store, PAGES)
    assert _run(src, ckpt, lim, log) == "end of feed" and src.calls[0] == 2 and ckpt.get("reels")["resumes"] == 1


def test_attribute_requests_splits_on_our_wheel_events():
    from contrails.worker import attribute_requests
    gql = lambda t, n: {"type": "fetch", "url": "https://www.facebook.com/api/graphql/", "t": t, "friendly_name": n}
    img = {"type": "image", "url": "https://scontent/x.jpg", "t": 10.5, "friendly_name": None}
    events = [{"event": "mouse_move", "t": 10.2}, {"event": "wheel", "t": 11.0}, {"event": "mouse_move", "t": 12.0}]
    ours, page_own, annotated = attribute_requests([gql(10.1, "Before"), img, gql(11.4, "After")], events, start=10.0)
    assert (ours, page_own) == (["After"], ["Before"])  # the stop rule fires only after a wheel/scroll of ours
    assert annotated[0] == {"type": "fetch", "url": "https://www.facebook.com/api/graphql/", "friendly_name": "Before",
                            "at_s": 0.1, "after_event": None, "since_event_s": None}
    assert (annotated[2]["after_event"], annotated[2]["since_event_s"]) == ("wheel", 0.4)
    mouse_only = [e for e in events if e["event"] == "mouse_move"]
    assert attribute_requests([gql(11.4, "After")], mouse_only, 10.0)[:2] == ([], ["After"])


class _ScrollCap:
    """Capture stand-in: each scroll 'delivers' the next batch of ids and page_info."""

    def __init__(self, first_page_info, batches):
        self.first, self.batches = first_page_info, list(batches)
        self.item_ids, self.page_info, self.section = set(), None, None

    def set_section(self, s):
        self.section, self.page_info = s, self.first

    async def drain(self):
        pass

    def check(self):
        pass


class _Page:
    async def goto(self, *a, **k):
        pass


def _scroll_env(monkeypatch, tmp_path, cap):
    import contrails.worker as w

    async def nothing(*a, **k):
        pass

    async def scroll(*a, **k):
        if cap.batches:
            ids, cap.page_info = cap.batches.pop(0)
            cap.item_ids |= set(ids)
    monkeypatch.setattr(w, "guard", nothing)
    monkeypatch.setattr(w, "settle", nothing)
    monkeypatch.setattr(w, "human_scroll", scroll)
    log, lim, ckpt, _ = _env(tmp_path)
    ref = __import__("contrails.resolver", fromlist=["normalize"]).normalize("https://www.facebook.com/profile.php?id=42")
    return w, log, lim, ckpt, ref


def _actions(tmp_path):
    return [e["kind"] for e in _events(tmp_path, "action")]


def test_scroll_section_stops_when_first_page_is_complete(monkeypatch, tmp_path):
    cap = _ScrollCap({"end_cursor": None, "has_next_page": False}, [])
    w, log, lim, ckpt, ref = _scroll_env(monkeypatch, tmp_path, cap)
    res = asyncio.run(w.scroll_section(_Page(), cap, lim, log, random.Random(1), ref, "photos", {"photos": []}, 15, ckpt=ckpt))
    assert res == "end of feed" and _actions(tmp_path) == ["navigate"]  # no scrolls at all
    st = ckpt.get("photos")
    assert (st["status"], st["has_next"], st["pages"]) == ("done", 0, 0)


def test_scroll_section_stops_when_a_scroll_adds_nothing(monkeypatch, tmp_path):
    more = {"end_cursor": "c", "has_next_page": True}
    cap = _ScrollCap(more, [(["a", "b"], more), (["c"], more), ([], more), (["never"], more)])
    w, log, lim, ckpt, ref = _scroll_env(monkeypatch, tmp_path, cap)
    res = asyncio.run(w.scroll_section(_Page(), cap, lim, log, random.Random(1), ref, "photos", {"photos": []}, 15, ckpt=ckpt))
    assert res == "no new items" and _actions(tmp_path) == ["navigate", "scroll", "scroll", "scroll"]
    assert (ckpt.get("photos")["status"], ckpt.get("photos")["pages"]) == ("no_progress", 3)


def test_scroll_section_about_is_a_single_page(monkeypatch, tmp_path):
    cap = _ScrollCap(None, [(["x"], None)])
    w, log, lim, ckpt, ref = _scroll_env(monkeypatch, tmp_path, cap)
    res = asyncio.run(w.scroll_section(_Page(), cap, lim, log, random.Random(1), ref, "about", {"about": []}, 15, ckpt=ckpt))
    assert res == "single page" and _actions(tmp_path) == ["navigate"]
    assert (ckpt.get("about")["status"], ckpt.get("about")["has_next"]) == ("done", 0)


def test_run_report_covers_unchecked_sections_about_and_media(tmp_path):
    from contrails.store import write_run_report
    for sec, n in (("photos", 2), ("about", 1)):
        (tmp_path / "raw" / sec).mkdir(parents=True)
        for i in range(n):
            (tmp_path / "raw" / sec / f"{i:04d}.json.gz").write_bytes(b"")
    (tmp_path / "profile.json").write_text(json.dumps({"bio": "hi", "links": ["a"], "cover_photo": None,
                                                       "about": {"fields": [{"x": 1}, {"y": 2}]}}))
    (tmp_path / "media_index.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        {"file": "media/a/1.mp4", "status": "ok", "bytes": 10, "low_res": False},
        {"file": "media/a/1.mp4", "status": "ok", "bytes": 10, "low_res": False},  # same file, second record
        {"file": "media/b/2.jpg", "status": "ok", "bytes": 5, "low_res": True},
        {"file": "media/c/3.unknown", "status": "missing", "reason": "no source", "low_res": False}]))
    r = write_run_report(tmp_path, "finished", "run1")
    assert r["sections"]["photos"] == {"status": "not checkpointed", "end_of_feed": None, "raw_files": 2}
    assert r["sections"]["about"]["raw_files"] == 1 and r["complete"] is False
    assert r["about"] == {"bio": True, "fields": 2, "links": 1, "cover_photo": False}
    assert r["media"] == {"files": 3, "ok": 2, "missing": 1, "low_res": 1, "bytes": 15}


def test_limiter_stops_when_disk_is_nearly_full(tmp_path, monkeypatch):
    import contrails.ratelimit as rl
    monkeypatch.setattr(rl, "free_space_gb", lambda p: 0.4)
    log = RunLog(tmp_path / "log.jsonl")
    lim = RateLimiter({"min_wait_s": 3, "max_wait_s": 10, "median_wait_s": 4.5, "max_actions_per_hour": 10_000,
                       "max_actions_per_day": 10_000}, log, random.Random(1), _no_sleep, min_free=(tmp_path, 1.0))
    with pytest.raises(StopCrawl, match="disk space low"):
        asyncio.run(lim.acquire("navigate", "x"))
