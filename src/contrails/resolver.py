"""Normalize Facebook profile URLs and build section URLs. Video URLs come in phase 8."""
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

FB = "https://www.facebook.com"
PROFILE_TABS = {"reels", "videos", "photos", "about", "posts"}
NOT_PROFILES = {"reel", "watch", "videos", "groups", "pages", "photo", "photo.php", "story.php",
                "permalink.php", "login", "checkpoint", "share", "events", "marketplace", "people"}


@dataclass(frozen=True)
class ProfileRef:
    key: str  # output folder name: numeric id or vanity
    vanity: str | None = None
    numeric_id: str | None = None


def normalize(url: str) -> ProfileRef:
    u = urlsplit(url.strip())
    host = u.netloc.lower()
    if host != "facebook.com" and not host.endswith(".facebook.com"):
        raise ValueError(f"not a facebook.com URL: {url}")
    parts = [p for p in u.path.split("/") if p]
    if parts[:1] == ["profile.php"]:
        ids = parse_qs(u.query).get("id", [])
        if not ids or not ids[0].isdigit():
            raise ValueError(f"profile.php URL without a numeric id: {url}")
        return ProfileRef(key=ids[0], numeric_id=ids[0])
    if not parts or parts[0].lower() in NOT_PROFILES or (len(parts) > 1 and parts[1] not in PROFILE_TABS) or len(parts) > 2:
        raise ValueError(f"not a profile URL (video/reel URLs are resolved in phase 8): {url}")
    return ProfileRef(key=parts[0], vanity=parts[0])


def section_url(ref: ProfileRef, section: str) -> str:
    if section != "reels":
        raise ValueError(f"section {section!r} not supported until phase 4")
    if ref.vanity:
        return f"{FB}/{ref.vanity}/reels/"
    return f"{FB}/profile.php?id={ref.numeric_id}&sk=reels_tab"


def on_profile(url: str, ref: ProfileRef) -> bool:
    """True if the browser is still on this profile (also after a profile.php -> /people/... redirect)."""
    u = urlsplit(url)
    parts = [p for p in u.path.split("/") if p]
    if ref.numeric_id and (ref.numeric_id in parse_qs(u.query).get("id", []) or ref.numeric_id in parts):
        return True
    return bool(ref.vanity and parts and parts[0].lower() == ref.vanity.lower())


def on_home(url: str) -> bool:
    return urlsplit(url).path in ("/", "/home.php")
