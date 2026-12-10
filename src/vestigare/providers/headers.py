import random
import re
import threading


# Plain HTTP requests have no browser engine, so they present a Chromium
# identity. Each profile carries matching client hints, because anti-bot checks
# compare the whole bundle rather than the User-Agent alone.
_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
)


def _profile(user_agent: str) -> dict:
    major = re.search(r"Chrome/(\d+)", user_agent).group(1)
    if "Windows" in user_agent:
        platform, platform_header = "Win32", "Windows"
    elif "Macintosh" in user_agent:
        platform, platform_header = "MacIntel", "macOS"
    else:
        platform, platform_header = "Linux x86_64", "Linux"
    return {
        "user_agent": user_agent,
        "platform": platform,
        "platform_header": platform_header,
        "sec_ch_ua": (
            f'"Not_A Brand";v="24", "Chromium";v="{major}", '
            f'"Google Chrome";v="{major}"'
        ),
        "languages": ("en-US", "en"),
    }


BROWSER_PROFILES = tuple(_profile(user_agent) for user_agent in _USER_AGENTS)
_SESSION = threading.local()


def get_browser_profile() -> dict:
    return random.choice(BROWSER_PROFILES)


def get_session_profile() -> dict:
    """Keep one coherent profile per thread so sequential requests do not change identity."""
    profile = getattr(_SESSION, "profile", None)
    if profile is None:
        profile = get_browser_profile()
        _SESSION.profile = profile
    return profile


def rotate_user_agent(profile: dict = None) -> str:
    """Return one profile's agent; callers that also set client hints must reuse the same profile."""
    return (profile or get_session_profile())["user_agent"]


def get_default_headers(profile: dict = None) -> dict:
    profile = profile or get_session_profile()
    return {
        "User-Agent": profile["user_agent"],
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-CH-UA": profile["sec_ch_ua"],
        "Sec-CH-UA-Mobile": "?0",
        "Sec-CH-UA-Platform": f'"{profile["platform_header"]}"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
        "DNT": "1",
    }
