import logging
import urllib.parse
from bs4 import BeautifulSoup

from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get, get_default_headers
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.documents.pdf import is_valid_pdf

logger = logging.getLogger(__name__)

DEFAULT_ANNA_MIRROR = "annas-archive.gl"
ANNA_MIRRORS = [
    "annas-archive.gl",
    "annas-archive.pk",
    "annas-archive.gd",
    "annas-archive.li",
    "annas-archive.se",
]


class AnnasArchiveSource(BaseSource):
    name = "annas_archive"
    priority = 101

    def __init__(self, annas_url: str = None, annas_key: str = None,
                 proxy: str = None):
        self.annas_url = annas_url or DEFAULT_ANNA_MIRROR
        self.annas_key = annas_key
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        title = kwargs.get("title")
        failure = None
        for mirror in self._get_mirrors():
            try:
                result = self._try_mirror(doi, mirror, title=title)
                if result.success:
                    return result
                logger.debug("Anna's Archive attempt with %s failed: %s",
                             mirror, result.error)
            except (RuntimeError, *PROVIDER_REQUEST_ERRORS) as e:
                # One mirror failing must not abort the remaining mirrors; the
                # last transport/parse reason is reported at the end.
                failure = f"{type(e).__name__}: {e}"
                logger.debug("Anna's Archive error with %s: %s", mirror, failure)

        detail = f": {failure}" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"Not found on Anna's Archive{detail}")

    def _get_mirrors(self):
        mirrors = []
        if self.annas_url and self.annas_url not in ANNA_MIRRORS:
            mirrors.append(self.annas_url)
        mirrors.extend(ANNA_MIRRORS)
        seen = set()
        result = []
        for m in mirrors:
            if m not in seen:
                seen.add(m)
                result.append(m)
        return result

    def _try_mirror(self, doi: str, mirror: str, title: str = None) -> DownloadResult:
        base = self._normalize_mirror(mirror)

        md5_hash = self._doi_to_md5(doi, base, title=title)
        if not md5_hash:
            return DownloadResult(success=False, source=self.name,
                                  error=f"DOI not indexed on {mirror}")

        direct_url = f"https://{base}/md5/{md5_hash}"
        logger.info("Found on Anna's Archive! Direct URL: %s", direct_url)

        if self.annas_key:
            result = self._fast_download(md5_hash, base)
            if result.success:
                return result

        result = self._scidb_download(doi, base)
        if result.success:
            return result

        result = self._slow_download_with_playwright(doi, md5_hash, base)
        if result.success:
            return result

        return DownloadResult(
            success=False, source=self.name,
            error=f"Found on Anna's Archive! Open in browser to download: {direct_url}"
        )

    def _doi_to_md5(self, doi: str, base: str, title: str = None) -> str:
        if BeautifulSoup is None:
            return None
        search_queries = [doi]
        if title:
            search_queries.append(title)

        failure = None
        for query in search_queries:
            try:
                search_url = f"https://{base}/search?q={urllib.parse.quote(query)}"
                r = http_get(search_url, headers=get_default_headers(),
                             timeout=8, allow_redirects=True)

                if r.status_code != 200:
                    continue

                soup = BeautifulSoup(r.text, "html.parser")
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if "/md5/" in href:
                        parts = href.split("/md5/")[-1].split("?")[0].split("/")
                        if parts and parts[0]:
                            return parts[0]
            except PROVIDER_REQUEST_ERRORS as e:
                # Try the title query after a failed DOI query, but keep the
                # reason so the mirror loop can report a lookup failure rather
                # than the negative answer "DOI not indexed".
                failure = f"{type(e).__name__}: {e}"
                logger.debug("Anna's Archive lookup failed for query %s: %s", query, failure)

        if failure:
            raise RuntimeError(f"Anna's Archive search failed ({failure})")
        return None

    def _fast_download(self, md5_hash: str, base: str) -> DownloadResult:
        failure = None
        try:
            url = f"https://{base}/dyn/api/fast_download.json"
            params = {"md5": md5_hash, "key": self.annas_key}
            r = http_get(url, params=params, headers=get_default_headers(),
                             timeout=8)

            data = r.json()
            if data.get("error"):
                return DownloadResult(success=False, source=self.name,
                                      error=data["error"])

            download_url = data.get("download_url")
            if not download_url:
                return DownloadResult(success=False, source=self.name,
                                      error="No download URL in API response")

            pdf_r = http_get(download_url, headers=get_default_headers(),
                                 timeout=60, allow_redirects=True)
            if pdf_r.status_code == 200 and is_valid_pdf(pdf_r.content):
                return DownloadResult(
                    success=True, content=pdf_r.content,
                    source=self.name, url=download_url
                )

        except PROVIDER_REQUEST_ERRORS as e:
            # The request carries the account key in its query string; record
            # only the failure type, never the URL or its parameters.
            failure = type(e).__name__
            logger.debug("Anna's Archive fast download failed: %s", failure)

        detail = f" ({failure})" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"Fast download failed{detail}")

    def _scidb_download(self, doi: str, base: str) -> DownloadResult:
        if BeautifulSoup is None:
            return DownloadResult(success=False, source=self.name,
                                  error="beautifulsoup4 not installed")
        failure = None
        try:
            url = f"https://{base}/scidb/{doi}"
            r = http_get(url, headers=get_default_headers(),
                             timeout=8, allow_redirects=False)

            if r.status_code in (301, 302, 303, 307, 308):
                redirect_url = r.headers.get("Location")
                if redirect_url:
                    pdf_r = http_get(redirect_url, headers=get_default_headers(),
                                         timeout=20, allow_redirects=True)
                    if pdf_r.status_code == 200 and is_valid_pdf(pdf_r.content):
                        return DownloadResult(
                            success=True, content=pdf_r.content,
                            source=self.name, url=redirect_url
                        )

            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                download_link = soup.select_one('a[href$=".pdf"]')
                if download_link:
                    pdf_url = download_link["href"]
                    if not pdf_url.startswith("http"):
                        pdf_url = f"https://{base}{pdf_url}"
                    pdf_r = http_get(pdf_url, headers=get_default_headers(),
                                         timeout=20)
                    if pdf_r.status_code == 200 and is_valid_pdf(pdf_r.content):
                        return DownloadResult(
                            success=True, content=pdf_r.content,
                            source=self.name, url=pdf_url
                        )

        except PROVIDER_REQUEST_ERRORS as e:
            # Only the SciDB page and PDF requests are guarded; keep the reason.
            failure = f"{type(e).__name__}: {e}"
            logger.debug("Anna's Archive SciDB download failed: %s", failure)

        detail = f": {failure}" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"SciDB download failed{detail}")

    def _slow_download_with_playwright(self, doi: str, md5_hash: str, base: str) -> DownloadResult:
        try:
            from vestigare.providers.browser import _new_context, browser_session
        except ImportError:
            return DownloadResult(success=False, source=self.name,
                                  error="Playwright not installed")

        failure = None
        try:
            slow_urls = [
                f"https://{base}/slow_download/{md5_hash}/0/0",
                f"https://{base}/slow_download/{md5_hash}/0/1",
                f"https://{base}/md5/{md5_hash}",
            ]

            with browser_session(proxy=self.proxy) as browser:
                context = _new_context(browser)
                page = context.new_page()

                for target_url in slow_urls:
                    page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(3000)

                    # Handle Turnstile checkbox if visible inside iframe
                    try:
                        for frame in page.frames:
                            if "challenges.cloudflare.com" in frame.url or "turnstile" in frame.url:
                                checkbox = frame.query_selector('input[type="checkbox"], .cb-i')
                                if checkbox:
                                    checkbox.click()
                                    page.wait_for_timeout(3000)
                    except Exception as turnstile_err:  # noqa: BLE001 - optional browser driver error types; the next selector still gets its chance
                        logger.debug("Turnstile handling attempt: %s", turnstile_err)

                    selectors = [
                        'a:has-text("Download")',
                        'a:has-text("slow download")',
                        'a:has-text("Slow Download")',
                        'a[href*="download"]',
                        'a[href$=".pdf"]',
                    ]

                    for sel in selectors:
                        elems = page.query_selector_all(sel)
                        for el in elems:
                            href = el.get_attribute("href") or ""
                            if "download" in href.lower() or href.endswith(".pdf"):
                                try:
                                    with page.expect_download(timeout=20000) as dl_info:
                                        el.click()
                                    dl = dl_info.value
                                    pdf_path = dl.path()
                                    if pdf_path:
                                        with open(pdf_path, "rb") as f:
                                            content = f.read()
                                        if is_valid_pdf(content):
                                            return DownloadResult(
                                                success=True, content=content,
                                                source=self.name, url=target_url
                                            )
                                except Exception as e:  # noqa: BLE001 - optional browser driver error types; the remaining links still get their chance
                                    logger.debug("Playwright download click failed: %s", e)
        except Exception as e:  # noqa: BLE001 - optional browser driver error types; the failure is recorded with its message
            failure = f"{type(e).__name__}: {e}"
            logger.debug("Anna's Archive Playwright download failed: %s", failure)

        detail = f": {failure}" if failure else ""
        return DownloadResult(success=False, source=self.name,
                              error=f"Playwright/browser download failed{detail}")

    def _normalize_mirror(self, mirror: str) -> str:
        return mirror.strip().rstrip("/").replace("https://", "").replace("http://", "")
