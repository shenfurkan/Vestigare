import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class OpenAIRESource(BaseSource):
    """OpenAIRE Graph research products; extracts direct PDF URLs."""
    name = "openaire"
    priority = 7
    _PDF_HINTS = (".pdf", "/download", "/bitstream", "/article-pdf")

    def __init__(self, proxy: str = None):
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        try:
            resp = http_get_with_retry(
                "https://api.openaire.eu/graph/v1/researchProducts",
                params={"pid": doi, "pageSize": 1},
                timeout=20,
                proxy=self.proxy,
            )
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"OpenAIRE HTTP {resp.status_code}")
            results = (resp.json() or {}).get("results") or []
            if not results or not isinstance(results[0], dict):
                return DownloadResult(success=False, source=self.name, error="OpenAIRE record not found")
            product = results[0]
            access = product.get("bestAccessRight")
            oa_status = access.get("label") if isinstance(access, dict) else access

            candidates = []
            seen = set()
            for instance in product.get("instances") or []:
                if not isinstance(instance, dict):
                    continue
                for url in instance.get("urls") or []:
                    if not isinstance(url, str) or url in seen:
                        continue
                    seen.add(url)
                    if any(hint in url.lower() for hint in self._PDF_HINTS):
                        candidates.append((url, instance))
            failure = None
            for pdf_url, instance in candidates:
                try:
                    pdf_resp = http_get_with_retry(
                        pdf_url, timeout=30, proxy=self.proxy, allow_redirects=True
                    )
                except PROVIDER_REQUEST_ERRORS as exc:
                    # One linked PDF failing must not discard the other instances;
                    # the last reason is reported when none yields a PDF.
                    failure = f"{type(exc).__name__}: {exc}"
                    logger.debug("OpenAIRE PDF attempt failed for %s: %s", pdf_url, failure)
                    continue
                if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                    logger.info("OpenAIRE: downloaded valid PDF from %s", pdf_url)
                    return DownloadResult(
                        success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                        metadata={
                            "doi": doi, "title": product.get("mainTitle", ""),
                            "oa_status": oa_status, "oa_license": instance.get("license"),
                        },
                    )
            if not candidates:
                return DownloadResult(success=False, source=self.name, error="OpenAIRE has no direct PDF URL")
            detail = f": {failure}" if failure else ""
            return DownloadResult(
                success=False, source=self.name,
                error=f"OpenAIRE PDF links failed{detail}",
            )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the OpenAIRE lookup and payload parsing are guarded.
            return DownloadResult(
                success=False, source=self.name,
                error=f"OpenAIRE resolution failed: {type(exc).__name__}: {exc}",
            )
