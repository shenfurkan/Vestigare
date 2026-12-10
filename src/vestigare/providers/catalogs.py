"""arXiv, OpenAlex, Crossref and Semantic Scholar metadata search adapters.

Adapters retain provider metadata and return the same
``{"docs"|"results", total}`` shape the federation already validates. Records
are metadata, not evidence of peer review.
"""

from __future__ import annotations

from html import unescape
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.providers.headers import get_default_headers

ARXIV_API = "https://export.arxiv.org/api/query"
OPENALEX_API = "https://api.openalex.org/works"
CROSSREF_SEARCH_API = "https://api.crossref.org/works"
SEMANTIC_SCHOLAR_SEARCH_API = "https://api.semanticscholar.org/graph/v1/paper/search"
LITERATURE_PROVIDERS = ("ads", "sciverse", "arxiv", "openalex", "crossref", "semantic_scholar")
SEMANTIC_SCHOLAR_SEARCH_LIMIT = 1000  # Relevance endpoint cap, not the estimated total.
_CATALOG_MAX_BYTES = 10_000_000
_CROSSREF_SELECT = "DOI,title,author,container-title,issued,type,subtype,abstract,is-referenced-by-count"
_SEMANTIC_SCHOLAR_FIELDS = "title,authors,year,venue,abstract,citationCount,externalIds,publicationTypes"
ARXIV_MAX_TERMS = 10
OPENALEX_SELECT = ",".join(
    (
        "id", "doi", "title", "publication_year", "cited_by_count", "authorships",
        "primary_location", "abstract_inverted_index", "primary_topic", "ids",
        "type", "is_retracted",
    )
)
_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "os": "http://a9.com/-/spec/opensearch/1.1/",
}


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def arxiv_query(query: str) -> str:
    """Treat the query as plain terms; arXiv defaults to OR and would flood."""
    terms = []
    for term in re.split(r"\s+", query.strip()):
        cleaned = re.sub(r"[^\w.\-+]", "", term)
        if cleaned:
            terms.append(cleaned)
    if not terms:
        raise ValueError("arXiv query has no searchable terms")
    return " AND ".join(f'all:"{term}"' for term in terms[:ARXIV_MAX_TERMS])


def _arxiv_entry(entry) -> dict:
    url = entry.findtext("a:id", default="", namespaces=_NS)
    published = entry.findtext("a:published", default="", namespaces=_NS)
    return {
        "id": extract_arxiv_id(url) or url.rsplit("/", 1)[-1],
        "url": url,
        "title": " ".join(entry.findtext("a:title", default="", namespaces=_NS).split()),
        "authors": [
            name for name in (author.findtext("a:name", default="", namespaces=_NS) for author in entry.findall("a:author", _NS)) if name
        ],
        "doi": _text(entry.findtext("arxiv:doi", default=None, namespaces=_NS)),
        "year": int(published[:4]) if published[:4].isdigit() else None,
        "venue": _text(entry.findtext("arxiv:journal_ref", default=None, namespaces=_NS)) or "arXiv",
        "abstract": " ".join(entry.findtext("a:summary", default="", namespaces=_NS).split()),
        "publication_type": "preprint",
    }


