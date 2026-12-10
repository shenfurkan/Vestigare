import logging
from bs4 import BeautifulSoup
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.identifiers.doi import normalize_doi
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.providers.html import find_pdf_meta_url, find_pdf_anchor


logger = logging.getLogger(__name__)


class OAMgSource(BaseSource):
    """OA.mg Open Access Work Resolver."""
    name = "oamg"
    priority = 22

    def __init__(self, proxy: str = None):
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        doi_clean = normalize_doi(doi)
        if not doi_clean:
            return DownloadResult(success=False, source=self.name, error="Invalid DOI")

        failures = []
        # Try OA.mg public API
        api_url = f"https://api.oa.mg/v1/works?doi={doi_clean}"
        try:
            resp = http_get_with_retry(api_url, timeout=15, proxy=self.proxy)
            if resp.status_code == 200:
                data = resp.json()
                results = data.get("results", []) if isinstance(data, dict) else data
                if results and isinstance(results, list):
                    first = results[0]
                    pdf_url = first.get("pdf_url") or (first.get("best_oa_location") or {}).get("pdf_url")
                    if pdf_url:
                        pdf_resp = http_get_with_retry(pdf_url, timeout=30, proxy=self.proxy, allow_redirects=True)
                        if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                            logger.info("OA.mg: downloaded valid PDF from %s", pdf_url)
                            return DownloadResult(
                                success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                                metadata={"doi": doi_clean, "title": first.get("title", "")}
                            )
        except PROVIDER_REQUEST_ERRORS as exc:
            # The API lookup is one optional fallback; keep the web parser chance
            # but retain this reason if both fail.
            failures.append(f"API {type(exc).__name__}: {exc}")
            logger.debug("OA.mg API lookup error for %s: %s", doi_clean, failures[-1])

        # Fallback to OA.mg web landing page parser
        page_url = f"https://oa.mg/work/{doi_clean}"
        try:
            resp = http_get_with_retry(page_url, timeout=15, proxy=self.proxy)
            if resp.status_code == 200 and ("html" in resp.headers.get("content-type", "").lower() or "DOCTYPE" in resp.text[:200]):
                soup = BeautifulSoup(resp.content, "html.parser")
                pdf_url = find_pdf_meta_url(soup, page_url) or find_pdf_anchor(soup, page_url)
                if pdf_url:
                    pdf_resp = http_get_with_retry(pdf_url, timeout=30, proxy=self.proxy, allow_redirects=True)
                    if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                        logger.info("OA.mg web scraper: downloaded valid PDF from %s", pdf_url)
                        return DownloadResult(
                            success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                            metadata={"doi": doi_clean}
                        )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the landing-page request and HTML parsing are guarded here.
            failures.append(f"web {type(exc).__name__}: {exc}")
            logger.debug("OA.mg web scraper error for %s: %s", doi_clean, failures[-1])

        detail = f": {'; '.join(failures)}" if failures else ""
        return DownloadResult(
            success=False, source=self.name,
            error=f"OA.mg resolution failed{detail}",
        )
