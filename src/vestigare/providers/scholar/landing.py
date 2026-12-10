import logging
import os
import random
import tempfile
from vestigare.providers.browser import _new_context
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get
from vestigare.providers.headers import get_default_headers
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import DownloadResult

from vestigare.providers.scholar.contracts import _LANDING_PAGE_RULES, _detect_landing_kind

logger = logging.getLogger(__name__)

class ScholarLanding:
    def _find_all_versions_link(self, page, result) -> str:
        block = result.get("element")
        if not block:
            return ""
        try:
            bottom = block.query_selector("a:has-text('version'), a:has-text('Version')")
        except Exception:  # noqa: BLE001 - the optional browser driver raises its own error types; the page-wide link scan below still runs
            bottom = None
        if bottom:
            href = bottom.get_attribute("href") or ""
            if "cluster=" in href:
                return self._absolutize(href)
        # A page-wide cluster link may belong to another result and would download a
        # different paper under this one's identity, so only this block's link counts.
        return ""


    def _direct_pdf_from_result(self, result) -> str:
        href = result.get("pdf_href") or result.get("href") or ""
        if href.lower().endswith(".pdf"):
            return self._absolutize(href)
        return ""


    def _link_priority(self, url: str) -> int:
        lower = url.lower()
        if lower.endswith(".pdf"):
            return 3
        if any(p in lower for p, _ in _LANDING_PAGE_RULES):
            return 2
        return 1


    def _resolve_landing_page(self, url: str) -> str:
        kind = _detect_landing_kind(url)
        if not kind:
            return url if url.lower().endswith(".pdf") else ""

        try:
            r = http_get(url, headers=get_default_headers(),
                         timeout=30, allow_redirects=True)
            if r.status_code != 200:
                return ""

            from vestigare.providers.html import find_any_pdf_url
            candidate = find_any_pdf_url(r.text, url)
            if candidate:
                return candidate

            if kind == "arxiv":
                return url.replace("/abs/", "/pdf/")
            if kind == "osf":
                return url.rstrip("/") + "/download"
            if kind == "biorxiv":
                clean_url = url.split("?")[0].split("#")[0].rstrip("/")
                if not clean_url.endswith(".pdf"):
                    return clean_url + ".full.pdf"
                return clean_url
            if kind == "pmc":
                clean_url = url.split("?")[0].split("#")[0].rstrip("/")
                if not clean_url.endswith("/pdf") and not clean_url.endswith("/pdf/"):
                    return clean_url + "/pdf/"
                return clean_url
            if kind == "hal":
                clean_url = url.split("?")[0].split("#")[0].rstrip("/")
                if not clean_url.endswith("/document"):
                    return clean_url + "/document"
                return clean_url

            return ""
        except PROVIDER_REQUEST_ERRORS as e:
            # This landing page is one candidate in a download chain; the caller
            # records the attempt and can still try the remaining links.
            logger.debug("Landing page resolution failed for %s: %s: %s", url, type(e).__name__, e)
            return ""


    def _try_download_url(self, url: str, browser=None) -> DownloadResult:
        if not url:
            return DownloadResult(success=False, source=self.name,
                                  error="Empty URL")
        logger.debug("Google Scholar: trying %s", url)
        failure = None
        try:
            r = http_get(url, headers=get_default_headers(),
                         timeout=60, allow_redirects=True)
            if r.status_code == 200 and is_valid_pdf(r.content):
                logger.info("Google Scholar: downloaded valid PDF from %s", url)
                return DownloadResult(
                    success=True, content=r.content,
                    source=self.name, url=url,
                    metadata={"doi": ""},
                )
        except PROVIDER_REQUEST_ERRORS as e:
            # The browser route below is a second chance for non-direct links.
            failure = f"{type(e).__name__}: {e}"
            logger.debug("Google Scholar: download failed for %s: %s", url, failure)

        if self._link_priority(url) < 3 and browser:
            return self._try_playwright_download(url, browser)
        detail = f" ({failure})" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"Download failed: {url}{detail}")


    def _try_playwright_download(self, url, browser) -> DownloadResult:
        failure = None
        try:
            context = _new_context(browser)
            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(random.randint(1000, 2500))

                for selector in (
                    'a[href$=".pdf"]',
                    'a:has-text("Download")',
                    'a:has-text("PDF")',
                    'button:has-text("Download")',
                ):
                    btn = page.query_selector(selector)
                    if btn:
                        try:
                            with page.expect_download(timeout=60000) as dl_info:
                                btn.click()
                            download = dl_info.value
                            tmp = tempfile.NamedTemporaryFile(
                                delete=False, suffix=".pdf"
                            )
                            tmp.close()
                            try:
                                download.save_as(tmp.name)
                                with open(tmp.name, "rb") as f:
                                    content = f.read()
                            finally:
                                os.unlink(tmp.name)
                            if is_valid_pdf(content):
                                return DownloadResult(
                                    success=True, content=content,
                                    source=self.name, url=url,
                                )
                        except Exception as exc:  # noqa: BLE001 - the optional browser driver raises its own error types; the remaining selectors still get their chance
                            logger.debug(
                                "Google Scholar: %s download attempt failed for %s: %s",
                                selector,
                                url,
                                type(exc).__name__,
                            )
                            continue
            finally:
                context.close()
        except Exception as e:  # noqa: BLE001 - the optional browser driver raises its own error types; the failure is recorded with its message
            failure = f"{type(e).__name__}: {e}"
            logger.debug("Google Scholar Playwright download failed: %s", failure)
        detail = f": {failure}" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"Playwright download failed: {url}{detail}")
