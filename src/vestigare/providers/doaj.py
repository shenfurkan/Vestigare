import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class DOAJSource(BaseSource):
    """Directory of Open Access Journals Source."""
    name = "doaj"
    priority = 40

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://doaj.org/api/v2/search/articles/doi:\"{doi}\""
        try:
            resp = http_get_with_retry(url, timeout=15)
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"DOAJ HTTP {resp.status_code}")

            results = resp.json().get("results", [])
            if not results:
                return DownloadResult(success=False, source=self.name, error="Not found in DOAJ")

            bib = results[0].get("bibjson", {})
            for link in bib.get("link", []):
                pdf_url = link.get("url")
                if pdf_url and (link.get("type") == "fulltext" or ".pdf" in pdf_url.lower()):
                    pdf_resp = http_get_with_retry(pdf_url, timeout=30, allow_redirects=True)
                    if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                        logger.info("DOAJ: downloaded valid PDF from %s", pdf_url)
                        return DownloadResult(
                            success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                            metadata={"doi": doi, "title": bib.get("title", "")}
                        )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the DOAJ search and PDF request are guarded; the reason is
            # recorded so a transport failure cannot read as "not in DOAJ".
            return DownloadResult(
                success=False, source=self.name,
                error=f"DOAJ resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="DOAJ resolution failed")
