import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class ZenodoSource(BaseSource):
    """Zenodo CERN Open Data Source."""
    name = "zenodo"
    priority = 45

    def __init__(self, proxy: str = None):
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://zenodo.org/api/records?q=doi:\"{doi}\""
        try:
            resp = http_get_with_retry(url, timeout=15, proxy=self.proxy)
            if resp.status_code == 200:
                hits = resp.json().get("hits", {}).get("hits", [])
                for hit in hits:
                    for fitem in hit.get("files", []):
                        # Only PDF files: a record can also carry large datasets.
                        if not str(fitem.get("key", "")).lower().endswith(".pdf"):
                            continue
                        pdf_url = fitem.get("links", {}).get("self") or fitem.get("links", {}).get("download")
                        target_url = pdf_url or f"https://zenodo.org/records/{hit.get('id')}/files/{fitem.get('key')}"
                        pdf_resp = http_get_with_retry(target_url, timeout=30, proxy=self.proxy, allow_redirects=True)
                        if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                            logger.info("Zenodo: downloaded valid PDF from %s", target_url)
                            return DownloadResult(success=True, content=pdf_resp.content, source=self.name, url=target_url, metadata={"doi": doi})
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the Zenodo search and file request are guarded; the reason is
            # recorded so a transport failure cannot read as "not on Zenodo".
            return DownloadResult(
                success=False, source=self.name,
                error=f"Zenodo resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="Zenodo resolution failed")
