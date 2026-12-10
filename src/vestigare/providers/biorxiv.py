import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.identifiers.doi import normalize_doi
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class BiorxivSource(BaseSource):
    """bioRxiv & medRxiv Direct PDF Resolver."""
    name = "biorxiv"
    priority = 4

    def try_download(self, target: str, **kwargs) -> DownloadResult:
        doi = normalize_doi(target)
        if not doi:
            return DownloadResult(success=False, source=self.name, error="Invalid DOI")

        if not doi.startswith("10.1101/"):
            return DownloadResult(success=False, source=self.name, error="Not a bioRxiv/medRxiv DOI (must start with 10.1101/)")

        endpoints = [
            f"https://www.biorxiv.org/content/{doi}.full.pdf",
            f"https://www.medrxiv.org/content/{doi}.full.pdf",
            f"https://www.biorxiv.org/content/{doi}v1.full.pdf",
            f"https://www.medrxiv.org/content/{doi}v1.full.pdf",
        ]

        failure = None
        for pdf_url in endpoints:
            try:
                resp = http_get_with_retry(pdf_url, timeout=30, allow_redirects=True)
                if resp.status_code == 200 and is_valid_pdf(resp.content):
                    logger.info("bioRxiv/medRxiv: downloaded valid PDF from %s", pdf_url)
                    return DownloadResult(
                        success=True, content=resp.content, source=self.name, url=pdf_url,
                        metadata={"doi": doi}
                    )
            except PROVIDER_REQUEST_ERRORS as exc:
                # Each mirror is an independent external request; keep trying
                # and report the last transport/parse reason if none succeeds.
                failure = f"{type(exc).__name__}: {exc}"

        detail = f": {failure}" if failure else ""
        return DownloadResult(
            success=False, source=self.name,
            error=f"bioRxiv/medRxiv resolution failed{detail}",
        )
