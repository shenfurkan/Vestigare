import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class FatcatSource(BaseSource):
    """Internet Archive Fatcat Bibliographic Source."""
    name = "fatcat"
    priority = 32

    def __init__(self, proxy: str = None):
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://api.fatcat.wiki/v0/release/lookup?doi={doi}"
        failure = None
        try:
            resp = http_get_with_retry(url, timeout=15, proxy=self.proxy)
            if resp.status_code == 200:
                data = resp.json()
                for fitem in data.get("files", []):
                    for uitem in fitem.get("urls", []):
                        raw_url = uitem.get("url", "")
                        if "archive.org" in raw_url or raw_url.endswith(".pdf"):
                            try:
                                pdf_resp = http_get_with_retry(raw_url, timeout=30, proxy=self.proxy, allow_redirects=True)
                                if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                                    logger.info("Fatcat: downloaded valid PDF from %s", raw_url)
                                    return DownloadResult(
                                        success=True, content=pdf_resp.content, source=self.name, url=raw_url,
                                        metadata={"doi": doi, "title": data.get("title", "")}
                                    )
                            except PROVIDER_REQUEST_ERRORS as exc:
                                # One archive.org link failing must not discard
                                # the remaining files; try them, then report.
                                failure = f"{type(exc).__name__}: {exc}"
                                logger.debug(
                                    "Fatcat PDF attempt failed for %s: %s",
                                    raw_url,
                                    failure,
                                )
            detail = f": {failure}" if failure else ""
            return DownloadResult(
                success=False, source=self.name,
                error=f"Fatcat record has no downloadable PDF{detail}",
            )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the Fatcat lookup and record parsing are guarded.
            return DownloadResult(
                success=False, source=self.name,
                error=f"Fatcat resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="Fatcat resolution failed")
