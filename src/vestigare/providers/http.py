import logging
import os
import random
import threading
import time
from functools import wraps
from urllib.parse import urlparse

import requests
import urllib3

from vestigare.providers.headers import get_default_headers

logger = logging.getLogger(__name__)

_INSECURE_SET = False
DEFAULT_TIMEOUT = (3, 8)  # (connect_timeout, read_timeout)

# A provider call fails at its transport or at its response payload; both are
# recorded with their reason, while programming errors still surface.
PROVIDER_REQUEST_ERRORS = (
    requests.RequestException,
    ValueError,
    TypeError,
    KeyError,
)


def _is_insecure():
    return os.environ.get("VESTIGARE_INSECURE", "").lower() in ("1", "true", "yes")


def _ensure_warnings_disabled():
    if _is_insecure():
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


_ensure_warnings_disabled()


_PROXY_STATE = threading.local()
# Local services (FlareSolverr, loopback) are reached directly, as NO_PROXY did before.
_DIRECT_HOSTS = frozenset({"localhost", "127.0.0.1", "flaresolverr"})


def _apply_proxy(url, kwargs):
    """Translate the providers' ``proxy=`` keyword into requests' ``proxies``.

    requests has no ``proxy`` keyword; passing it raised TypeError on every call.
    Without an explicit proxy the calling thread's :func:`set_proxy` value applies.
    """
    proxy = kwargs.pop("proxy", None) or getattr(_PROXY_STATE, "url", None)
    if proxy and "proxies" not in kwargs and urlparse(url).hostname not in _DIRECT_HOSTS:
        kwargs["proxies"] = {"http": proxy, "https": proxy}


def http_get(url, **kwargs):
    _apply_proxy(url, kwargs)
    kwargs.setdefault("verify", not _is_insecure())
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    headers = get_default_headers()
    if "headers" in kwargs and kwargs["headers"]:
        headers.update(kwargs["headers"])
    kwargs["headers"] = headers
    return requests.get(url, **kwargs)


def http_post(url, **kwargs):
    _apply_proxy(url, kwargs)
    kwargs.setdefault("verify", not _is_insecure())
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    headers = get_default_headers()
    if "headers" in kwargs and kwargs["headers"]:
        headers.update(kwargs["headers"])
    kwargs["headers"] = headers
    return requests.post(url, **kwargs)


def http_head(url, **kwargs):
    _apply_proxy(url, kwargs)
    kwargs.setdefault("verify", not _is_insecure())
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    headers = get_default_headers()
    if "headers" in kwargs and kwargs["headers"]:
        headers.update(kwargs["headers"])
    kwargs["headers"] = headers
    return requests.head(url, **kwargs)


def http_get_with_retry(
    url,
    max_retries=2,
    backoff=1.5,
    retry_statuses=(429, 502, 503, 504),
    **kwargs,
) -> requests.Response:
    """http_get with backoff retries for selected statuses and network errors.

    Makes ``max_retries + 1`` attempts and always returns the last response or
    raises the last network error; a negative ``max_retries`` raises
    ``ValueError`` instead of silently returning ``None``.
    """
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise ValueError("max_retries must be a non-negative integer")
    for attempt in range(max_retries + 1):
        try:
            r = http_get(url, **kwargs)
            if r.status_code in retry_statuses and attempt < max_retries:
                delay = backoff * (2 ** attempt) + random.uniform(0, 0.75)
                time.sleep(delay)
                continue
            return r
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            if attempt < max_retries:
                delay = backoff * (2 ** attempt) + random.uniform(0, 0.75)
                time.sleep(delay)
                continue
            raise e
    raise RuntimeError("unreachable: the final attempt returns or raises")


def http_session():
    sess = requests.Session()
    sess.verify = not _is_insecure()
    sess.headers.update(get_default_headers())
    proxy = getattr(_PROXY_STATE, "url", None)
    if proxy:
        sess.proxies.update({"http": proxy, "https": proxy})
    return sess


def set_proxy(proxy_url: str):
    """Use ``proxy_url`` for this thread's later requests (``None`` clears it).

    Thread-local, so one batch item's proxy never leaks into another worker or a
    later no-proxy resolve; the process environment is left untouched.
    """
    _PROXY_STATE.url = proxy_url or None


def run_with_proxy(proxy_url, function, *args, **kwargs):
    """Run ``function`` in a worker thread with the caller's proxy, then clear it."""
    set_proxy(proxy_url)
    try:
        return function(*args, **kwargs)
    finally:
        set_proxy(None)


_FLARESOLVERR_URL = os.environ.get("FLARESOLVERR_URL", "http://flaresolverr:8191/v1")
# Only an explicitly configured session is reused: FlareSolverr rejects requests
# that name a session it never created.
_FLARESOLVERR_SESSION = os.environ.get("FLARESOLVERR_SESSION", "")


