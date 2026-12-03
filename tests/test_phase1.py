import asyncio
import json
import os
import random
import time

import pytest

from contrails.capture import request_meta, top_level_errors
from contrails.ratelimit import RateLimiter, RunLog, StopCrawl
from contrails.resolver import normalize, on_profile, section_url
from contrails.worker import PageState, classify, lock_profile

TASK_URLS = {
    "https://www.facebook.com/TinyTrouble3/reels/": ("TinyTrouble3", "https://www.facebook.com/TinyTrouble3/reels/"),
    "https://www.facebook.com/digitalsophiaaa/reels/": ("digitalsophiaaa", "https://www.facebook.com/digitalsophiaaa/reels/"),
    "https://www.facebook.com/profile.php?id=61596767847159&sk=reels_tab":
        ("61596767847159", "https://www.facebook.com/profile.php?id=61596767847159&sk=reels_tab"),
    "https://www.facebook.com/Alexander.Blake5p/reels/": ("Alexander.Blake5p", "https://www.facebook.com/Alexander.Blake5p/reels/"),
    "https://www.facebook.com/profile.php?id=61596822062123&sk=reels_tab":
        ("61596822062123", "https://www.facebook.com/profile.php?id=61596822062123&sk=reels_tab"),
    "https://www.facebook.com/alexnazarovfilm/reels/": ("alexnazarovfilm", "https://www.facebook.com/alexnazarovfilm/reels/"),
    "https://www.facebook.com/profile.php?id=100046911284829&sk=reels_tab":
        ("100046911284829", "https://www.facebook.com/profile.php?id=100046911284829&sk=reels_tab"),
    "https://www.facebook.com/profile.php?id=61595419017309&sk=reels_tab":
        ("61595419017309", "https://www.facebook.com/profile.php?id=61595419017309&sk=reels_tab"),
}


@pytest.mark.parametrize("url", TASK_URLS)
def test_task_urls_normalize(url):
    key, reels = TASK_URLS[url]
    ref = normalize(url)
    assert ref.key == key and section_url(ref, "reels") == reels


@pytest.mark.parametrize("url", [
    "https://evilfacebook.com/x", "https://www.facebook.com/reel/123", "https://www.facebook.com/watch/?v=1",
    "https://www.facebook.com/someone/videos/123", "https://www.facebook.com/profile.php?sk=reels_tab",
])
def test_non_profile_urls_rejected(url):
    with pytest.raises(ValueError):
        normalize(url)


def test_on_profile():
    by_id = normalize("https://www.facebook.com/profile.php?id=42&sk=reels_tab")
    assert on_profile("https://www.facebook.com/profile.php?id=42&sk=reels_tab", by_id)
    assert on_profile("https://www.facebook.com/people/Some-Name/42/", by_id)
    assert not on_profile("https://www.facebook.com/", by_id)
    vanity = normalize("https://www.facebook.com/TinyTrouble3/reels/")
    assert on_profile("https://www.facebook.com/tinytrouble3/reels/", vanity)
    assert not on_profile("https://www.facebook.com/other/reels/", vanity)


P = "https://www.facebook.com/TinyTrouble3/reels/"


@pytest.mark.parametrize("url,cookie,text,on_page,want", [
    (P, True, "Posts About Reels", True, PageState.PROFILE_OK),
    (P, True, "Posts About Reels", False, PageState.UNKNOWN),      # redirected off the profile
    (P, True, "Something unexpected", True, PageState.UNKNOWN),    # no marker
    (P, True, "", True, PageState.UNKNOWN),                        # blank page
    (P, True, "This content isn’t available right now", True, PageState.UNAVAILABLE),
    (P, False, "Reels", True, PageState.LOGIN_WALL),
    ("https://www.facebook.com/checkpoint/1", True, "Reels", True, PageState.CHECKPOINT),
    (P, True, "Reels. You're Temporarily Blocked", True, PageState.BLOCKED),
])
def test_guard_classify(url, cookie, text, on_page, want):
    assert classify(url, cookie, False, text, ["Reels"], on_page, ok=PageState.PROFILE_OK) is want


def test_profile_lock_exclusive(tmp_path):
    first = lock_profile(tmp_path / "acct1")
    with pytest.raises(SystemExit, match="another contrails process"):
        lock_profile(tmp_path / "acct1")
    first.close()
    lock_profile(tmp_path / "acct1").close()  # released


