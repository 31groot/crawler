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


# section -> (path after /<vanity>/, sk= value for profile.php); posts live on the profile root
SECTIONS = {"posts": ("", None), "reels": ("reels/", "reels_tab"), "about": ("about", "about"), "photos": ("photos", "photos"),
            # fallback slugs only: the real sub-page URLs are read from the About overview's links
            "about_details": ("directory_basic_info", "directory_basic_info"),
            "about_contact": ("directory_contact_info", "directory_contact_info")}


def section_url(ref: ProfileRef, section: str) -> str:
    if section not in SECTIONS:
        raise ValueError(f"unknown section {section!r}; known: {', '.join(SECTIONS)}")
    path, sk = SECTIONS[section]
    if ref.vanity:
        return f"{FB}/{ref.vanity}/{path}"
    return f"{FB}/profile.php?id={ref.numeric_id}" + (f"&sk={sk}" if sk else "")


def on_profile(url: str, ref: ProfileRef) -> bool:
    """True if the browser is still on this profile (also after a profile.php -> /people/... redirect)."""
    u = urlsplit(url)
    parts = [p for p in u.path.split("/") if p]
    if ref.numeric_id and (ref.numeric_id in parse_qs(u.query).get("id", []) or ref.numeric_id in parts):
        return True
    return bool(ref.vanity and parts and parts[0].lower() == ref.vanity.lower())


def on_home(url: str) -> bool:
    return urlsplit(url).path in ("/", "/home.php")
