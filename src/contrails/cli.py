"""Command-line entry point: login, check, crawl."""
import argparse
import asyncio
from pathlib import Path

import yaml
from playwright.async_api import async_playwright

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


async def login(cfg: dict, account: str) -> PageState:
    """Open a headed browser and wait while the user logs in by hand. Never types credentials."""
    async with async_playwright() as pw:
        ctx = await open_context(pw, cfg, account, headless=False)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(FB)
        print(f"[{account}] Log in by hand in the browser window (waiting up to {LOGIN_TIMEOUT_S // 60} min)...")
        for _ in range(LOGIN_TIMEOUT_S):
            cookies = await ctx.cookies(FB)
            if any(c["name"] == "c_user" for c in cookies):
                await page.wait_for_timeout(3000)  # let post-login redirects (or a checkpoint) settle
                break
            await asyncio.sleep(1)
        state = await read_state(page)
        await ctx.close()
        return state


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
    for name in ("login", "check"):
        p = sub.add_parser(name)
        p.add_argument("account", nargs="?", help="default: the active account")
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
    state = asyncio.run(login(cfg, account) if args.cmd == "login" else check(cfg, account, args.headless))
    print(f"[{account}] {state.value}")
    return 0 if state is PageState.LOGGED_IN else 1


if __name__ == "__main__":
    raise SystemExit(main())
