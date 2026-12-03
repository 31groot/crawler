"""Command-line entry point: login, check, browse, crawl."""
import argparse
import asyncio
import json
import shutil
from pathlib import Path

import yaml
from playwright.async_api import BrowserContext, async_playwright

from contrails.media import download_all, estimate
from contrails.ratelimit import RunLog
from contrails.store import rebuild, write_run_report
from contrails.resolver import FB, SECTIONS, normalize, on_home, section_url
from contrails.worker import PageState, crawl_sections, read_state, session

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
    async with async_playwright() as pw, session(pw, cfg, account, headless=False) as ctx:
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
        state = await read_state(page, cfg["guard"]["home"], on_home)
        if keep_open_s > 0:
            print(f"[{account}] {state.value}; window stays open {keep_open_s}s for warm-up (close it to finish early)")
            await wait_until_closed(ctx, keep_open_s)
        return state


async def check(cfg: dict, account: str, headless: bool | None) -> PageState:
    async with async_playwright() as pw, session(pw, cfg, account, headless=headless) as ctx:
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(FB, wait_until="domcontentloaded")
        await page.wait_for_timeout(3000)
        return await read_state(page, cfg["guard"]["home"], on_home)


async def browse(cfg: dict, account: str) -> None:
    """Open the persistent profile for manual use only: no navigation, no automated actions."""
    async with async_playwright() as pw, session(pw, cfg, account, headless=False) as ctx:
        print(f"[{account}] browser open for manual browsing; close the window when done")
        await wait_until_closed(ctx, None)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="contrails")
    ap.add_argument("--config", action="append", default=[], help="extra YAML merged over config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("login", "check", "browse"):
        p = sub.add_parser(name)
        p.add_argument("account", nargs="?", help="default: the active account")
    sub.choices["login"].add_argument("--keep-open", type=int, default=0, metavar="SECONDS",
                                      help="after login, keep the window open this long for manual warm-up")
    sub.choices["check"].add_argument("--headless", action="store_true", default=None)
    c = sub.add_parser("crawl")
    c.add_argument("url")
    c.add_argument("--sections", default="reels",
                   help=f"comma-separated, crawled in this order; known: {','.join(SECTIONS)}")
    c.add_argument("--account", help="default: the active account")
    c.add_argument("--max-pages", type=int)
    c.add_argument("--max-items", type=int, help="stop once this many reels/posts/photos have been seen")
    c.add_argument("--max-actions", type=int, help="hard stop after this many navigations/scrolls/replays")
    c.add_argument("--dry-run", action="store_true", default=None)
    sub.add_parser("reextract", help="rebuild profile.json and *.jsonl from raw/ without crawling").add_argument(
        "profile", help="profile URL or output folder name")
    sub.add_parser("media", help="download the media behind a profile's records (CDN only, no account)").add_argument(
        "profile", help="profile URL or output folder name")
    args = ap.parse_args(argv)

    cfg = load_config(["config.yaml", *args.config])
    if args.cmd in ("reextract", "media"):
        try:
            key = normalize(args.profile).key
        except ValueError:
            key = args.profile
        profile_dir = Path(cfg["output_dir"]) / key
        if not (profile_dir / "raw").is_dir():
            raise SystemExit(f"no raw captures in {profile_dir}")
        if args.cmd == "media":
            min_free = float(cfg["caps"].get("min_free_gb", 1.0))
            print(json.dumps({"profile": key, "estimate": estimate(profile_dir),
                              "free_gb": round(shutil.disk_usage(profile_dir).free / 1e9, 2)}), flush=True)
            print(json.dumps({"profile": key, **asyncio.run(download_all(profile_dir, min_free_gb=min_free))}))
            write_run_report(profile_dir)  # refresh the report's media summary
            return 0
        counts = rebuild(profile_dir)
        print(json.dumps({"profile": key, **counts, "status": write_run_report(profile_dir)["status"]}))
        return 0
    if args.cmd == "crawl":
        for key in ("max_pages", "max_items", "max_actions", "dry_run"):
            if getattr(args, key) is not None:
                cfg["caps"][key] = getattr(args, key)
        try:
            ref = normalize(args.url)
        except ValueError as e:
            raise SystemExit(str(e))
        sections = [s.strip() for s in args.sections.split(",") if s.strip()]
        if unknown := [s for s in sections if s not in SECTIONS]:
            raise SystemExit(f"unknown sections {unknown}; known: {', '.join(SECTIONS)}")
        account = args.account or active_account(cfg)
        profile_dir = Path(cfg["output_dir"]) / ref.key
        plan = {"account": account, "profile": ref.key, "sections": sections,
                "targets": [section_url(ref, s) for s in sections], "output": str(profile_dir),
                "checkpoint": str(profile_dir / "state.sqlite"),
                "log": str(Path(cfg["logs_dir"]) / f"{account}.jsonl"), "caps": cfg["caps"]}
        print(json.dumps(plan, indent=2))
        if cfg["caps"]["dry_run"]:
            print("dry run: browser not launched")
            return 0
        log = RunLog(Path(plan["log"]))
        caps = cfg["caps"]
        try:
            summary = asyncio.run(crawl_sections(cfg, account, ref, sections, caps["max_pages"], caps["max_items"], log,
                                                 caps.get("max_actions")))
        except KeyboardInterrupt:
            print(f"interrupted; progress is checkpointed in {plan['checkpoint']}. Rerun the same command to resume.")
            return 130
        summary["totals"] = rebuild(profile_dir)  # items per JSONL file, rebuilt from raw (the source of truth)
        summary["report"] = write_run_report(profile_dir, summary["reason"], log.run_id)["status"]
        print(json.dumps({"run_id": log.run_id, **summary}, indent=2))
        return 0 if summary["reason"] in ("finished", "item cap reached") else 1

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
