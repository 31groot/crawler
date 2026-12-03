"""Save raw responses to disk before anything parses them, and log every request."""
import asyncio
import gzip
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Page, Request, Response

from contrails.extractors import EXTRACTORS, PAGINATION_QUERY, decode, extract_about, page_info
from contrails.ratelimit import RunLog, StopCrawl
from contrails.store import Store

# Headers copied from the page's own request into a replay; the browser sets everything else itself.
_REPLAY_HEADERS = re.compile(r"^(content-type|accept|x-[a-z0-9-]+)$")


@dataclass
class PageResult:
    end_cursor: str | None
    has_next: bool
    new_items: int

BLOCKED_TYPES = {"image", "media", "font"}
KEEP_FIELDS = ("fb_api_req_friendly_name", "doc_id", "variables")  # drops fb_dtsg, lsd, __user, av, ...


def request_meta(post_data: str | None) -> dict:
    """Keep only what identifies the query. Session tokens never reach the output folder."""
    q = parse_qs(post_data or "")
    meta = {k: q[k][0] for k in KEEP_FIELDS if k in q}
    if q:
        meta["form_keys"] = sorted(q)  # names only, as evidence for in-page replay; values never saved
    return meta


def top_level_errors(body: bytes) -> list:
    """GraphQL bodies are one or more JSON objects, one per line, sometimes prefixed with 'for (;;);'."""
    errors = []
    for line in body.decode("utf-8", "replace").splitlines():
        line = line.removeprefix("for (;;);").strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("errors"):
            errors.extend(obj["errors"] if isinstance(obj["errors"], list) else [obj["errors"]])
    return errors


def strip_query(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}{u.path}"


