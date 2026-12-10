import logging
from typing import Optional
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.identifiers.doi import normalize_doi

logger = logging.getLogger(__name__)


def fetch_bibtex(doi: str, timeout: int = 15) -> Optional[str]:
    """Fetch BibTeX citation for a given DOI via DOI content negotiation."""
    clean_doi = normalize_doi(doi)
    if not clean_doi:
        return None

    # Method 1: DOI Content Negotiation (doi.org)
    url = f"https://doi.org/{clean_doi}"
    headers = {"Accept": "application/x-bibtex; charset=utf-8"}
    try:
        r = http_get_with_retry(url, headers=headers, timeout=timeout, allow_redirects=True)
        if r.status_code == 200 and r.text.strip().startswith("@"):
            return r.text.strip()
    except PROVIDER_REQUEST_ERRORS as e:
        # The Crossref Transform fallback below may still serve the BibTeX.
        logger.debug("DOI content negotiation for BibTeX failed (%s): %s", clean_doi, e)

    # Method 2: Crossref Transform API fallback
    cf_url = f"https://api.crossref.org/works/{clean_doi}/transform/application/x-bibtex"
    try:
        r = http_get_with_retry(cf_url, timeout=timeout)
        if r.status_code == 200 and r.text.strip().startswith("@"):
            return r.text.strip()
    except PROVIDER_REQUEST_ERRORS as e:
        # Both providers failed; the caller reports that no .bib was written.
        logger.warning("BibTeX lookup failed for %s: %s: %s", clean_doi, type(e).__name__, e)

    return None


def fetch_ris(doi: str, timeout: int = 15) -> Optional[str]:
    """Fetch RIS citation for a given DOI via DOI content negotiation."""
    clean_doi = normalize_doi(doi)
    if not clean_doi:
        return None

    url = f"https://doi.org/{clean_doi}"
    headers = {"Accept": "application/x-research-info-systems; charset=utf-8"}
    try:
        r = http_get_with_retry(url, headers=headers, timeout=timeout, allow_redirects=True)
        if r.status_code == 200 and "TY  -" in r.text:
            return r.text.strip()
    except PROVIDER_REQUEST_ERRORS as e:
        # No fallback exists; the caller reports that no .ris was written.
        logger.warning("RIS lookup failed for %s: %s: %s", clean_doi, type(e).__name__, e)

    return None
