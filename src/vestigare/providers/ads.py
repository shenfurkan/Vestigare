"""Search and inspect records from the NASA Astrophysics Data System."""

from __future__ import annotations

from vestigare.config import DEFAULT_DOTENV_PATH as _PACKAGE_DOTENV_PATH

import json
import math
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.providers.headers import get_default_headers

# NASA ADS became SciX; the old host only redirects, so the service's own API
# host is the default and SPF_ADS_BASE selects another deployment.
SCIX_API_BASE = "https://api.scixplorer.org/v1"


def _api_base(value: str) -> str:
    """Return a configured ``https://`` API root without a trailing slash."""
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        # The root is copied into provider reports and cache partitions; a
        # credential pasted into this variable must stop here, unechoed.
        raise ValueError("SPF_ADS_BASE must be an https:// API URL; the configured value is not shown")
    return value.strip().rstrip("/")


ADS_API_BASE = _api_base(os.environ.get("SPF_ADS_BASE", SCIX_API_BASE))
ADS_SEARCH_API = f"{ADS_API_BASE}/search/query"
ADS_BIBTEX_API = f"{ADS_API_BASE}/export/bibtex"
DEFAULT_ADS_ROWS = 5
DEFAULT_ADS_START = 0
ADS_LOOKUP_ROWS = 1
ADS_REQUEST_TIMEOUT_SECONDS = 15
ADS_SORTS = {
    "citations": "citation_count desc",
    "date": "pubdate desc",
    "relevance": "score desc",
}
ADS_SEARCH_FIELDS = [
    "bibcode",
    "title",
    "author",
    "abstract",
    "pubdate",
    "citation_count",
    "doi",
    "identifier",
    "property",
    "pub",
]
ADS_SOURCE_FIELDS = ["bibcode", "doi", "esources", "identifier", "property"]
ADS_INSPECT_FIELDS = ADS_SEARCH_FIELDS + ["abstract", "keyword"]
DEFAULT_DOTENV_PATH = _PACKAGE_DOTENV_PATH
ADS_BIBCODE_PATTERN = re.compile(r"\d{4}[A-Za-z0-9.&]{15}")


def classify_ads_identifier(identifier: str) -> Optional[Tuple[str, str]]:
    """Return the ADS query type and normalized value for a DOI or bibcode."""
    if not isinstance(identifier, str) or not identifier.strip():
        return None
    clean = identifier.strip()
    doi = normalize_doi(clean)
    if DOI_PATTERN.fullmatch(doi):
        return "doi", doi
    if ADS_BIBCODE_PATTERN.fullmatch(clean):
        return "bibcode", clean
    return None


def token_names() -> Tuple[str, ...]:
    """Credential names for the active endpoint, exported values first."""
    if "scixplorer.org" in ADS_API_BASE:
        return ("SCIX_API_TOKEN", "ADS_API_TOKEN", "ADS_TOKEN")
    return ("ADS_API_TOKEN", "ADS_TOKEN", "SCIX_API_TOKEN")


def get_ads_token(dotenv_path: Optional[Path] = None) -> str:
    """Read the exported token, then the repository-root ``.env``.

    The ADS and SciX services issue their own tokens; ``SPF_ADS_BASE`` selects
    which name is consulted first without hiding a configured fallback.
    """
    names = token_names()
    token = next((os.environ[name] for name in names if os.environ.get(name)), None)
    if not token:
        load_dotenv(dotenv_path=dotenv_path or DEFAULT_DOTENV_PATH, override=False)
        token = next((os.environ[name] for name in names if os.environ.get(name)), None)
    if not token:
        raise RuntimeError(f"NASA ADS/SciX authentication requires {' or '.join(names)}")
    return token