def _flaresolverr_payload(cmd: str, url: str, kwargs: dict) -> dict:
    """Build a FlareSolverr command payload.

    Callers pass ``timeout`` in seconds (the requests convention); FlareSolverr's
    ``maxTimeout`` is milliseconds. ``cookies`` is a FlareSolverr cookie list and
    ``session`` names a session the caller has created.
    """
    timeout = float(kwargs.get("timeout", 60))
    payload = {"cmd": cmd, "url": url, "maxTimeout": int(timeout * 1000)}
    session = kwargs.get("session") or _FLARESOLVERR_SESSION
    if session:
        payload["session"] = session
    if kwargs.get("headers"):
        payload["headers"] = kwargs["headers"]
    if kwargs.get("cookies"):
        payload["cookies"] = kwargs["cookies"]
    return payload


def _plain_request(kwargs: dict) -> dict:
    """Translate FlareSolverr kwargs for the direct-request fallback."""
    fallback = {k: v for k, v in kwargs.items() if k not in ("cookies", "session")}
    cookies = kwargs.get("cookies")
    if cookies:
        fallback["cookies"] = (
            cookies if isinstance(cookies, dict)
            else {c["name"]: c["value"] for c in cookies}
        )
    return fallback


def flaresolverr_get(url: str, **kwargs):
    """Fetch URL via FlareSolverr to bypass Cloudflare/DDoS-Guard."""
    payload = _flaresolverr_payload("request.get", url, kwargs)
    try:
        resp = requests.post(_FLARESOLVERR_URL, json=payload, timeout=float(kwargs.get("timeout", 60)) + 5)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "ok":
            solution = data.get("solution", {})
            resp_obj = requests.Response()
            resp_obj.status_code = solution.get("status", 200)
            resp_obj._content = solution.get("response", "").encode()
            resp_obj.headers.update(solution.get("headers", {}))
            resp_obj.url = url
            return resp_obj
        logger.warning("FlareSolverr error: %s", data.get("message", "unknown"))
    except (requests.RequestException, ValueError) as e:
        # FlareSolverr may be down or return a non-JSON body; the direct request
        # below is the fallback, so only that external call boundary is guarded.
        logger.warning("FlareSolverr request failed: %s", e)
    return http_get(url, **_plain_request(kwargs))


def flaresolverr_post(url: str, **kwargs):
    """POST via FlareSolverr to bypass Cloudflare/DDoS-Guard."""
    payload = _flaresolverr_payload("request.post", url, kwargs)
    if kwargs.get("data"):
        payload["postData"] = kwargs["data"]
    if kwargs.get("json"):
        import json
        payload["postData"] = json.dumps(kwargs["json"])

    try:
        resp = requests.post(_FLARESOLVERR_URL, json=payload, timeout=float(kwargs.get("timeout", 60)) + 5)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "ok":
            solution = data.get("solution", {})
            resp_obj = requests.Response()
            resp_obj.status_code = solution.get("status", 200)
            resp_obj._content = solution.get("response", "").encode()
            resp_obj.headers.update(solution.get("headers", {}))
            resp_obj.url = url
            return resp_obj
        logger.warning("FlareSolverr error: %s", data.get("message", "unknown"))
    except (requests.RequestException, ValueError) as e:
        # Same fallback contract as flaresolverr_get: a failed solver is not a
        # failed POST, so complete it with a direct request.
        logger.warning("FlareSolverr request failed: %s", e)
    return http_post(url, **_plain_request(kwargs))


def flaresolverr_create_session(session: str = None):
    """Create a persistent FlareSolverr session, so later requests reuse its solved challenge."""
    name = session or _FLARESOLVERR_SESSION
    if not name:
        logger.warning("FlareSolverr session name not configured")
        return False
    payload = {"cmd": "sessions.create", "session": name}
    try:
        resp = requests.post(_FLARESOLVERR_URL, json=payload, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        return data.get("status") == "ok"
    except (requests.RequestException, ValueError) as e:
        # Callers fall back to a session-less request when the solver is absent.
        logger.warning("FlareSolverr session create failed: %s", e)
    return False


def flaresolverr_destroy_session(session: str = None):
    """Destroy FlareSolverr session."""
    name = session or _FLARESOLVERR_SESSION
    if not name:
        return False
    payload = {"cmd": "sessions.destroy", "session": name}
    try:
        resp = requests.post(_FLARESOLVERR_URL, json=payload, timeout=30)
        return resp.json().get("status") == "ok"
    except (requests.RequestException, ValueError) as e:
        # Cleanup is best effort; the next solver request starts a fresh session.
        logger.warning("FlareSolverr session destroy failed: %s", e)
    return False


def retry_with_backoff(max_retries=3, base_delay=2, max_delay=30):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    if attempt == max_retries - 1:
                        raise
                    delay = min(base_delay * (2 ** attempt), max_delay)
                    delay += random.uniform(0, 1)
                    logger.debug("Retry %d/%d after %.1fs: %s",
                                 attempt + 1, max_retries, delay, e)
                    time.sleep(delay)
            return None
        return wrapper
    return decorator
