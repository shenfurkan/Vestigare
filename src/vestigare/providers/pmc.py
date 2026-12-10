import logging
from typing import Optional
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class PmcS3Source(BaseSource):
    """PubMed Central AWS S3 Open Data Direct Resolver."""
    name = "pmc_s3"
    priority = 16

    def __init__(self, proxy: str = None):
        self.proxy = proxy

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        try:
            pmcid = self._doi_to_pmcid(doi)
        except PROVIDER_REQUEST_ERRORS as exc:
            # The ID conversion is a provider request; its failure must not be
            # reported as the negative answer "No PMCID found".
            return DownloadResult(
                success=False, source=self.name,
                error=f"PMC ID conversion failed: {type(exc).__name__}: {exc}",
            )
        if not pmcid:
            return DownloadResult(success=False, source=self.name, error="No PMCID found for DOI")

        failure = None
        pmcid_upper = pmcid.upper()
        s3_urls = [
            f"https://pmc-oa-opendata.s3.amazonaws.com/{pmcid_upper}.1/{pmcid_upper}.1.pdf",
            f"https://pmc-oa-opendata.s3.amazonaws.com/{pmcid_upper}/{pmcid_upper}.pdf",
            f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid_upper}/pdf/",
        ]
        for s3_url in s3_urls:
            try:
                resp = http_get_with_retry(s3_url, timeout=20, proxy=self.proxy, allow_redirects=True)
                if resp.status_code == 200 and is_valid_pdf(resp.content):
                    logger.info("PMC S3: downloaded valid PDF from %s", s3_url)
                    return DownloadResult(
                        success=True, content=resp.content, source=self.name, url=s3_url,
                        metadata={"doi": doi, "pmcid": pmcid_upper}
                    )
            except PROVIDER_REQUEST_ERRORS as exc:
                # One mirror failing must not discard the others; the last reason
                # is reported when no URL yields a PDF.
                failure = f"{type(exc).__name__}: {exc}"
                logger.debug("PMC S3 error for %s: %s", s3_url, failure)

        detail = f": {failure}" if failure else ""
        return DownloadResult(
            success=False, source=self.name,
            error=f"No PDF on PMC AWS S3{detail}",
        )

    def _doi_to_pmcid(self, doi: str) -> Optional[str]:
        url = f"https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/?ids={doi}&format=json"
        resp = http_get_with_retry(url, timeout=10, proxy=self.proxy)
        if resp.status_code == 200:
            recs = resp.json().get("records", [])
            if recs and recs[0].get("pmcid"):
                return recs[0]["pmcid"]
        return None
