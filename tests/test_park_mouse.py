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
