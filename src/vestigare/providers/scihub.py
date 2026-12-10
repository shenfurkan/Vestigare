import logging
import random
import re
import time
import uuid

from lxml.etree import HTML, ParserError
from requests.adapters import HTTPAdapter

from vestigare.providers.http import (
    PROVIDER_REQUEST_ERRORS,
    flaresolverr_create_session,
    flaresolverr_destroy_session,
    flaresolverr_get,
    http_session,
)
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.providers.domains import DomainManager
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.headers import get_default_headers

logger = logging.getLogger(__name__)

PDF_XPATHS = [
    '//div[@id="article"]/embed[1]',
    '//div[@id="article"]/iframe[1]',
    '//iframe[@id="pdf"]',
    '//embed[@id="pdf"]',
    '//embed[@type="application/pdf"]',
    '//iframe[contains(@src, ".pdf")]',
]

CAPTCHA_IMAGE_XPATHS = [
    '//img[@id="captcha"]',
]

# The mirror sets this cookie after its Cloudflare Turnstile check and then trusts
# the bare value, so replaying it through FlareSolverr skips the interactive gate.
VERIFICATION_COOKIE = {"name": "scihub_verified", "value": "1"}
VERIFICATION_MARKERS = ("verify-turnstile", "cf-turnstile")
TASK_ID_PATTERN = re.compile(r'taskId\s*=\s*["\']([0-9a-fA-F]+)["\']')
TASK_POLL_INTERVAL = 2.0
TASK_POLL_MAX_ATTEMPTS = 30
TASK_POLL_TIMEOUT = 60.0
# Cloudflare's challenge usually clears in ~15 s but has been observed to need
# ~30 s; a 60 s ceiling keeps a slow solve from being discarded as a failure.
FLARESOLVERR_TIMEOUT = 60.0


