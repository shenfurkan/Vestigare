import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class HalSource(BaseSource):
    """HAL Open Science National Repository Source."""
    name = "hal"
    priority = 42

    def __init__(self, proxy: str = None):
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://api.archives-ouvertes.fr/search/?q=doiId_s:\"{doi}\"&fl=fileMain_s,title_s&wt=json"
        try:
            resp = http_get_with_retry(url, timeout=15, proxy=self.proxy)
            if resp.status_code == 200:
                docs = resp.json().get("response", {}).get("docs", [])
                for doc in docs:
                    pdf_url = doc.get("fileMain_s")
                    if pdf_url:
                        pdf_resp = http_get_with_retry(pdf_url, timeout=30, proxy=self.proxy, allow_redirects=True)
                        if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                            logger.info("HAL: downloaded valid PDF from %s", pdf_url)
                            return DownloadResult(success=True, content=pdf_resp.content, source=self.name, url=pdf_url, metadata={"doi": doi})
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the HAL search and PDF request are guarded; the reason is
            # recorded so a transport failure cannot read as "not in HAL".
            return DownloadResult(
                success=False, source=self.name,
                error=f"HAL resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="HAL resolution failed")
