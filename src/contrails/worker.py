"""Browser session for one account, plus detection of account-state pages (login, checkpoint, block)."""
from enum import Enum
from pathlib import Path

from playwright.async_api import BrowserContext, Page, Playwright


class PageState(str, Enum):
    LOGGED_IN = "logged in"
    LOGIN_WALL = "login wall"
    CHECKPOINT = "checkpoint"
    BLOCKED = "blocked"


# shortcut: English-only phrase match, upgrade to structural signals once Phase 2 shows block payloads.
BLOCK_PHRASES = (
    "you're temporarily blocked",
    "you can't use this feature right now",
    "we suspended your account",
)


def classify(url: str, has_session_cookie: bool, has_password_field: bool, body_text: str) -> PageState:
    """Pure decision from page signals. A checkpoint or block always wins over a session cookie."""
    if "/checkpoint" in url:
        return PageState.CHECKPOINT
    text = body_text.lower().replace("’", "'")
    if any(p in text for p in BLOCK_PHRASES):
        return PageState.BLOCKED
    if not has_session_cookie or has_password_field or "/login" in url:
        return PageState.LOGIN_WALL
    return PageState.LOGGED_IN


async def read_state(page: Page) -> PageState:
    cookies = await page.context.cookies("https://www.facebook.com")
    return classify(
        url=page.url,
        has_session_cookie=any(c["name"] == "c_user" for c in cookies),
        has_password_field=await page.locator('input[name="pass"]').count() > 0,
        body_text=await page.locator("body").inner_text(),
    )


async def open_context(pw: Playwright, cfg: dict, account: str, headless: bool | None = None) -> BrowserContext:
    acct = next((a for a in cfg["accounts"] if a["name"] == account), None)
    if acct is None:
        raise SystemExit(f"unknown account {account!r}; see accounts in config.yaml")
    b = cfg["browser"]
    return await pw.chromium.launch_persistent_context(
        str(Path(b["profiles_dir"]) / account),
        channel=b["channel"],
        headless=b["headless"] if headless is None else headless,
        proxy={"server": acct["proxy"]} if acct.get("proxy") else None,
        viewport=None,  # use the real window size
        ignore_default_args=["--enable-automation"],
        args=["--disable-blink-features=AutomationControlled"],
    )
