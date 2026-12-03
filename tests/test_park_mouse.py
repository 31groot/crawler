"""park_mouse and the idle gesture against local pages in headless Chrome (no network)."""
import asyncio
import random

from playwright.async_api import async_playwright

from contrails.worker import BrowserSource, park_mouse

FEED_WITH_GUTTER = "<body style='margin:0'><a href='#' style='display:block;width:80vw;height:100vh'>feed</a></body>"
ALL_LINKS = "<body style='margin:0'><a href='#' style='display:block;width:100vw;height:100vh'>feed</a></body>"


async def _park(html: str) -> tuple[bool, str]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        page = await b.new_page(viewport={"width": 1200, "height": 800})
        await page.set_content(html)
        ok = await park_mouse(page, random.Random(3))
        hovered = await page.evaluate("document.querySelector(':hover:not(html):not(body)')?.tagName ?? ''")
        await b.close()
        return ok, hovered


def test_parks_in_empty_gutter():
    assert asyncio.run(_park(FEED_WITH_GUTTER)) == (True, "")


def test_reports_when_no_empty_spot():
    ok, _ = asyncio.run(_park(ALL_LINKS))
    assert ok is False


TALL_FEED = "<body style='margin:0'><a href='#' style='display:block;width:80vw;height:6000px'>feed</a></body>"
# attached after the test's own setup scroll: loads more on any scroll or wheel, like Facebook's feed
# (answered locally by page.route, never leaves the machine)
LOAD_ON_SCROLL_JS = ("for (const ev of ['scroll', 'wheel']) addEventListener(ev, () => fetch('https://fb.test/api/graphql/',"
                     " {method: 'POST', headers: {'x-fb-friendly-name': 'LoadMore'}}), {once: true});")
TIMER_LOADER = TALL_FEED.replace("</body>", "<script>setTimeout(() => fetch('https://fb.test/api/graphql/', "
                                 "{method: 'POST', headers: {'x-fb-friendly-name': 'PageOwn'}}), 400);</script></body>")


async def _idle(html: str, seconds: float, scroll_to: int = 0, then_js: str = "") -> tuple[int, str, dict]:
    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        page = await b.new_page(viewport={"width": 1200, "height": 800})
        await page.route("https://fb.test/**", lambda r: r.fulfill(status=200, body="{}"))
        await page.set_content(html)
        if scroll_to:
            await page.evaluate(f"window.scrollTo(0, {scroll_to})")
            await asyncio.sleep(0.3)  # let the setup scroll's events fire before any listener exists
        if then_js:
            await page.evaluate(then_js)
        src = BrowserSource.__new__(BrowserSource)  # only idle() is exercised
        src.page, src.rng, src.section = page, random.Random(5), "posts"
        logged = []
        src.log = lambda type_, **k: logged.append((type_, k))
        await src.idle(seconds)
        y = await page.evaluate("window.scrollY")
        hovered = await page.evaluate("document.querySelector(':hover:not(html):not(body)')?.tagName ?? ''")
        await b.close()
        assert logged[-1][0] == "idle_gesture"
        return y, hovered, logged[-1][1]


def test_idle_gesture_is_mouse_only_and_triggers_nothing():
    y, hovered, entry = asyncio.run(_idle(TALL_FEED, 3.0, scroll_to=3000, then_js=LOAD_ON_SCROLL_JS))
    assert y == 3000 and hovered == ""  # no scroll at all, nothing hovered
    assert entry["events"] and {e["event"] for e in entry["events"]} == {"mouse_move"}
    assert entry["page_requests"] == 0 and entry["graphql_after_our_scroll"] == entry["graphql_page_initiated"] == []
    assert entry["scroll_y_before"] == entry["scroll_y_after"] == 3000


def test_page_initiated_graphql_is_logged_with_offsets_not_stopped():
    _, _, entry = asyncio.run(_idle(TIMER_LOADER, 2.0))
    assert entry["graphql_page_initiated"] == ["PageOwn"] and entry["graphql_after_our_scroll"] == []
    req = next(r for r in entry["requests"] if r["friendly_name"] == "PageOwn")
    assert 0 <= req["at_s"] <= 2.0 and "after_event" in req and "since_event_s" in req
    assert all("at_s" in e for e in entry["events"])
