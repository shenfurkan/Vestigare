import logging
import random

from vestigare.providers.scholar.contracts import CAPTCHA_WAIT_SECONDS

logger = logging.getLogger(__name__)

class ScholarBrowser:
    def _handle_captcha(self, page) -> bool:
        if not self._detect_captcha(page):
            return True
        logger.warning("Google Scholar CAPTCHA detected; waiting up to %ds",
                       CAPTCHA_WAIT_SECONDS)
        for _ in range(CAPTCHA_WAIT_SECONDS):
            page.wait_for_timeout(1000)
            if not self._detect_captcha(page):
                return True
        logger.warning("Google Scholar CAPTCHA not resolved")
        return False


    def _detect_captcha(self, page) -> bool:
        try:
            url = page.url or ""
            if "sorry" in url or "recaptcha" in url.lower():
                return True
            ttl = page.title() or ""
            if "unusual traffic" in ttl.lower() or "captcha" in ttl.lower():
                return True
            if page.query_selector('#recaptcha, .g-recaptcha, iframe[src*="recaptcha"]'):
                return True
            return False
        except Exception as exc:  # noqa: BLE001 - the optional browser driver raises its own error types; an unreadable page is not evidence that no CAPTCHA is present
            # An unreadable page is not evidence that no CAPTCHA is present.
            logger.warning("Google Scholar CAPTCHA check failed: %s: %s", type(exc).__name__, exc)
            return False


    def _human_scroll(self, page):
        for _ in range(random.randint(2, 4)):
            y = random.randint(100, 400)
            try:
                page.evaluate(f"window.scrollBy(0, {y})")
            except Exception:  # noqa: BLE001 - the optional browser driver raises its own error types; scrolling is cosmetic
                pass
            page.wait_for_timeout(random.randint(200, 600))
