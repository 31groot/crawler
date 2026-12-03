"""Phase 6: download the media behind a profile's records. CDN only: no account, no cookies.

Per video the strategies are tried in order: best DASH video + audio merged with ffmpeg (highest quality),
then progressive HD, then progressive SD, then yt-dlp on the public reel URL (fallback only).
Photos, thumbnails, the profile picture and the cover are plain downloads.
Results go to media/<item_id>/<media_id>.<ext> and are indexed in media_index.jsonl (ok or missing + reason).
"""
import asyncio
import json
import os
import shutil
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import httpx

CONCURRENCY = 6
RETRIES = 3
GONE = {403, 404, 410}  # signed CDN URLs that expired or were revoked: retrying won't help
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_NS = {"m": "urn:mpeg:dash:schema:mpd:2011"}


class Missing(Exception):
    """A source cannot be downloaded (expired URL, no source, tool missing); the reason is recorded."""


@dataclass
class Job:
    item_kind: str  # reels / posts / photos / profile
    item_id: str
    role: str  # video / thumbnail / photo / profile_picture / cover
    media_id: str
    dest: Path
    sources: list[tuple] = field(default_factory=list)  # ("dash", video_url, audio_url) | ("file", url) | ("ytdlp", url)
    low_res: bool = False  # only a reduced-size URL exists (photo posts; SCHEMA.md §5b)


def best_dash(manifest_xml: str | None) -> tuple[str, str] | None:
    """(best video BaseURL, best audio BaseURL) by bandwidth from an inline MPD, or None."""
    if not manifest_xml:
        return None
    try:
        root = ET.fromstring(manifest_xml)
    except ET.ParseError:
        return None
    best: dict[str, tuple[int, str]] = {}
    for aset in root.iter(f"{{{_NS['m']}}}AdaptationSet"):
        kind = aset.get("contentType") or ""
        for rep in aset.findall("m:Representation", _NS):
            kind = kind or (rep.get("mimeType") or "").split("/")[0]
            base = rep.find("m:BaseURL", _NS)
            if base is None or not (base.text or "").startswith("http"):
                continue
            bw = int(rep.get("bandwidth") or 0)
            if bw > best.get(kind, (-1, ""))[0]:
                best[kind] = (bw, base.text.strip())
    if "video" in best and "audio" in best:
        return best["video"][1], best["audio"][1]
    return None


def plan(profile_dir: Path) -> list[Job]:
    """One job per (record, media). Records sharing a file (a reel and its timeline post) share `dest`;
    download_all fetches each dest once and indexes every record that points to it."""
    media_dir = profile_dir / "media"
    jobs: list[Job] = []
    add = jobs.append

    profile = profile_dir / "profile.json"
    if profile.exists():
        p = json.loads(profile.read_text())
        if p.get("profile_picture"):
            add(Job("profile", p["id"], "profile_picture", "profile_picture", media_dir / "_profile" / "profile_picture.jpg",
                    [("file", p["profile_picture"])]))
        if (p.get("cover_photo") or {}).get("url"):
            add(Job("profile", p["id"], "cover", "cover", media_dir / "_profile" / "cover.jpg", [("file", p["cover_photo"]["url"])]))

    for kind in ("reels", "posts", "photos"):
        f = profile_dir / f"{kind}.jsonl"
        if not f.exists():
            continue
        for line in f.read_text().splitlines():
            r = json.loads(line)
            for m in r.get("media") or []:
                folder = media_dir / str(r["id"])
                if m.get("type") == "video":
                    sources: list[tuple] = []
                    if dash := best_dash(m.get("dash_manifest")):
                        sources.append(("dash", *dash))
                    q = {p["quality"]: p["url"] for p in m.get("progressive") or []}
                    sources += [("file", q[k]) for k in ("HD", "SD") if q.get(k)]
                    if m.get("url"):
                        sources.append(("ytdlp", m["url"]))
                    add(Job(kind, r["id"], "video", m["id"], folder / f"{m['id']}.mp4", sources))
                    if m.get("thumbnail"):
                        add(Job(kind, r["id"], "thumbnail", m["id"], folder / f"{m['id']}_thumb.jpg", [("file", m["thumbnail"])]))
                elif m.get("type") == "photo" and m.get("url"):
                    add(Job(kind, r["id"], "photo", m["id"], folder / f"{m['id']}.jpg", [("file", m["url"])],
                            low_res=bool(m.get("low_res"))))
                else:  # unverified attachment types: nothing known to download (SCHEMA.md §10)
                    add(Job(kind, r["id"], m.get("type") or "unknown", str(m.get("id")),
                            folder / f"{m.get('id')}.unknown", []))
    return jobs


async def backoff(attempt: int) -> None:
    await asyncio.sleep(2 ** attempt)


