import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get
from vestigare.providers.headers import get_default_headers


logger = logging.getLogger(__name__)


def get_crossref_metadata(doi: str, email: str = None) -> dict:
    url = f"https://api.crossref.org/works/{doi}"
    params = {}
    if email:
        params['mailto'] = email

    try:
        r = http_get(url, params=params, headers=get_default_headers(), timeout=15)
        if r.status_code != 200:
            return {}
        data = r.json().get('message', {})

        authors = []
        for a in data.get('author', []):
            given = a.get('given', '')
            family = a.get('family', '')
            name = f"{given} {family}".strip()
            if name:
                authors.append(name)

        title_list = data.get('title', [])
        title = '\n'.join(title_list) if title_list else None

        journal_list = data.get('container-title', [])
        journal = '\n'.join(journal_list) if journal_list else None

        created = (data.get('created') or {}).get('date-parts', [[None]])[0]
        year = created[0] if created and created[0] else None

        license_urls = [lic.get('URL', '') for lic in data.get('license', []) if lic.get('URL')]

        return {
            'title': title,
            'authors': '; '.join(authors) if authors else None,
            'year': year,
            'journal': journal,
            'publisher': data.get('publisher'),
            'license': license_urls,
            'references_count': data.get('references-count'),
        }
    except PROVIDER_REQUEST_ERRORS as e:
        # The caller continues without Crossref; the DOI and failure stay visible.
        logger.warning("Crossref metadata lookup failed for %s: %s: %s", doi, type(e).__name__, e)
        return {}
