import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class EuropePMCSource(BaseSource):
    """Europe PMC REST API Source."""
    name = "europe_pmc"
    priority = 35

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:\"{doi}\"&format=json&resultType=core"
        try:
            resp = http_get_with_retry(url, timeout=15)
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"EuropePMC HTTP {resp.status_code}")

            results = resp.json().get("resultList", {}).get("result", [])
            if not results:
                return DownloadResult(success=False, source=self.name, error="Not found in Europe PMC")

            for loc in results[0].get("fullTextUrlList", {}).get("fullTextUrl", []):
                pdf_url = loc.get("url")
                if pdf_url and ("pdf" in pdf_url.lower() or loc.get("documentStyle") == "pdf"):
                    pdf_resp = http_get_with_retry(pdf_url, timeout=30, allow_redirects=True)
                    if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                        logger.info("EuropePMC: downloaded valid PDF from %s", pdf_url)
                        return DownloadResult(
                            success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                            metadata={"doi": doi, "title": results[0].get("title", "")}
                        )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the Europe PMC search and PDF request are guarded; the reason
            # is recorded so a transport failure cannot read as "not found".
            return DownloadResult(
                success=False, source=self.name,
                error=f"EuropePMC resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="EuropePMC resolution failed")
