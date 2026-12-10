import logging
import urllib.parse
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get, flaresolverr_get
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.headers import get_default_headers
from vestigare.providers.html import find_any_pdf_url

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

logger = logging.getLogger(__name__)


def _is_cloudflare_challenge(response) -> bool:
    """Detect Cloudflare/DDoS-Guard challenge pages."""
    if response.status_code != 200:
        return False
    ct = response.headers.get("content-type", "").lower()
    if "text/html" not in ct:
        return False
    body = response.text.lower()
    indicators = [
        "checking your browser",
        "please wait",
        "ddos-guard",
        "cloudflare",
        "ray id",
        "challenge-platform",
        "__cf_chl_",
        "cf-mitigated",
        "attention required",
        "enable javascript",
    ]
    return any(ind in body for ind in indicators)


class PublisherScraperSource(BaseSource):
    name = "publisher_meta_scraper"
    priority = 4

    META_PDF_NAMES = [
        "citation_pdf_url",
        "eprints.document_url",
        "bepress_citation_pdf_url",
        "wkhealth_pdf_url",
    ]

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        if BeautifulSoup is None:
            return DownloadResult(
                success=False,
                source=self.name,
                error="beautifulsoup4 not installed"
            )

        doi_landing_url = f"https://doi.org/{doi}"
        headers = get_default_headers()

        try:
            r = http_get(doi_landing_url, headers=headers, timeout=25, allow_redirects=True)
            if _is_cloudflare_challenge(r):
                logger.info("Cloudflare challenge detected, retrying via FlareSolverr")
                r = flaresolverr_get(doi_landing_url, headers=headers, timeout=30)
            if r.status_code != 200:
                return DownloadResult(
                    success=False,
                    source=self.name,
                    error=f"Landing page HTTP {r.status_code}"
                )

            # If DOI redirect directly returned a PDF
            if is_valid_pdf(r.content):
                return DownloadResult(
                    success=True,
                    content=r.content,
                    source=self.name,
                    metadata={"doi": doi},
                    url=r.url,
                )

            # Parse landing page HTML for meta tags and anchor links using _html helper
            pdf_urls = []
            candidate = find_any_pdf_url(r.text, r.url)
            if candidate:
                pdf_urls.append(candidate)

            soup = BeautifulSoup(r.content, "html.parser")
            for meta_name in self.META_PDF_NAMES:
                for tag in soup.find_all("meta", attrs={"name": meta_name}):
                    content_val = tag.get("content")
                    if content_val:
                        pdf_urls.append(urllib.parse.urljoin(r.url, content_val))

            for a_tag in soup.find_all("a", href=True):
                href = a_tag["href"]
                if ".pdf" in href.lower() or "/pdf/" in href.lower() or "download=true" in href.lower():
                    pdf_urls.append(urllib.parse.urljoin(r.url, href))

            if not pdf_urls:
                return DownloadResult(
                    success=False,
                    source=self.name,
                    error="No meta citation_pdf_url or direct PDF links on landing page"
                )

            # Deduplicate URLs maintaining order
            unique_urls = list(dict.fromkeys(pdf_urls))

            failure = None
            for pdf_url in unique_urls[:5]:
                try:
                    pdf_resp = http_get(pdf_url, headers=headers, timeout=35, allow_redirects=True)
                    if _is_cloudflare_challenge(pdf_resp):
                        logger.info("Cloudflare challenge on PDF link, retrying via FlareSolverr")
                        pdf_resp = flaresolverr_get(pdf_url, headers=headers, timeout=40)
                    if is_valid_pdf(pdf_resp.content):
                        return DownloadResult(
                            success=True,
                            content=pdf_resp.content,
                            source=self.name,
                            metadata={"doi": doi},
                            url=pdf_url,
                        )
                except PROVIDER_REQUEST_ERRORS as exc:
                    # One candidate link failing must not discard the others; the
                    # last reason is reported when none yields a PDF.
                    failure = f"{type(exc).__name__}: {exc}"
                    logger.debug("Publisher scraper failed link %s: %s", pdf_url, failure)

            detail = f": {failure}" if failure else ""
            return DownloadResult(
                success=False,
                source=self.name,
                error=f"Candidate PDF links on publisher page failed validation or paywalled{detail}"
            )

        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the DOI landing-page request and its HTML parsing are guarded.
            return DownloadResult(
                success=False, source=self.name,
                error=f"Publisher scraper failed: {type(exc).__name__}: {exc}",
            )
