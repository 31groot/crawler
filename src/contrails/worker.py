"""One account's browser session: profile lock, page-state guard, and the section crawl loop."""
import asyncio
import fcntl
import json
import os
import random
from contextlib import asynccontextmanager
from enum import Enum
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from contrails.capture import BLOCKED_TYPES, Capture, PageResult, strip_query
from contrails.checkpoint import Checkpoint, stop_kind
from contrails.extractors import PAGINATION_QUERY, about_subpage_url
from contrails.ratelimit import RateLimiter, RunLog, StopCrawl, percentile
from contrails.resolver import FB, ProfileRef, on_home, on_profile, section_url


class PageState(str, Enum):
    LOGGED_IN = "logged in"
    PROFILE_OK = "profile ok"
    LOGIN_WALL = "login wall"
    CHECKPOINT = "checkpoint"
    BLOCKED = "blocked"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


# shortcut: English-only phrase match, upgrade to structural signals once Phase 2 shows block payloads.
BLOCK_PHRASES = ("you're temporarily blocked", "you can't use this feature right now", "we suspended your account")
UNAVAILABLE_PHRASES = ("this content isn't available", "this page isn't available")


def _norm(text: str) -> str:
    return text.lower().replace("’", "'")


def classify(url: str, has_session_cookie: bool, has_password_field: bool, body_text: str,
             markers: list[str], on_expected_page: bool, ok: PageState = PageState.LOGGED_IN) -> PageState:
    """Pure decision from page signals. OK needs positive evidence; anything unrecognized is UNKNOWN."""
    if "/checkpoint" in url:
        return PageState.CHECKPOINT
    text = _norm(body_text)
    if any(p in text for p in BLOCK_PHRASES):
        return PageState.BLOCKED
    if not has_session_cookie or has_password_field or "/login" in url:
        return PageState.LOGIN_WALL
    if any(p in text for p in UNAVAILABLE_PHRASES):
        return PageState.UNAVAILABLE
    if on_expected_page and any(_norm(m) in text for m in markers):
        return ok
    return PageState.UNKNOWN


async def read_state(page: Page, markers: list[str], on_expected: Callable[[str], bool],
                     ok: PageState = PageState.LOGGED_IN) -> PageState:
    cookies = await page.context.cookies(FB)
    return classify(
        url=page.url,
        has_session_cookie=any(c["name"] == "c_user" for c in cookies),
        has_password_field=await page.locator('input[name="pass"]').count() > 0,
        body_text=await page.locator("body").inner_text(),
        markers=markers,
        on_expected_page=on_expected(page.url),
        ok=ok,
    )


async def guard(page: Page, log: RunLog, markers: list[str], on_expected: Callable[[str], bool], ok: PageState) -> None:
    state = await read_state(page, markers, on_expected, ok)
    log("guard", state=state.value, url=page.url)
    if state is not ok:
        raise StopCrawl(f"guard: {state.value} at {page.url}")