class Capture:
    """Saves raw responses for the current section, appends their records, and tracks pagination.

    The latest pagination request (the replay template) is kept in memory only: it carries session tokens.
    """

    def __init__(self, profile_dir: Path, log: RunLog):
        self.profile_dir, self.log = profile_dir, log
        self.store = Store(profile_dir)
        self.section: str | None = None
        self.recording = False  # raw saving starts at the target page; requests are logged from the start
        self.saved = self.requests = self.blocked = 0
        self.stop_reason: str | None = None
        self.item_ids: set[str] = set()  # reels/posts/photos seen, for --max-items
        self.templates: dict[str, dict] = {}  # friendly name -> {url, post_data, headers}; memory only
        self.page_info: dict | None = None  # latest page_info of the current section
        self.results: dict[str | None, PageResult] = {}  # request cursor -> result, current section
        self.about_subpages: list[dict] = []  # links from the latest About overview
        self.last_pagination_at: float = 0.0  # loop time of the newest pagination request (sent or answered)
        self._tasks: set[asyncio.Task] = set()

    def set_section(self, section: str) -> None:
        self.section = section
        self.dir = self.profile_dir / "raw" / section
        self.dir.mkdir(parents=True, exist_ok=True)
        existing = [int(p.name[:4]) for p in self.dir.iterdir() if p.name[:4].isdigit()]
        self.next = max(existing, default=-1) + 1  # never overwrite earlier captures
        self.page_info = None
        self.templates.clear()
        self.results.clear()

    def attach(self, page: Page) -> None:
        self.page = page
        page.on("request", self._on_request)
        page.on("response", lambda r: self._spawn(self._on_response(r)))
        page.on("requestfinished", lambda r: self._spawn(self._on_finished(r)))
        page.on("requestfailed", self._on_failed)

    def _spawn(self, coro) -> None:
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def check(self) -> None:
        if self.stop_reason:
            raise StopCrawl(self.stop_reason)

    async def _on_response(self, resp: Response) -> None:
        req = resp.request
        if req.resource_type == "document" and req.frame.parent_frame is None:
            kind = "document"
        elif "/api/graphql/" in resp.url:
            kind = "graphql"
        else:
            return
        if not self.recording or 300 <= resp.status < 400:  # redirects have no body
            return
        n, self.next = self.next, self.next + 1
        try:
            body = await resp.body()
        except Exception as e:  # page navigated away before the body was read
            self.log("warning", what="body unavailable", url=strip_query(resp.url), error=str(e)[:200])
            return
        name = f"{n:04d}.{'html' if kind == 'document' else 'json'}.gz"
        try:
            (self.dir / name).write_bytes(gzip.compress(body, compresslevel=6))  # raw first, before any inspection
        except OSError as e:  # e.g. disk full: never lose a capture silently, stop the crawl instead
            (self.dir / name).unlink(missing_ok=True)
            self.log("warning", what="raw save failed", file=name, error=str(e)[:200])
            self.stop_reason = self.stop_reason or f"raw save failed for {name}: {e.strerror or e}"
            return
        try:
            post = req.post_data
        except Exception:  # binary post body
            post = None
        meta = {"kind": kind, "url": resp.url if kind == "document" else strip_query(resp.url),
                "status": resp.status, "bytes": len(body), **request_meta(post)}
        (self.dir / f"{n:04d}.meta.json").write_text(json.dumps(meta, indent=1))
        self.saved += 1
        self.log(kind, file=name, status=resp.status, bytes=len(body), friendly_name=meta.get("fb_api_req_friendly_name"))
        try:  # the raw file is already safe; a decoding problem must never stop or lose a capture
            await self._after_save(req, resp.url, meta, body, post)
        except Exception as e:
            self.log("warning", what="extract failed", file=name, error=str(e)[:200])

        # safety signals, checked only after the raw bytes are on disk
        errs = top_level_errors(body) if kind == "graphql" else []
        reason = (f"HTTP {resp.status} on {kind} {name}" if not 200 <= resp.status < 300
                  else f"GraphQL errors in {name}" if errs else None)
        if reason:
            self.log("warning", what=reason, errors=str(errs)[:500])
            self.stop_reason = self.stop_reason or reason

    def _mark_pagination(self) -> None:
        self.last_pagination_at = asyncio.get_running_loop().time()

    def _on_request(self, req: Request) -> None:
        if "/api/graphql/" in req.url and req.headers.get("x-fb-friendly-name") == PAGINATION_QUERY.get(self.section):
            self._mark_pagination()

    async def _after_save(self, req: Request, url: str, meta: dict, body: bytes, post: str | None) -> None:
        """Append records (dedup by id), then note page_info and the per-cursor result for the paging loop."""
        friendly = meta.get("fb_api_req_friendly_name", "")
        new, last_pi = 0, None
        for _, data in decode(friendly, body):
            for kind, fn in EXTRACTORS.items():
                records = fn(data)
                self.item_ids |= {r["id"] for r in records}
                added = self.store.append(kind, records)
                new += added if kind == self.section else 0
            subpages = extract_about(data)["subpages"]
            if subpages:
                self.about_subpages = subpages
            pi = page_info(self.section, data) if self.section else None
            if pi:
                self.page_info = last_pi = pi
        if friendly and friendly == PAGINATION_QUERY.get(self.section):
            self._mark_pagination()
            headers = {k: v for k, v in (await req.all_headers()).items() if _REPLAY_HEADERS.match(k)}
            self.templates[friendly] = {"url": url, "post_data": post, "headers": headers}
            cursor = json.loads(meta.get("variables") or "{}").get("cursor")
            self.results[cursor] = PageResult(end_cursor=(last_pi or {}).get("end_cursor"),
                                              has_next=bool((last_pi or {}).get("has_next_page")), new_items=new)

    async def _on_finished(self, req: Request) -> None:
        if not req.url.startswith("http"):
            return
        self.requests += 1
        resp = await req.response()
        try:
            sizes = await req.sizes()
        except Exception:
            sizes = {}
        end = req.timing.get("responseEnd", -1)
        self.log("request", method=req.method, rtype=req.resource_type, url=strip_query(req.url),
                 status=resp.status if resp else None, bytes=sizes.get("responseBodySize"),
                 ms=round(end) if end > 0 else None)

    def _on_failed(self, req: Request) -> None:
        if req.resource_type in BLOCKED_TYPES or not req.url.startswith("http"):
            return  # our own blocking, counted in self.blocked
        self.requests += 1
        self.log("request", method=req.method, rtype=req.resource_type, url=strip_query(req.url),
                 status=None, failure=req.failure)