class SciHubSource(BaseSource):
    name = "scihub"
    priority = 100

    def __init__(self, scihub_url: str = None, proxy: str = None,
                 scihub_urls: list = None, domain_db: str = None,
                 timeout: float = None):
        self.scihub_url = scihub_url
        self.proxy = proxy
        self.scihub_urls = scihub_urls or []
        self.timeout = timeout
        self.domain_manager = DomainManager(db_path=domain_db)

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        domains = set()
        max_attempts = 5

        failure = None
        for attempt in range(max_attempts):
            try:
                domain = self._choose_domain(domains)
                if not domain:
                    break
                domains.add(domain)

                result = self._try_domain(doi, domain, kwargs)
                if result.success:
                    return result

                logger.debug("SciHub attempt %d with %s failed: %s",
                             attempt + 1, domain, result.error)
            except PROVIDER_REQUEST_ERRORS as exc:
                # One mirror attempt failing must not abort the remaining ones;
                # the last transport/parse reason is reported at the end.
                failure = f"{type(exc).__name__}: {exc}"
                logger.debug("SciHub attempt %d error: %s", attempt + 1, failure)

            if attempt < max_attempts - 1:
                delay = random.uniform(0.5, 1.5)
                time.sleep(delay)

        detail = f": {failure}" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"All SciHub domains exhausted{detail}")

    def _choose_domain(self, exclude: set) -> str:
        if self.scihub_url and self.scihub_url not in exclude:
            return self.scihub_url

        if self.scihub_urls:
            for url in self.scihub_urls:
                if url not in exclude:
                    return url

        try:
            return self.domain_manager.get_next_domain(exclude)
        except RuntimeError:
            return None

    def _try_domain(self, doi: str, domain: str, kwargs: dict) -> DownloadResult:
        clean_domain = domain.replace("https://", "").replace("http://", "").strip("/")
        
        # 1. Try direct HTTP POST
        result = self._try_direct(doi, clean_domain)
        if result.success:
            self.domain_manager.mark_success(domain)
            return result

        # 2. If direct HTTP hit DDoS-Guard or failed, try Playwright Stealth
        pw_result = self._try_playwright(doi, clean_domain)
        if pw_result.success:
            self.domain_manager.mark_success(domain)
            return pw_result

        # 3. Fallback to FlareSolverr
        logger.info("Playwright failed on %s, trying FlareSolverr", domain)
        fs_result = self._try_flaresolverr(
            doi, clean_domain, timeout=kwargs.get("timeout") or self.timeout
        )
        if fs_result.success:
            self.domain_manager.mark_success(domain)
            return fs_result

        self.domain_manager.mark_failed(domain)
        return result

    def _try_direct(self, doi: str, domain: str) -> DownloadResult:
        try:
            sess = self._build_session()

            r = sess.post(
                f"https://{domain}/",
                data={"request": doi},
                timeout=12,
            )

            if self._is_ddos_guard_response(r):
                logger.info("DDoS-Guard detected on %s, retrying via FlareSolverr", domain)
                return self._try_flaresolverr(doi, domain, timeout=self.timeout)

            if r.status_code != 200:
                return DownloadResult(success=False, source=self.name,
                                      error=f"HTTP {r.status_code}")

            pdf_url = self._extract_pdf_url(r.text, domain)
            if not pdf_url:
                return DownloadResult(success=False, source=self.name,
                                      error="No PDF URL found on SciHub page")

            if self._is_captcha_html(r.text):
                return DownloadResult(success=False, source=self.name,
                                      error="CAPTCHA required on SciHub")

            pdf_r = sess.get(pdf_url, timeout=20)
            if pdf_r.status_code == 200 and is_valid_pdf(pdf_r.content):
                return DownloadResult(
                    success=True, content=pdf_r.content, source=self.name, url=pdf_url
                )

            return DownloadResult(success=False, source=self.name,
                                  error=f"Invalid PDF (Content-Type: {pdf_r.headers.get('Content-Type')})")
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the SciHub POST/redirect requests are guarded; keep the reason.
            return DownloadResult(
                success=False, source=self.name,
                error=f"SciHub direct request failed: {type(exc).__name__}: {exc}",
            )

    def _try_playwright(self, doi: str, domain: str) -> DownloadResult:
        try:
            from vestigare.providers.browser import _new_context, browser_session
        except ImportError:
            return DownloadResult(success=False, source=self.name, error="Playwright not installed")

        failure = None
        try:
            with browser_session(proxy=self.proxy) as browser:
                context = _new_context(browser)
                page = context.new_page()

                target_url = f"https://{domain}/{doi}"
                page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2000)

                content_html = page.content()
                pdf_url = self._extract_pdf_url(content_html, domain)

                if pdf_url:
                    sess = self._build_session()
                    pdf_r = sess.get(pdf_url, timeout=25)
                    if pdf_r.status_code == 200 and is_valid_pdf(pdf_r.content):
                        return DownloadResult(
                            success=True, content=pdf_r.content, source=self.name, url=pdf_url
                        )
        except Exception as e:  # noqa: BLE001 - the optional browser driver raises its own error types; the attempt is recorded as a failure
            failure = f"{type(e).__name__}: {e}"
            logger.debug("Playwright SciHub attempt error for %s: %s", domain, failure)

        detail = f": {failure}" if failure else ""
        return DownloadResult(
            success=False, source=self.name,
            error=f"Playwright SciHub bypass failed{detail}",
        )

    def _build_session(self):
        sess = http_session()
        adapter = HTTPAdapter(max_retries=2)
        sess.mount('http://', adapter)
        sess.mount('https://', adapter)

        if self.proxy:
            sess.proxies = {'http': self.proxy, 'https': self.proxy}

        return sess

    def _extract_pdf_url(self, html: str, domain: str) -> str:
        try:
            tree = HTML(html.encode('utf-8') if isinstance(html, str) else html)

            for xpath in PDF_XPATHS:
                elements = tree.xpath(xpath)
                if elements:
                    el = elements[0]
                    src = el.attrib.get('src') or el.attrib.get('original-url')
                    if src:
                        return self._normalize_url(src, domain)

            for a in tree.xpath('//a'):
                href = a.attrib.get('href', '')
                text = (a.text or '').lower()
                if 'download' in text and href.endswith('.pdf'):
                    return self._normalize_url(href, domain)

            for button in tree.xpath('//button'):
                onclick = button.attrib.get('onclick', '')
                if 'location.href=' in onclick and '.pdf' in onclick:
                    url = onclick.split('location.href=')[1].strip("'\"")
                    return self._normalize_url(url, domain)

        except (ParserError, ValueError, TypeError) as e:
            # lxml rejects malformed mirror HTML; the caller records the failed page.
            logger.debug("PDF URL extraction failed: %s", e)

        return None

    def _normalize_url(self, url: str, domain: str) -> str:
        if url.startswith('//'):
            return 'https:' + url
        elif url.startswith('/'):
            return f'https://{domain}' + url
        elif not url.startswith('http'):
            return f'https://{domain}/' + url
        return url

    def _is_ddos_guard_response(self, response) -> bool:
        if response.status_code == 403 and 'ddos-guard' in response.headers.get('Server', '').lower():
            return True
        if 'DDoS-Guard' in response.text or 'check your browser' in response.text.lower():
            return True
        return False

    def _is_captcha_html(self, html: str) -> bool:
        try:
            tree = HTML(html.encode('utf-8') if isinstance(html, str) else html)
            for xpath in CAPTCHA_IMAGE_XPATHS:
                if tree.xpath(xpath):
                    return True
        except (ParserError, ValueError, TypeError):
            # Unparseable HTML cannot be checked for a CAPTCHA image; the
            # request path reports the invalid response separately.
            pass
        return False

    def _try_flaresolverr(self, doi: str, domain: str, timeout=None) -> DownloadResult:
        """Use FlareSolverr to bypass DDoS-Guard/Cloudflare on SciHub.

        Both page fetches share one FlareSolverr session: Cloudflare can time out a
        second challenge solve right after the first, while the reused session keeps
        its clearance and returns the article page directly.
        """
        session = f"vestigare_{uuid.uuid4().hex[:12]}"
        if not flaresolverr_create_session(session):
            session = None
        try:
            url = f"https://{domain}/{doi}"
            headers = get_default_headers()
            r = flaresolverr_get(url, headers=headers, timeout=FLARESOLVERR_TIMEOUT,
                                 session=session)
            if r.status_code != 200:
                return DownloadResult(success=False, source=self.name,
                                      error=f"FlareSolverr HTTP {r.status_code}")

            html = r.text
            if self._is_verification_page(html):
                cookie = {**VERIFICATION_COOKIE, "domain": domain, "path": "/"}
                r = flaresolverr_get(url, headers=headers, timeout=FLARESOLVERR_TIMEOUT,
                                     cookies=[cookie], session=session)
                if r.status_code != 200:
                    return DownloadResult(success=False, source=self.name,
                                          error=f"FlareSolverr HTTP {r.status_code} after verification")
                html = r.text
                if self._is_verification_page(html):
                    return DownloadResult(success=False, source=self.name,
                                          error="SciHub verification gate blocked the request")

            pdf_url = self._extract_pdf_url(html, domain)
            metadata = {}
            if not pdf_url:
                task_id = self._extract_task_id(html)
                if not task_id:
                    return DownloadResult(success=False, source=self.name,
                                          error="No PDF URL found via FlareSolverr")
                task = self._poll_task_status(domain, task_id, timeout)
                if not task or not task.get("pdf_url"):
                    return DownloadResult(success=False, source=self.name,
                                          error=f"SciHub download task {task_id} did not produce a PDF")
                pdf_url = self._normalize_url(task["pdf_url"], domain)
                metadata = self._task_metadata(task)

            result = self._download_pdf(pdf_url)
            result.metadata = metadata
            return result
        except PROVIDER_REQUEST_ERRORS as e:
            # Only the solver requests and page parsing are guarded; keep the reason.
            return DownloadResult(
                success=False, source=self.name,
                error=f"FlareSolverr error: {type(e).__name__}: {e}",
            )
        finally:
            if session:
                flaresolverr_destroy_session(session)

    def _is_verification_page(self, html: str) -> bool:
        return any(marker in html for marker in VERIFICATION_MARKERS)

    def _extract_task_id(self, html: str) -> str:
        match = TASK_ID_PATTERN.search(html)
        return match.group(1) if match else None

    def _poll_task_status(self, domain: str, task_id: str, timeout=None) -> dict:
        """Poll a mirror download task; return its data on success, else None.

        The page polls the same JSON endpoint every 2 s; ``timeout`` (seconds) is
        the caller's call budget, capped so a stalled mirror cannot hold the
        source open indefinitely.
        """
        budget = min(float(timeout or TASK_POLL_TIMEOUT), TASK_POLL_TIMEOUT)
        deadline = time.monotonic() + budget
        session = self._build_session()
        session.cookies.set(VERIFICATION_COOKIE["name"], VERIFICATION_COOKIE["value"],
                            domain=domain, path="/")
        api_url = f"https://{domain}/api/check-status"

        for attempt in range(TASK_POLL_MAX_ATTEMPTS):
            try:
                r = session.get(api_url, params={"task_id": task_id}, timeout=15)
                payload = r.json() if r.status_code == 200 else {}
            except PROVIDER_REQUEST_ERRORS as e:
                # One poll can time out while the mirror task continues; keep polling.
                logger.debug("SciHub task poll failed: %s: %s", type(e).__name__, e)
                payload = {}
            if not isinstance(payload, dict):
                payload = {}

            status = payload.get("status")
            if status == "completed":
                data = payload.get("data")
                return data if isinstance(data, dict) else {}
            if status == "error":
                logger.info("SciHub task %s failed: %s", task_id, payload.get("message"))
                return None

            if attempt < TASK_POLL_MAX_ATTEMPTS - 1:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(TASK_POLL_INTERVAL, remaining))
        return None

    def _task_metadata(self, task: dict) -> dict:
        authors = task.get("authors") or []
        return {
            "doi": task.get("doi"),
            "title": task.get("title"),
            "authors": "; ".join(authors) if isinstance(authors, list) else authors,
            "year": task.get("year"),
            "journal": task.get("journal"),
        }

    def _download_pdf(self, pdf_url: str) -> DownloadResult:
        """Download a PDF with the mirror's browser headers, then via FlareSolverr."""
        failure = None
        try:
            r = self._build_session().get(pdf_url, timeout=30)
            if r.status_code == 200 and is_valid_pdf(r.content):
                return DownloadResult(success=True, content=r.content, source=self.name, url=pdf_url)
        except PROVIDER_REQUEST_ERRORS as e:
            # The direct attempt is one of two routes; the solver may still work.
            failure = f"direct {type(e).__name__}: {e}"
            logger.debug("Direct PDF download failed for %s: %s", pdf_url, failure)

        try:
            r = flaresolverr_get(pdf_url, timeout=30)
            if r.status_code == 200 and is_valid_pdf(r.content):
                return DownloadResult(success=True, content=r.content, source=self.name, url=pdf_url)
        except PROVIDER_REQUEST_ERRORS as e:
            failure = f"solver {type(e).__name__}: {e}"
            logger.debug("FlareSolverr PDF download failed for %s: %s", pdf_url, failure)

        detail = f": {failure}" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"PDF download failed for {pdf_url}{detail}")
