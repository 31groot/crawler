"""One account's browser session: profile lock, page-state guard, and the section crawl loop."""
import asyncio
import fcntl
import os
import random
from contextlib import asynccontextmanager
from enum import Enum
from pathlib import Path
from typing import Callable

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from contrails.capture import BLOCKED_TYPES, Capture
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


async def crawl_section(cfg: dict, account: str, ref: ProfileRef, section: str, max_pages: int, max_items: int,
                        log: RunLog) -> dict:
    """Headed crawl of one section up to max_pages scroll steps or max_items items. Returns the run summary."""
    rng = random.Random()
    limiter = RateLimiter(cfg["ratelimit"], log, rng)
    cap = Capture(Path(cfg["output_dir"]) / ref.key / "raw" / section, log)
    markers = cfg["guard"]
    target = section_url(ref, section)
    reason, pages = "page cap reached", 0
    log("start", account=account, profile=ref.key, section=section, target=target, max_pages=max_pages,
        max_items=max_items)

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
            await limiter.acquire("navigate", target)
            await page.goto(target, wait_until="domcontentloaded")
            await settle(page)
            await guard(page, log, markers[section], lambda u: on_profile(u, ref), PageState.PROFILE_OK)
            cap.check()

            for pages in range(1, max_pages + 1):
                if len(cap.item_ids) >= max_items:
                    reason, pages = "item cap reached", pages - 1
                    break
                await limiter.acquire("scroll", f"{section} page {pages}")
                await human_scroll(page, rng, log)
                await settle(page)
                await guard(page, log, markers[section], lambda u: on_profile(u, ref), PageState.PROFILE_OK)
                cap.check()
        except StopCrawl as e:
            reason = str(e)
        except asyncio.CancelledError:
            reason = "interrupted"
            raise
        finally:
            await cap.drain()
            if reason == "page cap reached" and cap.stop_reason:  # signal raised by a late response
                reason = cap.stop_reason
            summary = {
                "reason": reason, "scroll_pages": pages, "actions": len(limiter.waits),
                "requests": cap.requests, "blocked_media": cap.blocked, "raw_saved": cap.saved, "items_seen": len(cap.item_ids),
                "wait_s": {"min": percentile(limiter.waits, 0), "median": percentile(limiter.waits, 0.5),
                           "p90": percentile(limiter.waits, 0.9), "max": percentile(limiter.waits, 1)},
            }
            log("stop", reason=reason)
            log("summary", **summary)
    return summary
