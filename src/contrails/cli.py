"""Command-line entry point: login, check, crawl."""
import argparse
import asyncio
from pathlib import Path

import yaml
from playwright.async_api import BrowserContext, async_playwright

from contrails.worker import PageState, open_context, read_state

FB = "https://www.facebook.com/"
LOGIN_TIMEOUT_S = 600


def load_config(paths: list[str]) -> dict:
    """Merge YAML files in order; dict sections merge key by key, everything else is replaced."""
    cfg: dict = {}
    for p in paths:
        for k, v in (yaml.safe_load(Path(p).read_text()) or {}).items():
            cfg[k] = {**cfg[k], **v} if isinstance(v, dict) and isinstance(cfg.get(k), dict) else v
    active = [a for a in cfg["accounts"] if a.get("active")]
    if not active:
        raise SystemExit("config: no active account")
    if len(active) > 1 and not all(a.get("proxy") for a in active):
        raise SystemExit("config: several active accounts need a proxy each (accounts on one IP get linked)")
    return cfg


def active_account(cfg: dict) -> str:
    return next(a["name"] for a in cfg["accounts"] if a.get("active"))


async def wait_until_closed(ctx: BrowserContext, timeout_s: float | None) -> None:
    """Return when the user closes the browser window, or after timeout_s (None = no limit)."""
    closed = asyncio.Event()
    ctx.on("close", lambda _: closed.set())
    loop = asyncio.get_running_loop()
    end = None if timeout_s is None else loop.time() + timeout_s
    while not closed.is_set() and ctx.pages and (end is None or loop.time() < end):
        await asyncio.sleep(1)


async def login(cfg: dict, account: str, keep_open_s: int) -> PageState:
    """Open a headed browser and wait while the user logs in by hand. Never types credentials."""
    async with async_playwright() as pw:
        ctx = await open_context(pw, cfg, account, headless=False)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(FB)
        print(f"[{account}] Log in by hand in the browser window (waiting up to {LOGIN_TIMEOUT_S // 60} min)...")
        for _ in range(LOGIN_TIMEOUT_S):
            if not ctx.pages:
                raise SystemExit(f"[{account}] window closed before a login was detected")
            if any(c["name"] == "c_user" for c in await ctx.cookies(FB)):
                await page.wait_for_timeout(3000)  # let post-login redirects (or a checkpoint) settle
                break
            await asyncio.sleep(1)
        state = await read_state(page)
        if keep_open_s > 0:
            print(f"[{account}] {state.value}; window stays open {keep_open_s}s for warm-up (close it to finish early)")
            await wait_until_closed(ctx, keep_open_s)
        await ctx.close()
        return state


async def browse(cfg: dict, account: str) -> None:
    """Open the persistent profile for manual use only: no navigation, no automated actions."""
    async with async_playwright() as pw:
        ctx = await open_context(pw, cfg, account, headless=False)
        print(f"[{account}] browser open for manual browsing; close the window when done")
        await wait_until_closed(ctx, None)
        await ctx.close()


async def check(cfg: dict, account: str, headless: bool | None) -> PageState:
    async with async_playwright() as pw:
        ctx = await open_context(pw, cfg, account, headless=headless)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(FB, wait_until="domcontentloaded")
        await page.wait_for_timeout(3000)
        state = await read_state(page)
        await ctx.close()
        return state


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="contrails")
    ap.add_argument("--config", action="append", default=[], help="extra YAML merged over config.yaml")
    ap.add_argument("--max-pages", type=int)
    ap.add_argument("--max-items", type=int)
    ap.add_argument("--dry-run", action="store_true", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("login", "check", "browse"):
        p = sub.add_parser(name)
        p.add_argument("account", nargs="?", help="default: the active account")
    sub.choices["login"].add_argument("--keep-open", type=int, default=0, metavar="SECONDS",
                                      help="after login, keep the window open this long for manual warm-up")
    sub.choices["check"].add_argument("--headless", action="store_true", default=None)
    sub.add_parser("crawl").add_argument("url")
    args = ap.parse_args(argv)

    cfg = load_config(["config.yaml", *args.config])
    for key in ("max_pages", "max_items", "dry_run"):
        if getattr(args, key) is not None:
            cfg["caps"][key] = getattr(args, key)

    if args.cmd == "crawl":
        print(f"crawl {args.url} with caps {cfg['caps']}: not implemented until phase 1")
        return 2
    account = args.account or active_account(cfg)
    if args.cmd == "browse":
        asyncio.run(browse(cfg, account))
        return 0
    state = asyncio.run(login(cfg, account, args.keep_open) if args.cmd == "login"
                        else check(cfg, account, args.headless))
    print(f"[{account}] {state.value}")
    return 0 if state is PageState.LOGGED_IN else 1


if __name__ == "__main__":
    raise SystemExit(main())
