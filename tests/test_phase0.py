import pytest

from contrails.cli import load_config
from contrails.worker import PageState, classify


@pytest.mark.parametrize("url,cookie,pw,text,want", [
    ("https://www.facebook.com/", True, False, "Home feed", PageState.LOGGED_IN),
    ("https://www.facebook.com/", False, True, "Log in", PageState.LOGIN_WALL),
    ("https://www.facebook.com/login/?next=x", True, False, "", PageState.LOGIN_WALL),
    ("https://www.facebook.com/checkpoint/123", True, False, "", PageState.CHECKPOINT),
    ("https://www.facebook.com/", True, False, "You’re Temporarily Blocked", PageState.BLOCKED),
])
def test_classify(url, cookie, pw, text, want):
    assert classify(url, cookie, pw, text, ["home feed"], True) is want


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


BASE = """
accounts:
  - {name: a, active: true, proxy: null}
  - {name: b, active: false, proxy: null}
caps: {max_pages: 3, max_items: 50, dry_run: false}
"""


def test_overlay_merges_caps(tmp_path):
    cfg = load_config([write(tmp_path, "base.yaml", BASE), write(tmp_path, "o.yaml", "caps: {max_pages: 500}")])
    assert cfg["caps"] == {"max_pages": 500, "max_items": 50, "dry_run": False}


def test_two_active_accounts_without_proxies_refused(tmp_path):
    two = BASE.replace("b, active: false", "b, active: true")
    with pytest.raises(SystemExit, match="proxy"):
        load_config([write(tmp_path, "c.yaml", two)])


class FakeCtx:
    def __init__(self, pages):
        self.pages = pages

    def on(self, event, cb):
        pass


def test_wait_until_closed_returns_when_window_closed():
    import asyncio
    from contrails.cli import wait_until_closed
    asyncio.run(asyncio.wait_for(wait_until_closed(FakeCtx([]), None), 2))


def test_wait_until_closed_times_out():
    import asyncio
    from contrails.cli import wait_until_closed
    asyncio.run(asyncio.wait_for(wait_until_closed(FakeCtx(["page"]), 1.5), 4))
