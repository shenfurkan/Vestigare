from __future__ import annotations
from pathlib import Path


LITERATURE_DEFAULT_PROVIDERS = ("ads", "sciverse", "arxiv")

_PROVIDER_ROWS = {"ads": "docs", "arxiv": "docs", **{
    name: "results" for name in ("sciverse", "openalex", "crossref", "semantic_scholar")
}}

_PROVIDER_TOTALS = {
    name: "numFound" if rows == "docs" else "total_count"
    for name, rows in _PROVIDER_ROWS.items()
}

LITERATURE_DEFAULT_LIMIT = 10

LITERATURE_MAX_LIMIT = 50  # Application discovery bound, within Sciverse's API page-size bounds.

LITERATURE_DEFAULT_TIMEOUT_SECONDS = 90.0

LITERATURE_DEFAULT_OUTPUT = Path("literature/_reviews")

LITERATURE_SCHEMA_VERSION = 3

LITERATURE_SORTS = ("relevance", "citations", "date")

LITERATURE_MAX_PAGE = 100

RRF_K = 60
