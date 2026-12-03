"""park_mouse against a local page in headless Chrome (no network)."""
import asyncio
import random

from playwright.async_api import async_playwright

from contrails.worker import park_mouse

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


TALL_FEED = ("<body style='margin:0'><a href='#' style='display:block;width:80vw;height:6000px'>feed</a>"
             "<script>window.__reqs = 0; const f = window.fetch; window.fetch = (...a) => { window.__reqs++; return f(...a); };"
             "</script></body>")


def test_idle_gesture_drifts_up_without_requests():
    from contrails.ratelimit import RunLog
    from contrails.worker import BrowserSource

    async def run():
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome", headless=True)
            page = await b.new_page(viewport={"width": 1200, "height": 800})
            requests = []
            page.on("request", lambda r: requests.append(r.url))
            await page.set_content(TALL_FEED)
            await page.evaluate("window.scrollTo(0, 3000)")
            src = BrowserSource.__new__(BrowserSource)  # only idle() is exercised
            src.page, src.rng, src.section = page, random.Random(5), "reels"
            logged = []
            src.log = lambda type_, **k: logged.append((type_, k))
            await src.idle(3.0)
            y = await page.evaluate("window.scrollY")
            hovered = await page.evaluate("document.querySelector(':hover:not(html):not(body)')?.tagName ?? ''")
            await b.close()
            return y, hovered, requests, logged
    y, hovered, requests, logged = asyncio.run(run())
    assert 2500 <= y < 3000 and hovered == "" and requests == []  # net drift is upward, never toward load-more
    assert logged[-1][0] == "idle_gesture" and logged[-1][1]["page_requests"] == 0  # self-sent requests are logged


def test_idle_gesture_at_top_never_scrolls_down():
    from contrails.worker import BrowserSource

    async def run():
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome", headless=True)
            page = await b.new_page(viewport={"width": 1200, "height": 800})
            await page.set_content(TALL_FEED)
            src = BrowserSource.__new__(BrowserSource)
            src.page, src.rng, src.section, src.log = page, random.Random(5), "posts", lambda *a, **k: None
            await src.idle(3.0)
            y = await page.evaluate("window.scrollY")
            await b.close()
            return y
    assert asyncio.run(run()) == 0


SCROLL_LOADER = TALL_FEED.replace("</body>", "<script>addEventListener('scroll', () => fetch("
                                  "'https://fb.test/api/graphql/', {method: 'POST', headers: {'x-fb-friendly-name': 'LoadMore'}}),"
                                  " {once: true});</script></body>")


def test_idle_gesture_stops_crawl_if_page_sends_graphql():
    import pytest
    from contrails.ratelimit import StopCrawl
    from contrails.worker import BrowserSource

    async def run():
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome", headless=True)
            page = await b.new_page(viewport={"width": 1200, "height": 800})
            await page.route("https://fb.test/**", lambda r: r.fulfill(status=200, body="{}"))  # never leaves the machine
            await page.set_content(SCROLL_LOADER)
            await page.evaluate("window.scrollTo(0, 3000)")
            await asyncio.sleep(0.3)
            await page.evaluate("addEventListener('scroll', () => fetch('https://fb.test/api/graphql/', "
                                "{method: 'POST', headers: {'x-fb-friendly-name': 'LoadMore'}}), {once: true})")
            src = BrowserSource.__new__(BrowserSource)
            src.page, src.rng, src.section = page, random.Random(5), "posts"
            logged = []
            src.log = lambda type_, **k: logged.append((type_, k))
            try:
                with pytest.raises(StopCrawl, match="LoadMore"):
                    await src.idle(3.0)
            finally:
                await b.close()
            return logged
    logged = asyncio.run(run())
    assert logged[-1][1]["graphql_after_our_scroll"] == ["LoadMore"] and logged[-1][1]["scrolled"] is True


TIMER_LOADER = TALL_FEED.replace("</body>", "<script>setTimeout(() => fetch('https://fb.test/api/graphql/', "
                                 "{method: 'POST', headers: {'x-fb-friendly-name': 'PageOwn'}}), 400);</script></body>")


def test_page_initiated_graphql_is_logged_not_stopped():
    from contrails.worker import BrowserSource

    async def run():
        async with async_playwright() as pw:
            b = await pw.chromium.launch(channel="chrome", headless=True)
            page = await b.new_page(viewport={"width": 1200, "height": 800})
            await page.route("https://fb.test/**", lambda r: r.fulfill(status=200, body="{}"))
            src = BrowserSource.__new__(BrowserSource)
            src.page, src.rng, src.section = page, random.Random(5), "posts"
            logged = []
            src.log = lambda type_, **k: logged.append((type_, k))
            await page.set_content(TIMER_LOADER)  # at the top: the gesture sends no wheel; the page fetches by itself
            await src.idle(2.0)
            await b.close()
            return logged[-1][1]
    entry = asyncio.run(run())
    assert entry["graphql_page_initiated"] == ["PageOwn"] and entry["graphql_after_our_scroll"] == []
    assert entry["scrolled"] is False and entry["scroll_y_before"] == entry["scroll_y_after"] == 0