def query_ads(
    query: str,
    fields: List[str],
    rows: int = DEFAULT_ADS_ROWS,
    sort: str = ADS_SORTS["citations"],
    start: int = DEFAULT_ADS_START,
    token: Optional[str] = None,
    dotenv_path: Optional[Path] = None,
    timeout: float = ADS_REQUEST_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Run one authenticated NASA ADS query and return its decoded response."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("NASA ADS query must not be empty")
    if not isinstance(rows, int) or isinstance(rows, bool) or rows < ADS_LOOKUP_ROWS:
        raise ValueError("NASA ADS rows must be positive")
    if not isinstance(start, int) or isinstance(start, bool) or start < DEFAULT_ADS_START:
        raise ValueError("NASA ADS start must not be negative")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("NASA ADS timeout must be finite and positive (seconds)")

    params = {
        "q": query,
        "fl": ",".join(fields),
        "rows": str(rows),
        "start": str(start),
        "sort": sort,
    }
    request = urllib.request.Request(
        f"{ADS_SEARCH_API}?{urllib.parse.urlencode(params)}",
        headers={
            **get_default_headers(),
            "Authorization": f"Bearer {token or get_ads_token(dotenv_path)}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"NASA ADS API HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"NASA ADS API request failed: {exc.reason}") from exc
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, dict):
        raise RuntimeError("NASA ADS API response is missing its response object")
    if type(response.get("numFound")) is not int or response["numFound"] < DEFAULT_ADS_START:
        raise RuntimeError("NASA ADS API response has an invalid result count")
    if not isinstance(response.get("docs"), list) or any(
        not isinstance(document, dict) for document in response["docs"]
    ):
        raise RuntimeError("NASA ADS API response is missing its paper records")
    return payload


def search_ads(
    query: str,
    sort: str = "citations",
    rows: int = DEFAULT_ADS_ROWS,
    start: int = DEFAULT_ADS_START,
    token: Optional[str] = None,
    dotenv_path: Optional[Path] = None,
    timeout: float = ADS_REQUEST_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Search ADS and return the result count and paper records."""
    if sort not in ADS_SORTS:
        raise ValueError(f"Unsupported NASA ADS sort order: {sort}")
    payload = query_ads(
        query,
        fields=ADS_SEARCH_FIELDS,
        rows=rows,
        sort=ADS_SORTS[sort],
        start=start,
        token=token,
        dotenv_path=dotenv_path,
        timeout=timeout,
    )
    response = payload["response"]
    return {
        "numFound": response["numFound"],
        "docs": response["docs"],
    }


def inspect_ads(
    bibcode: str,
    token: Optional[str] = None,
    dotenv_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch one ADS record by bibcode; return ``None`` when it is not found."""
    if not isinstance(bibcode, str) or not bibcode.strip():
        raise ValueError("NASA ADS bibcode must not be empty")
    escaped = bibcode.strip().replace("\\", "\\\\").replace('"', '\\"')
    payload = query_ads(
        f'bibcode:"{escaped}"',
        fields=ADS_INSPECT_FIELDS,
        rows=ADS_LOOKUP_ROWS,
        sort=ADS_SORTS["relevance"],
        token=token,
        dotenv_path=dotenv_path,
    )
    docs = payload["response"]["docs"]
    return docs[0] if docs else None


def export_bibtex(
    bibcode: str,
    token: Optional[str] = None,
    dotenv_path: Optional[Path] = None,
) -> str:
    """Export an ADS BibTeX record for one bibcode using the authenticated API."""
    if not isinstance(bibcode, str) or not ADS_BIBCODE_PATTERN.fullmatch(bibcode.strip()):
        raise ValueError("NASA ADS BibTeX export requires a valid bibcode")
    request = urllib.request.Request(
        ADS_BIBTEX_API,
        data=json.dumps({"bibcode": [bibcode.strip()]}).encode("utf-8"),
        headers={
            **get_default_headers(),
            "Authorization": f"Bearer {token or get_ads_token(dotenv_path)}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=ADS_REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"NASA ADS BibTeX export HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"NASA ADS BibTeX export request failed: {exc.reason}") from exc
    bibtex = payload.get("export") if isinstance(payload, dict) else None
    if not isinstance(bibtex, str) or not bibtex.lstrip().startswith("@"):
        raise RuntimeError("NASA ADS BibTeX export returned no BibTeX record")
    return bibtex.strip()


__all__ = [
    "ADS_API_BASE",
    "ADS_BIBCODE_PATTERN",
    "ADS_BIBTEX_API",
    "ADS_LOOKUP_ROWS",
    "ADS_REQUEST_TIMEOUT_SECONDS",
    "ADS_SEARCH_API",
    "ADS_SEARCH_FIELDS",
    "ADS_SOURCE_FIELDS",
    "ADS_SORTS",
    "DEFAULT_ADS_ROWS",
    "DEFAULT_ADS_START",
    "get_ads_token",
    "token_names",
    "classify_ads_identifier",
    "export_bibtex",
    "inspect_ads",
    "query_ads",
    "search_ads",
]
