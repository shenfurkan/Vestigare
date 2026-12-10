import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.providers.credentials import get_core_api_key

logger = logging.getLogger(__name__)


class CoreSource(BaseSource):
    """CORE v3 work search; requires a free ``CORE_API_KEY``."""
    name = "core"
    priority = 52

    def __init__(self, proxy: str = None, api_key: str = None):
        self.proxy = proxy
        self.api_key = api_key

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        api_key = self.api_key or get_core_api_key()
        if not api_key:
            return DownloadResult(
                success=False, source=self.name,
                error="CORE requires CORE_API_KEY; register at https://core.ac.uk/services/api",
            )
        try:
            resp = http_get_with_retry(
                "https://api.core.ac.uk/v3/search/works",
                params={"q": f'doi:"{doi}"', "limit": 1},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=15,
                proxy=self.proxy,
            )
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"CORE HTTP {resp.status_code}")
            results = (resp.json() or {}).get("results") or []
            if not results or not isinstance(results[0], dict):
                return DownloadResult(success=False, source=self.name, error="CORE record not found")
            work = results[0]
            download_url = work.get("downloadUrl")
            if not download_url:
                source_url = work.get("sourceUrl")
                if isinstance(source_url, str) and (source_url.lower().endswith(".pdf") or "/download" in source_url):
                    download_url = source_url
            if not download_url:
                return DownloadResult(success=False, source=self.name, error="CORE record has no download URL")

            pdf_resp = http_get_with_retry(download_url, timeout=30, proxy=self.proxy, allow_redirects=True)
            if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                logger.info("CORE: downloaded valid PDF from %s", download_url)
                return DownloadResult(
                    success=True, content=pdf_resp.content, source=self.name, url=download_url,
                    metadata={"doi": doi, "title": work.get("title", ""), "year": work.get("yearPublished")},
                )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the CORE lookup/download boundary is guarded; the reason is
            # recorded so a network failure cannot read as "record not found".
            return DownloadResult(
                success=False, source=self.name,
                error=f"CORE resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="CORE resolution failed")
