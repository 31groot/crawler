"""Phase 6 media: DASH selection, planning, downloads (mocked HTTP), ffmpeg merge (real), idempotency."""
import asyncio
import gzip
import json
import subprocess
from pathlib import Path

import httpx
import pytest

import contrails.media as media
from contrails.extractors import decode, extract_reels

FX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def no_wait(_):
        pass
    monkeypatch.setattr(media, "backoff", no_wait)
    monkeypatch.setattr(media, "_ytdlp", lambda: None)  # tests must never reach facebook.com


def test_best_dash_picks_highest_bandwidth_video_and_audio():
    raw = gzip.decompress((FX / "reels_0011.json.gz").read_bytes())
    m = extract_reels(decode("x", raw)[0][1])[0]["media"][0]
    v, a, bw = media.best_dash(m["dash_manifest"])
    assert v.startswith("https://") and a.startswith("https://") and v != a
    assert media.best_dash(None) is None and media.best_dash("<not xml") is None


def _gen(tmp: Path, name: str, args: list[str]) -> bytes:
    out = tmp / name
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, str(out)], check=True)
    return out.read_bytes()


def _profile(tmp: Path) -> None:
    mpd = ('<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period>'
           '<AdaptationSet contentType="video"><Representation bandwidth="100"><BaseURL>https://cdn.test/v_low</BaseURL>'
           '</Representation><Representation bandwidth="900"><BaseURL>https://cdn.test/v_high</BaseURL></Representation>'
           '</AdaptationSet><AdaptationSet contentType="audio"><Representation bandwidth="40">'
           '<BaseURL>https://cdn.test/a</BaseURL></Representation></AdaptationSet></Period></MPD>')
    video = {"type": "video", "id": "v1", "url": "https://www.facebook.com/reel/v1/", "thumbnail": "https://cdn.test/thumb",
             "progressive": [{"quality": "HD", "url": "https://cdn.test/hd"}], "dash_manifest": mpd}
    expired = {"type": "video", "id": "v2", "url": "https://www.facebook.com/reel/v2/", "thumbnail": None,
               "progressive": [{"quality": "HD", "url": "https://cdn.test/expired"}], "dash_manifest": None}
    (tmp / "reels.jsonl").write_text(json.dumps({"id": "p1", "media": [video]}) + "\n"
                                     + json.dumps({"id": "p2", "media": [expired]}) + "\n")
    (tmp / "posts.jsonl").write_text(json.dumps({"id": "p1", "media": [video]}) + "\n"  # same item as the reel
                                     + json.dumps({"id": "p3", "media": [{"type": "link", "id": "L", "unverified": True}]}) + "\n")
    (tmp / "photos.jsonl").write_text(json.dumps({"id": "ph1", "media": [{"type": "photo", "id": "ph1", "url": "https://cdn.test/flaky"}]}) + "\n")
    (tmp / "profile.json").write_text(json.dumps({"id": "u", "profile_picture": "https://cdn.test/pic", "cover_photo": None}))


def test_download_all(tmp_path):
    _profile(tmp_path)
    files = {"/v_high": _gen(tmp_path, "v.mp4", ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=5", "-t", "1", "-an"]),
             "/a": _gen(tmp_path, "a.m4a", ["-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-vn"]),
             "/thumb": b"jpg", "/pic": b"jpg", "/flaky": b"photo"}
    calls: dict[str, int] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        calls[p] = calls.get(p, 0) + 1
        assert "cookie" not in req.headers  # CDN only, never the account's cookies
        if p == "/expired":
            return httpx.Response(403)
        if p == "/flaky" and calls[p] == 1:
            return httpx.Response(503)  # transient: retried
        return httpx.Response(200, content=files[p]) if p in files else httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await media.download_all(tmp_path, client=c)

    s = asyncio.run(run())
    assert (s["files"], s["ok"], s["missing"]) == (6, 4, 2) and s["index_entries"] == 8  # post p1 shares 2 files
    assert s["by_source"] == {"dash": 1, "cdn": 3}
    assert calls.get("/v_low") is None and calls.get("/hd") is None  # best DASH used; progressive not needed
    merged = tmp_path / "media/p1/v1.mp4"
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                              str(merged)], capture_output=True, text=True, check=True).stdout.split()
    assert sorted(streams) == ["audio", "video"]
    assert not list(tmp_path.rglob("*.part*"))  # no leftovers
    index = [json.loads(line) for line in (tmp_path / "media_index.jsonl").read_text().splitlines()]
    shared = [r for r in index if r["media_id"] == "v1" and r["role"] == "video"]
    assert {r["item_kind"] for r in shared} == {"reels", "posts"} and {r["file"] for r in shared} == {"media/p1/v1.mp4"}
    gone = next(r for r in index if r["media_id"] == "v2")
    assert gone["status"] == "missing" and "HTTP 403" in gone["reason"] and "yt-dlp not installed" in gone["reason"]
    link = next(r for r in index if r["media_id"] == "L")
    assert link["status"] == "missing" and "no downloadable source" in link["reason"]

    s2 = asyncio.run(run())  # idempotent: nothing downloaded twice
    assert s2["by_source"] == {"already on disk": 4} and calls["/v_high"] == 1