def search_arxiv(query: str, limit: int, timeout: float, start: int = 0) -> dict:
    """One relevance-sorted arXiv API request; malformed XML fails closed."""
    params = urllib.parse.urlencode(
        {
            "search_query": arxiv_query(query),
            "start": start,
            "max_results": limit,
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
    )
    request = urllib.request.Request(
        f"{ARXIV_API}?{params}", headers=get_default_headers()
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read().decode("utf-8", errors="replace")
    root = ET.fromstring(payload)
    total = root.findtext("os:totalResults", default="", namespaces=_NS)
    docs = [_arxiv_entry(entry) for entry in root.findall("a:entry", _NS)]
    return {
        "numFound": int(total) if total.isdigit() else len(docs),
        "docs": docs,
        "raw_xml": payload,
    }


def openalex_abstract(inverted_index) -> str | None:
    """Rebuild the abstract from OpenAlex's word-to-position map."""
    if not isinstance(inverted_index, dict):
        return None
    positions = []
    for word, offsets in inverted_index.items():
        if not isinstance(offsets, list):
            return None
        positions.extend((offset, word) for offset in offsets if isinstance(offset, int))
    if not positions:
        return None
    return " ".join(word for _, word in sorted(positions))


def search_openalex(query: str, limit: int, timeout: float, page: int = 1) -> dict:
    """One OpenAlex works search; quota is account-scoped, so failures defer."""
    params = {"search": query, "page": page, "per_page": limit, "select": OPENALEX_SELECT}
    if os.environ.get("OPENALEX_MAILTO"):
        params["mailto"] = os.environ["OPENALEX_MAILTO"]
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    request = urllib.request.Request(
        f"{OPENALEX_API}?{urllib.parse.urlencode(params)}",
        headers={**get_default_headers(), "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    meta = payload.get("meta") if isinstance(payload, dict) else None
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(meta, dict) or not isinstance(results, list):
        raise RuntimeError("OpenAlex response is missing its works list")
    count = meta.get("count")
    return {
        "total_count": count if type(count) is int and count >= 0 else len(results),
        "results": results,
        "meta": meta,
    }


def search_crossref(
    query: str, limit: int, timeout: float, *, start: int, year_from: int | None, year_to: int | None,
) -> dict:
    """Search bibliography with Crossref's public works API (https://api.crossref.org/swagger-ui/)."""
    params = {"query.bibliographic": query, "rows": limit, "offset": start, "select": _CROSSREF_SELECT}
    dates = []
    if year_from is not None:
        dates.append(f"from-pub-date:{year_from:04d}-01-01")
    if year_to is not None:
        dates.append(f"until-pub-date:{year_to:04d}-12-31")
    if dates:
        params["filter"] = ",".join(dates)
    payload = _catalog_json(CROSSREF_SEARCH_API, params, timeout)
    message = payload.get("message")
    envelope = message if isinstance(message, dict) else {}
    return {"total_count": envelope.get("total-results"), "results": envelope.get("items"), "raw": payload}


def search_semantic_scholar(
    query: str, limit: int, timeout: float, *, start: int, year_from: int | None,
    year_to: int | None, token: str | None,
) -> dict:
    """Search Academic Graph relevance (https://api.semanticscholar.org/api-docs/graph)."""
    if start >= SEMANTIC_SCHOLAR_SEARCH_LIMIT:
        raise ValueError("Semantic Scholar relevance search only exposes the first 1,000 results")
    # The relevance endpoint does not match hyphenated query terms.
    params = {
        "query": query.replace("-", " "),
        "offset": start,
        "limit": min(limit, SEMANTIC_SCHOLAR_SEARCH_LIMIT - start),
        "fields": _SEMANTIC_SCHOLAR_FIELDS,
    }
    if year_from is not None or year_to is not None:
        params["year"] = f"{year_from or ''}-{year_to or ''}"
    payload = _catalog_json(SEMANTIC_SCHOLAR_SEARCH_API, params, timeout, token=token)
    total = payload.get("total")
    # The official schema permits a string count; its response examples use integers.
    if isinstance(total, str) and total.isascii() and total.isdecimal() and len(total) <= 20:
        total = int(total)
    return {
        "total_count": total, "results": payload.get("data"),
        "next": payload.get("next"), "raw": payload, "query": params["query"],
    }


def _catalog_json(endpoint: str, params: dict, timeout: float, *, token: str | None = None) -> dict:
    request = urllib.request.Request(
        f"{endpoint}?{urllib.parse.urlencode(params)}",
        headers={**get_default_headers(), "Accept": "application/json"},
    )
    if token:
        request.add_unredirected_header("x-api-key", token)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(_CATALOG_MAX_BYTES + 1)
    if len(raw) > _CATALOG_MAX_BYTES:
        raise RuntimeError("Literature catalog response exceeds the 10 MB read bound")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Literature catalog response must be a JSON object")
    return payload


def _first(values):
    return values[0] if isinstance(values, list) and values else None


def _year_or_none(value) -> int | None:
    return value if type(value) is int and 1 <= value <= 9999 else None


def _citation_count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def normalise_source_record(name: str, raw: dict) -> dict:
    """Map one catalog record onto the shared provider schema."""
    if name == "arxiv":
        return {
            "provider_id": raw.get("id") or raw.get("url"),
            "title": _text(raw.get("title")),
            "authors": raw.get("authors") if isinstance(raw.get("authors"), list) else [],
            "doi": raw.get("doi"),
            "arxiv_id": extract_arxiv_id(str(raw.get("id") or "")) or raw.get("id"),
            "year": raw.get("year") if type(raw.get("year")) is int else None,
            "venue": _text(raw.get("venue")),
            "is_refereed": None,
            "publication_type": "preprint",
            "is_retracted": None,
            "citation_count": None,
            "abstract": _text(raw.get("abstract")),
            "url": _text(raw.get("url")),
        }
    if name == "openalex":
        location = raw.get("primary_location") if isinstance(raw.get("primary_location"), dict) else {}
        source = location.get("source") if isinstance(location.get("source"), dict) else {}
        doi = raw.get("doi")
        landing = location.get("landing_page_url")
        return {
            "provider_id": raw.get("id"),
            "title": _text(raw.get("title")),
            "authors": [
                entry.get("author", {}).get("display_name")
                for entry in raw.get("authorships") or []
                if isinstance(entry, dict) and isinstance(entry.get("author"), dict)
                and entry["author"].get("display_name")
            ],
            "doi": doi,
            "arxiv_id": extract_arxiv_id(str(landing)) if landing else None,
            "year": raw.get("publication_year") if type(raw.get("publication_year")) is int else None,
            "venue": _text(source.get("display_name")),
            "is_refereed": None,
            "publication_type": "preprint" if raw.get("type") == "preprint" else None,
            "is_retracted": raw.get("is_retracted") if isinstance(raw.get("is_retracted"), bool) else None,
            "citation_count": raw.get("cited_by_count") if type(raw.get("cited_by_count")) is int else None,
            "abstract": openalex_abstract(raw.get("abstract_inverted_index")),
            "url": _text(landing) or (_text(doi) if isinstance(doi, str) and DOI_PATTERN.fullmatch(normalize_doi(doi)) else None),
        }
    if name == "crossref":
        doi = _text(raw.get("DOI"))
        issued = raw.get("issued")
        date = _first(issued.get("date-parts")) if isinstance(issued, dict) else None
        abstract = _text(raw.get("abstract"))
        return {
            "provider_id": doi,
            "title": _text(_first(raw.get("title"))),
            "authors": [
                full_name for author in raw.get("author") or []
                if isinstance(author, dict)
                and (full_name := " ".join(
                    part for key in ("given", "family", "name") if (part := _text(author.get(key)))
                ))
            ],
            "doi": doi,
            "arxiv_id": extract_arxiv_id(doi) if doi else None,
            "year": _year_or_none(_first(date)),
            "venue": _text(_first(raw.get("container-title"))),
            "is_refereed": None,
            "publication_type": "preprint" if raw.get("subtype") == "preprint" else _text(raw.get("type")),
            "is_retracted": None,
            "citation_count": _citation_count(raw.get("is-referenced-by-count")),
            "abstract": " ".join(unescape(re.sub(r"<[^>]+>", " ", abstract)).split()) if abstract else None,
            "url": (
                f"https://doi.org/{urllib.parse.quote(normalize_doi(doi), safe='/')}"
                if doi and DOI_PATTERN.fullmatch(normalize_doi(doi)) else None
            ),
        }
    if name == "semantic_scholar":
        external_ids = raw.get("externalIds")
        ids = external_ids if isinstance(external_ids, dict) else {}
        doi = _text(ids.get("DOI"))
        arxiv_id = extract_arxiv_id(_text(ids.get("ArXiv")) or doi or "")
        paper_id = _text(raw.get("paperId"))
        return {
            "provider_id": paper_id,
            "title": _text(raw.get("title")),
            "authors": [
                value for author in raw.get("authors") or []
                if isinstance(author, dict) and (value := _text(author.get("name")))
            ],
            "doi": doi,
            "arxiv_id": arxiv_id,
            "year": _year_or_none(raw.get("year")),
            "venue": _text(raw.get("venue")),
            "is_refereed": None,
            "publication_type": _text(_first(raw.get("publicationTypes"))),
            "is_retracted": None,
            "citation_count": _citation_count(raw.get("citationCount")),
            "abstract": _text(raw.get("abstract")),
            "url": f"https://www.semanticscholar.org/paper/{urllib.parse.quote(paper_id, safe='')}" if paper_id else None,
        }
    raise ValueError(f"Unsupported literature source: {name}")


__all__ = [
    "ARXIV_API",
    "ARXIV_MAX_TERMS",
    "OPENALEX_API",
    "OPENALEX_SELECT",
    "CROSSREF_SEARCH_API",
    "SEMANTIC_SCHOLAR_SEARCH_API",
    "SEMANTIC_SCHOLAR_SEARCH_LIMIT",
    "arxiv_query",
    "normalise_source_record",
    "openalex_abstract",
    "search_arxiv",
    "search_openalex",
    "search_crossref",
    "search_semantic_scholar",
]
