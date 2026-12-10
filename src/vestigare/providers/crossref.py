import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.providers.headers import get_default_headers


logger = logging.getLogger(__name__)


class CrossrefSource(BaseSource):
    """Crossref Text and Data Mining (TDM) Source."""
    name = "crossref"
    priority = 55

    def __init__(self, email: str = None):
        self.email = email

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://api.crossref.org/works/{doi}"
        headers = get_default_headers()
        params = {"mailto": self.email} if self.email else None
        try:
            resp = http_get_with_retry(url, params=params, headers=headers, timeout=15)
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"Crossref HTTP {resp.status_code}")

            data = resp.json().get("message", {})
            pdf_urls = []
            for link in data.get("link", []):
                if link.get("content-type") == "application/pdf" or ".pdf" in link.get("URL", "").lower():
                    pdf_urls.append(link["URL"])

            failure = None
            for pdf_url in list(dict.fromkeys(pdf_urls)):
                try:
                    pdf_resp = http_get_with_retry(pdf_url, headers=headers, timeout=30, allow_redirects=True)
                    if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                        logger.info("Crossref: downloaded valid PDF from %s", pdf_url)
                        return DownloadResult(
                            success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                            metadata={"doi": doi, "title": "\n".join(data.get("title", []))}
                        )
                except PROVIDER_REQUEST_ERRORS as exc:
                    # One publisher link failing must not discard the others;
                    # the last reason is reported when none yields a PDF.
                    failure = f"{type(exc).__name__}: {exc}"

            detail = f": {failure}" if failure else ""
            return DownloadResult(
                success=False, source=self.name,
                error=f"Crossref TDM resolution failed{detail}",
            )

        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the Crossref metadata request and its payload parsing are guarded.
            return DownloadResult(
                success=False, source=self.name,
                error=f"Crossref TDM resolution failed: {type(exc).__name__}: {exc}",
            )