def test_low_res_flag_reaches_the_media_plan(tmp_path):
    (tmp_path / "posts.jsonl").write_text(json.dumps({"id": "p", "media": [
        {"type": "photo", "id": "p", "url": "https://cdn.test/small", "low_res": True}]}) + "\n")
    (job,) = media.plan(tmp_path)
    assert job.role == "photo" and job.low_res is True and job.dest == tmp_path / "media/p/p.jpg"


def test_shared_file_prefers_full_size_source(tmp_path):
    (tmp_path / "posts.jsonl").write_text(json.dumps({"id": "p", "media": [
        {"type": "photo", "id": "p", "url": "https://cdn.test/small", "low_res": True}]}) + "\n")
    (tmp_path / "photos.jsonl").write_text(json.dumps({"id": "p", "media": [
        {"type": "photo", "id": "p", "url": "https://cdn.test/full"}]}) + "\n")
    fetched = []

    def handler(req):
        fetched.append(req.url.path)
        return httpx.Response(200, content=b"img")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await media.download_all(tmp_path, client=c)
    s = asyncio.run(run())
    assert fetched == ["/full"] and s["files"] == 1 and s["index_entries"] == 2
    index = [json.loads(line) for line in (tmp_path / "media_index.jsonl").read_text().splitlines()]
    assert {(r["item_kind"], r["low_res"]) for r in index} == {("posts", False), ("photos", False)}


def test_low_res_only_source_is_flagged(tmp_path):
    (tmp_path / "posts.jsonl").write_text(json.dumps({"id": "p", "media": [
        {"type": "photo", "id": "p", "url": "https://cdn.test/small", "low_res": True}]}) + "\n")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"i"))) as c:
            return await media.download_all(tmp_path, client=c)
    asyncio.run(run())
    (entry,) = [json.loads(line) for line in (tmp_path / "media_index.jsonl").read_text().splitlines()]
    assert entry["low_res"] is True and entry["status"] == "ok"


def test_estimate_and_low_disk_guard(tmp_path, monkeypatch):
    _profile(tmp_path)
    est = media.estimate(tmp_path)
    assert est["files_to_download"] == 5 and est["videos"] == 2  # link post has no source; v1 DASH, v2 progressive
    assert est["videos_without_estimate"] == 2  # duration_s missing in these test records

    class Usage:
        free = 0.5e9
    monkeypatch.setattr(media.shutil, "disk_usage", lambda p: Usage)

    async def run():
        handler = lambda r: (_ for _ in ()).throw(AssertionError("must not download when the disk is full"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await media.download_all(tmp_path, client=c, min_free_gb=1.0)
    s = asyncio.run(run())
    assert s["ok"] == 0
    index = [json.loads(line) for line in (tmp_path / "media_index.jsonl").read_text().splitlines()]
    assert all("disk space low" in r["reason"] for r in index if r["status"] == "missing" and r["media_id"] != "L")


def test_disk_full_while_writing_is_recorded_not_raised(tmp_path, monkeypatch):
    (tmp_path / "photos.jsonl").write_text(json.dumps({"id": "p", "media": [
        {"type": "photo", "id": "p", "url": "https://cdn.test/x"}]}) + "\n")
    real_open = Path.open

    def full_disk(self, mode="r", *a, **k):
        if "w" in mode and self.name.endswith(".part"):
            raise OSError(28, "No space left on device")
        return real_open(self, mode, *a, **k)
    monkeypatch.setattr(Path, "open", full_disk)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x"))) as c:
            return await media.download_all(tmp_path, client=c)
    s = asyncio.run(run())
    assert s["missing"] == 1
    (entry,) = [json.loads(line) for line in (tmp_path / "media_index.jsonl").read_text().splitlines()]
    assert "No space left on device" in entry["reason"] and not list(tmp_path.rglob("*.part"))
