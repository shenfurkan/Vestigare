import logging
import os
import random
import sys
import tempfile
from contextlib import contextmanager
from typing import List, Optional

logger = logging.getLogger(__name__)

CHROMIUM_FLAGS = [f for f in os.environ.get("CHROMIUM_FLAGS", "").split() if f]


def _launch_args(proxy: str = None) -> dict:
    args = ["--disable-blink-features=AutomationControlled"]
    args.extend(CHROMIUM_FLAGS)
    options = {"args": args}
    if proxy:
        options["proxy"] = {"server": proxy}
    return options


def _native_platform() -> str:
    if sys.platform == "win32":
        return "Win32"
    if sys.platform == "darwin":
        return "MacIntel"
    return "Linux x86_64"


@contextmanager
def browser_session(proxy: str = None, headless: bool = True):
    """Launch Chromium with stealth patches and a browser identity that matches this host."""
    from playwright.sync_api import sync_playwright

    try:
        from playwright_stealth import Stealth
    except ImportError:
        Stealth = None

    manager = sync_playwright()
    if Stealth is not None:
        manager = Stealth(
            navigator_platform_override=_native_platform(),
            navigator_languages_override=("en-US", "en"),
        ).use_sync(manager)
    with manager as p:
        browser = p.chromium.launch(headless=headless, **_launch_args(proxy=proxy))
        try:
            yield browser
        finally:
            browser.close()


def _new_context(browser):
    major = browser.version.split(".")[0]
    return browser.new_context(
        locale="en-US",
        extra_http_headers={
            # Match the brands reported by this Chromium build; the stealth
            # package's default header says "Chrome" while userAgentData says
            # "Google Chrome", which is itself a fingerprint.
            "Sec-CH-UA": (
                f'"Google Chrome";v="{major}", "Not/A)Brand";v="8", '
                f'"Chromium";v="{major}"'
            ),
        },
        viewport={"width": random.randint(1280, 1440),
                   "height": random.randint(800, 900)},
        accept_downloads=True,
    )


def _wait_cloudflare(page, max_seconds: int = 20):
    """Wait for Cloudflare / hCaptcha Turnstile challenge iframes to resolve."""
    deadline_ms = max_seconds * 1000
    elapsed = 0
    while elapsed < deadline_ms:
        try:
            has_iframe = page.query_selector(
                'iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"]'
            )
            if not has_iframe:
                return
        except Exception:  # noqa: BLE001 - the optional browser driver raises its own error types; an unreadable page ends the challenge wait
            return
        page.wait_for_timeout(500)
        elapsed += 500


def _click_and_download(page, selectors: Optional[List[str]], timeout_ms: int) -> Optional[bytes]:
    if not selectors:
        selectors = [
            'a:has-text("Slow Download")',
            'a:has-text("Download")',
            'button:has-text("Download")',
            'a[href$=".pdf"]',
        ]
    for sel in selectors:
        btn = page.query_selector(sel)
        if not btn:
            continue
        try:
            with page.expect_download(timeout=timeout_ms) as dl_info:
                btn.click()
            download = dl_info.value
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
            tmp.close()
            download.save_as(tmp.name)
            with open(tmp.name, "rb") as f:
                content = f.read()
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
            return content
        except Exception as e:  # noqa: BLE001 - the optional browser driver raises its own error types; the remaining selectors still get their chance
            logger.debug("Browser click on selector %s failed: %s", sel, e)
    return None


def download_via_browser(
    url: str,
    proxy: str = None,
    click_selectors: Optional[List[str]] = None,
    wait_cloudflare: bool = False,
    timeout_ms: int = 60_000,
    headless: bool = True,
) -> Optional[bytes]:
    """Download a file using Playwright browser context."""
    try:
        with browser_session(proxy=proxy, headless=headless) as browser:
            context = _new_context(browser)
            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_timeout(random.randint(1000, 2500))

                if wait_cloudflare:
                    _wait_cloudflare(page)

                content = _click_and_download(page, click_selectors, timeout_ms)
                return content
            finally:
                context.close()
    except ImportError:
        logger.error("Playwright not installed.")
        return None
    except Exception as e:  # noqa: BLE001 - the optional browser driver raises its own error types; the caller reports the missing content
        logger.debug("download_via_browser failed for %s: %s", url, e)
        return None