async def fetch(client: httpx.AsyncClient, url: str, dest: Path) -> int:
    """Stream url to dest atomically. Retries transient failures; expired/forbidden URLs raise Missing."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in range(1, RETRIES + 1):
        try:
            async with client.stream("GET", url) as resp:
                if resp.status_code in GONE:
                    raise Missing(f"HTTP {resp.status_code} (signed URL expired or forbidden)")
                resp.raise_for_status()
                size = 0
                with part.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(1 << 16):
                        fh.write(chunk)
                        size += len(chunk)
            if size == 0:
                raise Missing("empty response")
            os.replace(part, dest)
            return size
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            part.unlink(missing_ok=True)
            if attempt == RETRIES:
                raise Missing(f"failed after {RETRIES} attempts: {type(e).__name__}: {str(e)[:120]}")
            await backoff(attempt)
        except Missing:
            part.unlink(missing_ok=True)
            raise
    raise Missing("unreachable")


async def run_tool(*cmd: str) -> None:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise Missing(f"{Path(cmd[0]).name} exited {proc.returncode}: {err.decode(errors='replace')[-200:]}")


async def merge_dash(video: Path, audio: Path, dest: Path) -> None:
    if not shutil.which("ffmpeg"):
        raise Missing("ffmpeg not installed")
    tmp = dest.with_name(dest.stem + ".merging.mp4")
    await run_tool("ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-i", str(audio),
                   "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", str(tmp))
    os.replace(tmp, dest)


def _ytdlp() -> str | None:
    venv = Path(sys.executable).with_name("yt-dlp")
    return str(venv) if venv.exists() else shutil.which("yt-dlp")


async def run_job(client: httpx.AsyncClient, job: Job) -> dict:
    entry = {"item_kind": job.item_kind, "item_id": job.item_id, "role": job.role, "media_id": job.media_id,
             "file": str(job.dest.relative_to(job.dest.parents[2]))}
    if job.dest.exists() and job.dest.stat().st_size > 0:
        return {**entry, "status": "ok", "bytes": job.dest.stat().st_size, "source": "already on disk"}
    reasons = []
    for src in job.sources:
        try:
            if src[0] == "file":
                size = await fetch(client, src[1], job.dest)
            elif src[0] == "dash":
                v, a = job.dest.with_suffix(".video.part.mp4"), job.dest.with_suffix(".audio.part.mp4")
                try:
                    await fetch(client, src[1], v)
                    await fetch(client, src[2], a)
                    await merge_dash(v, a, job.dest)
                finally:
                    v.unlink(missing_ok=True)
                    a.unlink(missing_ok=True)
                size = job.dest.stat().st_size
            else:  # ytdlp: fallback only, on the public reel URL, no cookies
                tool = _ytdlp()
                if not tool:
                    raise Missing("yt-dlp not installed")
                job.dest.parent.mkdir(parents=True, exist_ok=True)
                await run_tool(tool, "--quiet", "--no-playlist", "--no-cookies", "-f", "best[ext=mp4]/best",
                               "-o", str(job.dest), src[1])
                size = job.dest.stat().st_size
            return {**entry, "status": "ok", "bytes": size, "source": src[0] if src[0] != "file" else "cdn"}
        except Missing as e:
            reasons.append(f"{src[0]}: {e}")
    return {**entry, "status": "missing", "reason": "; ".join(reasons) or "no downloadable source in the record"}


async def download_all(profile_dir: Path, concurrency: int = CONCURRENCY, client: httpx.AsyncClient | None = None) -> dict:
    jobs = plan(profile_dir)
    unique: dict[Path, Job] = {}
    for j in jobs:  # one download per file; a full-size source beats a low-res one for the same file
        if j.dest not in unique or (unique[j.dest].low_res and not j.low_res):
            unique[j.dest] = j
    sem = asyncio.Semaphore(concurrency)
    own = client is None
    client = client or httpx.AsyncClient(headers={"User-Agent": UA}, timeout=httpx.Timeout(60, connect=15),
                                         follow_redirects=True)

    async def one(job: Job) -> dict:
        async with sem:
            return await run_job(client, job)

    try:
        done = dict(zip(unique, await asyncio.gather(*(one(j) for j in unique.values()))))
    finally:
        if own:
            await client.aclose()
    keys = ("item_kind", "item_id", "role", "media_id")
    # every record indexed; low_res describes the file actually on disk, i.e. the source that produced it
    results = [{**done[j.dest], **{k: getattr(j, k) for k in keys}, "low_res": unique[j.dest].low_res} for j in jobs]
    downloads = list(done.values())
    results.sort(key=lambda r: (r["item_kind"], r["item_id"], r["role"], r["media_id"]))
    tmp = profile_dir / "media_index.jsonl.tmp"
    tmp.write_text("".join(json.dumps(r) + "\n" for r in results))
    os.replace(tmp, profile_dir / "media_index.jsonl")
    ok = [r for r in downloads if r["status"] == "ok"]
    by_source: dict[str, int] = {}
    for r in ok:
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
    return {"index_entries": len(results), "files": len(downloads), "ok": len(ok), "missing": len(downloads) - len(ok),
            "by_source": by_source, "bytes": sum(r["bytes"] for r in ok)}