def chrome_running(profile_dir: Path) -> bool:
    """Chrome's SingletonLock is a symlink to '<host>-<pid>'. A live pid means the profile is in use."""
    try:
        target = os.readlink(profile_dir / "SingletonLock")
    except OSError:
        return False
    pid = target.rpartition("-")[2]
    if not pid.isdigit():
        return True  # unknown format: assume in use
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_profile(profile_dir: Path):
    """Exclusive, non-blocking lock next to the profile; released by the OS if we crash."""
    profile_dir.parent.mkdir(parents=True, exist_ok=True)
    f = open(profile_dir.parent / f"{profile_dir.name}.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise SystemExit(f"{profile_dir} is in use by another contrails process")
    if chrome_running(profile_dir):
        f.close()
        raise SystemExit(f"{profile_dir} is open in another Chrome window; close it first")
    return f


@asynccontextmanager
async def session(pw: Playwright, cfg: dict, account: str, headless: bool | None = None):
    acct = next((a for a in cfg["accounts"] if a["name"] == account), None)
    if acct is None:
        raise SystemExit(f"unknown account {account!r}; see accounts in config.yaml")
    b = cfg["browser"]
    profile_dir = Path(b["profiles_dir"]) / account
    lock = lock_profile(profile_dir)
    try:
        ctx: BrowserContext = await pw.chromium.launch_persistent_context(
            str(profile_dir),
            channel=b["channel"],
            headless=b["headless"] if headless is None else headless,
            proxy={"server": acct["proxy"]} if acct.get("proxy") else None,
            viewport=None,  # use the real window size
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            yield ctx
        finally:
            await ctx.close()
    finally:
        lock.close()


async def settle(page: Page, timeout_ms: int = 8000) -> None:
    """Facebook keeps long-polling, so network idle may never come; cap the wait."""
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:
        pass


# True if nothing hoverable (link, button, media) is under the point.
_EMPTY_AT = """([x, y]) => { const el = document.elementFromPoint(x, y);
  return !el || !el.closest('a, [role=link], [role=button], video, img, [role=img], [aria-haspopup]'); }"""


async def park_mouse(page: Page, rng: random.Random) -> bool:
    """Move the mouse to an empty spot in the right gutter so scrolling never triggers hovercards."""
    w, h = await page.evaluate("[innerWidth, innerHeight]")
    for _ in range(12):
        x, y = rng.randint(int(w * 0.85), w - 15), rng.randint(int(h * 0.25), int(h * 0.85))
        if await page.evaluate(_EMPTY_AT, [x, y]):
            await page.mouse.move(x, y, steps=rng.randint(5, 15))
            return True
    return False


async def human_scroll(page: Page, rng: random.Random, log: RunLog) -> None:
    if not await park_mouse(page, rng):
        log("warning", what="no empty spot to park the mouse; scrolling from current position")
    for _ in range(rng.randint(3, 6)):
        await page.mouse.wheel(0, rng.randint(250, 650))
        await asyncio.sleep(rng.uniform(0.15, 0.6))


REPLAY_TIMEOUT_S = 20
QUIET_S, QUIET_MAX_S = 15.0, 45.0  # live: the page's own feed loads came 9-11 s apart
TEMPLATE_SCROLLS = 3
_FETCH_JS = """async ({url, body, headers}) => {
  const r = await fetch(url, {method: "POST", body, headers, credentials: "include"});
  await r.text();
  return r.status;
}"""


def _b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = digits[r] + out
        if n == 0:
            return out


def next_request(post_data: str, cursor: str) -> str:
    """The page's own pagination request with only variables.cursor changed (and __req stepped like the page does)."""
    fields = []
    for k, v in parse_qsl(post_data, keep_blank_values=True):
        if k == "variables":
            variables = json.loads(v)
            variables["cursor"] = cursor
            v = json.dumps(variables, separators=(",", ":"), ensure_ascii=False)
        elif k == "__req":
            v = _b36(int(v, 36) + 1)
        fields.append((k, v))
    return urlencode(fields)


SCROLL_EVENTS = ("wheel", "scroll")


def attribute_requests(requests: list[dict], events: list[dict], start: float) -> tuple[list, list, list]:
    """Split GraphQL requests into those sent after a wheel/scroll event of ours and the page's own.
    Also annotate every request with its offset from `start` and from the latest gesture event before it."""
    first_scroll = min((e["t"] for e in events if e["event"] in SCROLL_EVENTS), default=None)
    ours, page_own, annotated = [], [], []
    for r in requests:
        prior = [e for e in events if e["t"] <= r["t"]]
        last = prior[-1] if prior else None
        annotated.append({**{k: v for k, v in r.items() if k != "t"}, "at_s": round(r["t"] - start, 3),
                          "after_event": last["event"] if last else None,
                          "since_event_s": round(r["t"] - last["t"], 3) if last else None})
        if "/api/graphql/" in r["url"]:
            (ours if first_scroll is not None and r["t"] >= first_scroll else page_own).append(r["friendly_name"])
    return ours, page_own, annotated


class BrowserSource:
    """Pages of one section, fetched by replaying the page's own latest pagination request in-page."""

    def __init__(self, page: Page, cap: Capture, limiter: RateLimiter, log: RunLog, rng: random.Random,
                 ref: ProfileRef, section: str, markers: dict):
        self.page, self.cap, self.limiter, self.log, self.rng = page, cap, limiter, log, rng
        self.ref, self.section, self.markers = ref, section, markers
        self.query = PAGINATION_QUERY[section]
        self.target = section_url(ref, section)

    async def guard(self) -> None:
        await guard(self.page, self.log, self.markers[self.section], lambda u: on_profile(u, self.ref), PageState.PROFILE_OK)
        self.cap.check()

    async def _load(self) -> tuple[str | None, bool]:
        """Open the section and scroll until the page makes its own pagination request (the template)."""
        self.cap.set_section(self.section)
        await self.limiter.acquire("navigate", self.target)
        await self.page.goto(self.target, wait_until="domcontentloaded")
        await settle(self.page)
        await self.cap.drain()
        await self.guard()
        for i in range(TEMPLATE_SCROLLS):
            pi = self.cap.page_info
            if self.query in self.cap.templates or (pi and not pi["has_next_page"]):
                break
            await self.limiter.acquire("scroll", f"{self.section} template {i + 1}")
            await human_scroll(self.page, self.rng, self.log)
            await settle(self.page)
            await self.cap.drain()
            await self.guard()
        await self.wait_quiet()
        pi = self.cap.page_info or {}  # newest page_info: the start cursor; the template is the newest request too
        return pi.get("end_cursor"), bool(pi.get("has_next_page"))

    async def wait_quiet(self) -> None:
        """Facebook keeps loading a feed until the screen is full. Replays start only once the page has sent
        no pagination request for QUIET_S; if that doesn't happen within QUIET_MAX_S, stop and report."""
        loop = asyncio.get_running_loop()
        start = loop.time()
        while loop.time() - self.cap.last_pagination_at < QUIET_S:
            if loop.time() - start > QUIET_MAX_S:
                self.log("warning", what="page not quiet", section=self.section, waited_s=round(loop.time() - start, 1))
                raise StopCrawl(f"page kept sending {self.query} for {QUIET_MAX_S}s; not starting replays")
            await asyncio.sleep(0.5)
        await self.cap.drain()
        self.log("quiet", section=self.section, waited_s=round(loop.time() - start, 1),
                 has_template=self.query in self.cap.templates)

    async def open(self, resume_cursor: str | None) -> tuple[str | None, bool]:
        cursor, has_next = await self._load()
        if resume_cursor:
            return resume_cursor, True
        return cursor, has_next

    async def next_page(self, cursor: str | None) -> PageResult | None:
        t = self.cap.templates.get(self.query)
        if not t or not t["post_data"]:
            self.log("warning", what="no replay template", section=self.section)
            return None
        self.cap.results.pop(cursor, None)
        try:
            await self.page.evaluate(_FETCH_JS, {"url": t["url"], "body": next_request(t["post_data"], cursor),
                                                 "headers": t["headers"]})
        except Exception as e:
            self.log("warning", what="replay failed", section=self.section, error=str(e)[:200])
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + REPLAY_TIMEOUT_S
        while cursor not in self.cap.results and loop.time() < deadline:
            await asyncio.sleep(0.2)
        await self.cap.drain()
        await self.guard()
        return self.cap.results.pop(cursor, None)

    async def idle(self, seconds: float) -> None:
        """Fill a replay wait like a reader: the mouse drifts between empty spots in the gutter.

        Mouse-only on purpose: no wheel or scroll events, so the page has nothing to react to (a wheel-based
        gesture was attributed a feed request live, 2026-12-03). Every gesture event is logged with its time,
        and every request with its offset from the idle start and from the latest gesture event before it.
        """
        loop = asyncio.get_running_loop()
        start = loop.time()
        end = start + seconds
        seen: list[dict] = []
        events: list[dict] = []  # our gesture events: {"event", "t"}

        def on_request(r) -> None:
            if r.url.startswith("http"):
                seen.append({"type": r.resource_type, "url": strip_query(r.url), "t": loop.time(),
                             "friendly_name": r.headers.get("x-fb-friendly-name")})

        scroll_before = scroll_after = None
        self.page.on("request", on_request)
        try:
            scroll_before = int(await self.page.evaluate("window.scrollY"))
            for _ in range(self.rng.randint(1, 3)):
                await asyncio.sleep(max(0.0, min(end - loop.time() - 0.5, seconds * self.rng.uniform(0.15, 0.35))))
                if await park_mouse(self.page, self.rng):
                    events.append({"event": "mouse_move", "t": loop.time()})
            scroll_after = int(await self.page.evaluate("window.scrollY"))
        except Exception as e:  # a gesture problem must not break pacing
            self.log("warning", what="idle gesture failed", error=str(e)[:200])
        await asyncio.sleep(max(0.0, end - loop.time()))
        self.page.remove_listener("request", on_request)
        ours, page_own, annotated = attribute_requests(seen, events, start)
        self.log("idle_gesture", section=self.section, seconds=round(seconds, 2),
                 events=[{"event": e["event"], "at_s": round(e["t"] - start, 3)} for e in events],
                 scroll_y_before=scroll_before, scroll_y_after=scroll_after, page_requests=len(seen),
                 graphql_after_our_scroll=ours, graphql_page_initiated=page_own,
                 non_graphql=[{"type": r["type"], "path": urlsplit(r["url"]).netloc + urlsplit(r["url"]).path,
                               "at_s": r["at_s"]} for r in annotated if "/api/graphql/" not in r["url"]],
                 requests=annotated[:30])
        if ours:  # a GraphQL request after a wheel event we sent means our gesture is visible to the data layer
            raise StopCrawl(f"idle gesture scroll triggered page GraphQL requests: {ours}")

    async def recover(self, level: int) -> None:
        """Ladder rung 2: reload the section for a fresh template. Rung 3: go home first, then reload."""
        self.log("recovery_attempt", section=self.section, level=level)
        if level >= 3:
            await self.limiter.acquire("navigate", FB)
            await self.page.goto(FB, wait_until="domcontentloaded")
            await settle(self.page)
            await guard(self.page, self.log, self.markers["home"], on_home, PageState.LOGGED_IN)
        await self._load()


async def paginate(source, ckpt: Checkpoint, limiter: RateLimiter, log: RunLog, section: str, cursor: str | None,
                   max_pages: int, max_items: int, items_seen: Callable[[], int]) -> str:
    """Replay pages from `cursor` until the end, a cap, or the stall ladder gives up. Checkpoints every page.

    Stall ladder: 1) same cursor after a doubled wait, 2) reload the section, 3) home then reload,
    4) mark the section stalled. A guard StopCrawl is never retried: it propagates immediately.
    """
    pages = level = 0
    while True:
        if pages >= max_pages:
            return "page cap reached"
        if items_seen() >= max_items:
            return "item cap reached"
        await limiter.acquire("replay", f"{section} page", factor=2.0 if level == 1 else 1.0,
                              during=getattr(source, "idle", None))
        res = await source.next_page(cursor)
        st = ckpt.get(section)
        progressed = res is not None and (res.new_items > 0 or not res.has_next or res.end_cursor != cursor)
        if progressed:
            pages += 1
            cursor = res.end_cursor or cursor
            ckpt.save(section, cursor=cursor, has_next=int(res.has_next), pages=st["pages"] + 1,
                      items=st["items"] + res.new_items, recoveries=st["recoveries"] + (level > 0),
                      status="running" if res.has_next else "done")
            if level:
                log("recovery", section=section, level=level)
            level = 0
            if not res.has_next:
                log("end_of_feed", section=section)
                return "end of feed"
            continue
        level += 1
        ckpt.save(section, stalls=st["stalls"] + 1)
        log("stall", section=section, level=level, why="no response" if res is None else "no progress")
        if level == 4:
            ckpt.save(section, status="stalled")
            return "stalled"
        if level in (2, 3):
            await source.recover(level)


async def crawl_one(source, ckpt: Checkpoint, limiter: RateLimiter, log: RunLog, section: str,
                    max_pages: int, max_items: int, items_seen: Callable[[], int]) -> str:
    """Open a section (fresh or resumed from its checkpoint) and paginate it."""
    st = ckpt.get(section)
    if st["status"] == "done":
        log("skip", section=section, why="already done")
        return "already done"
    resume = st["cursor"] if st["status"] in ("running", "stalled", "stopped", "blocked") and st["cursor"] else None
    if resume:
        ckpt.save(section, resumes=st["resumes"] + 1)
        log("resume", section=section, pages_done=st["pages"])
    ckpt.save(section, status="running")
    cursor, has_next = await source.open(resume)
    if not has_next:
        ckpt.save(section, cursor=cursor, has_next=0, status="done")
        log("end_of_feed", section=section)
        return "end of feed"
    ckpt.save(section, cursor=cursor, has_next=1)
    return await paginate(source, ckpt, limiter, log, section, cursor, max_pages, max_items, items_seen)


async def scroll_section(page: Page, cap: Capture, limiter: RateLimiter, log: RunLog, rng: random.Random,
                         ref: ProfileRef, section: str, markers: dict, max_pages: int, target: str | None = None,
                         ckpt: Checkpoint | None = None) -> str:
    """Sections without a known pagination query (photos, About): load, then scroll up to max_pages.

    Stops early when the page says there is nothing more (page_info.has_next_page false) or when a scroll
    adds no new item IDs. About pages are never scrolled. The outcome is checkpointed (status, has_next, pages).
    """
    cap.set_section(section)
    target = target or section_url(ref, section)
    if section.startswith("about"):
        max_pages = 0  # About pages have no feed to paginate
    check = lambda: guard(page, log, markers[section], lambda u: on_profile(u, ref), PageState.PROFILE_OK)

    def done(result: str, scrolls: int) -> str:
        pi = cap.page_info
        has_next = 0 if result in ("end of feed", "single page") else int(bool(pi and pi["has_next_page"]))
        if ckpt is not None:
            ckpt.save(section, status="done" if has_next == 0 else "no_progress" if result == "no new items" else "running",
                      has_next=has_next, pages=scrolls)
        log("scroll_section_end", section=section, result=result, scrolls=scrolls)
        return result

    await limiter.acquire("navigate", target)
    await page.goto(target, wait_until="domcontentloaded")
    await settle(page)
    await cap.drain()
    await check()
    cap.check()
    if max_pages == 0:
        return done("single page", 0)
    for i in range(max_pages):
        if cap.page_info and not cap.page_info["has_next_page"]:
            return done("end of feed", i)
        before = len(cap.item_ids)
        await limiter.acquire("scroll", f"{section} page {i + 1}")
        await human_scroll(page, rng, log)
        await settle(page)
        await cap.drain()
        await check()
        cap.check()
        if len(cap.item_ids) == before:
            return done("no new items", i + 1)
    return done("page cap reached", max_pages)


async def crawl_sections(cfg: dict, account: str, ref: ProfileRef, sections: list[str], max_pages: int,
                         max_items: int, log: RunLog, max_actions: int | None = None) -> dict:
    """Headed crawl of the given sections, in order, resuming from output/<key>/state.sqlite."""
    rng = random.Random()
    limiter = RateLimiter(cfg["ratelimit"], log, rng, max_run_actions=max_actions,
                          min_free=(Path(cfg["output_dir"]), float(cfg["caps"].get("min_free_gb", 1.0))))
    profile_dir = Path(cfg["output_dir"]) / ref.key
    cap = Capture(profile_dir, log)
    ckpt = Checkpoint(profile_dir / "state.sqlite")
    markers = cfg["guard"]
    results: dict[str, str] = {}
    reason, current = "finished", None
    log("start", account=account, profile=ref.key, sections=sections, max_pages=max_pages, max_items=max_items)

    async def route(r):
        if r.request.resource_type in BLOCKED_TYPES:
            cap.blocked += 1
            await r.abort()
        else:
            await r.continue_()

    async with async_playwright() as pw, session(pw, cfg, account, headless=False) as ctx:
        # shortcut: routing every request disables Chrome's HTTP cache; switch to CDP setBlockedURLs if load gets heavy.
        await ctx.route("**/*", route)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        cap.attach(page)
        try:
            await limiter.acquire("navigate", FB)
            await page.goto(FB, wait_until="domcontentloaded")
            await settle(page)
            await guard(page, log, markers["home"], on_home, PageState.LOGGED_IN)

            cap.recording = True
            items_seen = lambda: len(cap.item_ids)
            for current in sections:
                if items_seen() >= max_items:
                    reason = "item cap reached"
                    break
                if current in PAGINATION_QUERY:
                    src = BrowserSource(page, cap, limiter, log, rng, ref, current, markers)
                    results[current] = await crawl_one(src, ckpt, limiter, log, current, max_pages, max_items, items_seen)
                elif current in ("about_details", "about_contact"):
                    link = about_subpage_url(cap.about_subpages, current.removeprefix("about_"))
                    target = link or section_url(ref, current)
                    log("about_link", section=current, source="overview link" if link else "fallback slug", url=target)
                    results[current] = await scroll_section(page, cap, limiter, log, rng, ref, current, markers, 0, target,
                                                            ckpt)
                else:
                    results[current] = await scroll_section(page, cap, limiter, log, rng, ref, current, markers, max_pages,
                                                            ckpt=ckpt)
                log("section_done", section=current, result=results[current])
        except StopCrawl as e:
            reason = str(e)
            if current:
                ckpt.save(current, status=stop_kind(reason))  # "blocked" only for checkpoint/login/block pages
        except asyncio.CancelledError:
            reason = "interrupted"
            raise
        finally:
            await cap.drain()
            if reason == "finished" and cap.stop_reason:  # signal raised by a late response
                reason = cap.stop_reason
            summary = {
                # checkpoint rows are resume bookkeeping; item totals come from the JSONL files (cli adds "totals")
                "reason": reason, "sections": results,
                "checkpoint": [{k: v for k, v in row.items() if k != "items"} for row in ckpt.all()],
                "actions": len(limiter.waits),
                "requests": cap.requests, "blocked_media": cap.blocked, "raw_saved": cap.saved, "items_seen": len(cap.item_ids),
                "wait_s": {"min": percentile(limiter.waits, 0), "median": percentile(limiter.waits, 0.5),
                           "p90": percentile(limiter.waits, 0.9), "max": percentile(limiter.waits, 1)},
            }
            log("stop", reason=reason)
            log("summary", **summary)
            ckpt.close()
    return summary
