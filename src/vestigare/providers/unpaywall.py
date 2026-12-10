from datetime import UTC, datetime
import logging
import re
from urllib.parse import urlsplit

from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.providers.html import find_pdf_meta_url


logger = logging.getLogger(__name__)


def _repository_host(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (
            parts.scheme == "https" and parts.port in (None, 443)
            and parts.username is None and parts.password is None and host
            and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host)
            and not host.endswith((".local", ".internal", ".localhost"))
            and not any(char.isspace() or ord(char) < 32 for char in url)
            and "\\" not in url
        ):
            return host
    except ValueError:
        return None
    return None


def _repository_pdf(landing_url: str, doi: str) -> tuple[str, bytes] | None:
    """Accept a PDF explicitly advertised by the same HTTPS repository, not arbitrary links."""
    host = _repository_host(landing_url)
    if not host:
        return None
    # An explicit no-op auth handler prevents Requests from consulting netrc.
    options = {
        "max_retries": 0, "allow_redirects": False, "verify": True,
        "auth": lambda request: request,
    }
    page = http_get_with_retry(landing_url, timeout=15, **options)
    if page.status_code != 200:
        return None
    if is_valid_pdf(page.content):
        return landing_url, page.content
    if "html" not in page.headers.get("Content-Type", "").lower():
        return None

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(page.content, "html.parser")
    citation_dois = soup.select('meta[name="citation_doi"][content]')
    if any(normalize_doi(str(tag["content"])).casefold() != doi for tag in citation_dois):
        return None
    pdf_url = find_pdf_meta_url(soup, landing_url)
    if pdf_url == landing_url or _repository_host(pdf_url) != host:
        return None
    response = http_get_with_retry(pdf_url, timeout=30, **options)
    if response.status_code == 200 and is_valid_pdf(response.content):
        return pdf_url, response.content
    return None


class UnpaywallSource(BaseSource):
    """Fetch direct OA PDFs, then try PDF metadata on repository landing pages."""
    name = "unpaywall"
    priority = 5
    _VERSION_RANK = {"publishedVersion": 3, "acceptedVersion": 2, "submittedVersion": 1}
    _MAX_REPOSITORY_PAGES = 3

    def __init__(self, email: str = None):
        self.email = email

    def _candidates(self, data: dict, *, repository_pages: bool = False) -> list:
        """Rank reported copies by version, favoring publisher and best-location ties."""
        locations = [data.get("best_oa_location")] + list(data.get("oa_locations") or [])
        seen = set()
        ranked = []
        for order, location in enumerate(locations):
            if not isinstance(location, dict):
                continue
            if repository_pages:
                if location.get("host_type") != "repository":
                    continue
                url = location.get("url_for_landing_page")
            else:
                url = location.get("url_for_pdf")
                landing = location.get("url_for_landing_page")
                if not url and isinstance(landing, str) and ".pdf" in landing.lower():
                    url = landing
            if not isinstance(url, str) or not url or url in seen:
                continue
            seen.add(url)
            rank = (
                self._VERSION_RANK.get(location.get("version"), 0),
                1 if location.get("host_type") == "publisher" else 0,
                1 if location.get("is_best") else 0,
                -order,
            )
            ranked.append((rank, url, location))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [(url, location) for _, url, location in ranked]

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        if not self.email:
            return DownloadResult(
                success=False, source=self.name,
                error="Unpaywall requires a contact email; set email in config or pass --email",
            )
        url = f"https://api.unpaywall.org/v2/{doi}?email={self.email}"
        try:
            resp = http_get_with_retry(url, timeout=15)
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"Unpaywall HTTP {resp.status_code}")

            data = resp.json()
            candidates = self._candidates(data)
            canonical_doi = normalize_doi(doi).casefold()
            reported_doi = data.get("doi")
            # A missing or mismatched DOI must not turn HTML navigation into a fuzzy match.
            repository_pages = (
                self._candidates(data, repository_pages=True)[:self._MAX_REPOSITORY_PAGES]
                if DOI_PATTERN.fullmatch(canonical_doi) and isinstance(reported_doi, str)
                and normalize_doi(reported_doi).casefold() == canonical_doi else []
            )
            for access, locations in (("direct_pdf", candidates), ("repository_landing_page", repository_pages)):
                for link, location in locations:
                    try:
                        if access == "repository_landing_page":
                            found = _repository_pdf(link, canonical_doi)
                            if found is None:
                                continue
                            pdf_url, content = found
                        else:
                            response = http_get_with_retry(link, timeout=30, allow_redirects=True)
                            if response.status_code != 200 or not is_valid_pdf(response.content):
                                continue
                            pdf_url, content = link, response.content
                    except (OSError, ValueError, ImportError) as exc:
                        logger.debug("Unpaywall %s attempt failed (%s)", access, type(exc).__name__)
                        continue
                    logger.info("Unpaywall: downloaded valid PDF via %s", access)
                    return DownloadResult(
                        success=True, content=content, source=self.name, url=pdf_url,
                        metadata={
                            "doi": doi, "title": data.get("title", ""),
                            "oa_status": data.get("oa_status"),
                            "oa_version": location.get("version"),
                            "oa_host_type": location.get("host_type"),
                            "oa_license": location.get("license"),
                            "oa_landing_page": location.get("url_for_landing_page"),
                            "oa_location_access": access,
                            "retrieved_utc": datetime.now(UTC).isoformat(),
                        },
                    )
            if not (candidates or repository_pages):
                return DownloadResult(success=False, source=self.name, error="No open access PDF link")
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the Unpaywall lookup and payload parsing are guarded; a
            # transport failure must not read as "No open access PDF link".
            return DownloadResult(
                success=False, source=self.name,
                error=f"Unpaywall resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="Unpaywall resolution failed")