def test_profile_lock_respects_live_chrome(tmp_path):
    d = tmp_path / "acct1"
    d.mkdir()
    os.symlink(f"host-{os.getpid()}", d / "SingletonLock")  # our pid is alive
    with pytest.raises(SystemExit, match="another Chrome"):
        lock_profile(d)
    (d / "SingletonLock").unlink()
    os.symlink("host-999999999", d / "SingletonLock")  # dead pid: stale lock is ignored
    lock_profile(d).close()


def test_request_meta_strips_tokens():
    post = "av=100&__user=100&fb_dtsg=SECRET&lsd=X&fb_api_req_friendly_name=ProfileReelsQuery&doc_id=123&variables=%7B%22id%22%3A1%7D"
    meta = request_meta(post)
    assert meta == {"fb_api_req_friendly_name": "ProfileReelsQuery", "doc_id": "123", "variables": '{"id":1}',
                    "form_keys": ["__user", "av", "doc_id", "fb_api_req_friendly_name", "fb_dtsg", "lsd", "variables"]}
    assert "SECRET" not in str(meta)
    assert request_meta(None) == {}


def test_top_level_errors():
    ok = b'{"data":{"text":"\\"errors\\" in a post"}}\n{"label":"x","data":{}}'
    assert top_level_errors(ok) == []
    bad = b'for (;;);{"errors":[{"message":"Rate limit exceeded"}]}'
    assert top_level_errors(bad) == [{"message": "Rate limit exceeded"}]


CFG = {"min_wait_s": 3, "max_wait_s": 10, "median_wait_s": 4.5, "max_actions_per_hour": 5, "max_actions_per_day": 8}


async def _no_sleep(_):
    pass


def test_limiter_waits_in_bounds_and_logged(tmp_path):
    log = RunLog(tmp_path / "a.jsonl")
    lim = RateLimiter({**CFG, "max_actions_per_hour": 10_000, "max_actions_per_day": 10_000}, log, random.Random(1), _no_sleep)
    draws = [lim.draw() for _ in range(2000)]
    assert min(draws) >= 3 and max(draws) <= 10
    assert sorted(draws)[1000] < 6  # most waits are short
    asyncio.run(lim.acquire("scroll", "p1"))
    types = [json.loads(line)["type"] for line in (tmp_path / "a.jsonl").read_text().splitlines()]
    assert types == ["wait", "action"]


def _limiter_with_history(tmp_path, ages_s):
    path = tmp_path / "a.jsonl"
    now = time.time()
    path.write_text("".join(json.dumps({"ts": now - a, "type": "action"}) + "\n" for a in ages_s))
    return RateLimiter(CFG, RunLog(path), random.Random(1), _no_sleep)


def test_limiter_allows_under_caps(tmp_path):
    lim = _limiter_with_history(tmp_path, [7200] * 3 + [60] * 4)  # 4 this hour, 7 today
    asyncio.run(lim.acquire("scroll", "p1"))


def test_limiter_hour_cap(tmp_path):
    lim = _limiter_with_history(tmp_path, [60] * 5)  # hour cap 5 reached
    with pytest.raises(StopCrawl, match="rate cap"):
        asyncio.run(lim.acquire("scroll", "p1"))


def test_limiter_day_cap_ignores_older_than_a_day(tmp_path):
    lim = _limiter_with_history(tmp_path, [7200] * 8)  # day cap 8 reached
    with pytest.raises(StopCrawl, match="rate cap"):
        asyncio.run(lim.acquire("scroll", "p1"))
    lim = _limiter_with_history(tmp_path, [90000] * 8)  # all older than 24h
    asyncio.run(lim.acquire("scroll", "p1"))


@pytest.mark.parametrize("url,section,want", [
    ("https://www.facebook.com/TinyTrouble3/reels/", "posts", "https://www.facebook.com/TinyTrouble3/"),
    ("https://www.facebook.com/TinyTrouble3/reels/", "about", "https://www.facebook.com/TinyTrouble3/about"),
    ("https://www.facebook.com/TinyTrouble3/reels/", "photos", "https://www.facebook.com/TinyTrouble3/photos"),
    ("https://www.facebook.com/profile.php?id=42&sk=reels_tab", "posts", "https://www.facebook.com/profile.php?id=42"),
    ("https://www.facebook.com/profile.php?id=42&sk=reels_tab", "about", "https://www.facebook.com/profile.php?id=42&sk=about"),
    ("https://www.facebook.com/profile.php?id=42&sk=reels_tab", "photos", "https://www.facebook.com/profile.php?id=42&sk=photos"),
])
def test_section_urls(url, section, want):
    assert section_url(normalize(url), section) == want
