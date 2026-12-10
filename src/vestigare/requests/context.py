from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import importlib.util
import os
from dotenv import dotenv_values
import vestigare.providers.ads as ads
from vestigare.providers.catalogs import (
    ARXIV_API,
    CROSSREF_SEARCH_API,
    LITERATURE_PROVIDERS,
    OPENALEX_API,
    SEMANTIC_SCHOLAR_SEARCH_API,
)
from vestigare.providers.sciverse import SCIVERSE_API_BASE, get_sciverse_token


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()

def _credentials(dotenv_path=None) -> dict:
    # Resolve all exported aliases before reading file aliases. Loading the file
    # into os.environ could let its primary name beat an exported fallback name.
    file_values = dotenv_values(dotenv_path or ads.DEFAULT_DOTENV_PATH)
    try:
        sciverse_token = get_sciverse_token(dotenv_path)
    except RuntimeError:
        sciverse_token = None
    names = ads.token_names()
    exported = next((os.environ[name] for name in names if os.environ.get(name)), None)
    from_file = next((file_values.get(name) for name in names if file_values.get(name)), None)
    s2_names = ("SEMANTIC_SCHOLAR_API_KEY", "S2_API_KEY")
    s2_key = next((os.environ[name] for name in s2_names if os.environ.get(name, "").strip()), None)
    s2_key = s2_key or next((file_values[name] for name in s2_names if (file_values.get(name) or "").strip()), None)
    values = dict.fromkeys(LITERATURE_PROVIDERS)
    values.update({"ads": exported or from_file, "sciverse": sciverse_token, "semantic_scholar": s2_key})
    return {name: value.strip() if value and value.strip() else None for name, value in values.items()}

def literature_providers(*, dotenv_path=None) -> dict:
    """Report local readiness without network calls or revealing credentials."""
    credentials = _credentials(dotenv_path)
    try:
        sciverse_installed = importlib.util.find_spec("sciverse") is not None
    except (ImportError, ValueError):
        sciverse_installed = False
    return {
        "ads": {
            "available": bool(credentials["ads"]),
            "requires": " or ".join(ads.token_names()),
            "endpoint": ads.ADS_API_BASE,
        },
        "sciverse": {
            "available": bool(credentials["sciverse"]) and sciverse_installed,
            "requires": "(SCIVERSE_API_TOKEN or SCIVERSE_API_KEY) and vestigare[sciverse]",
            "sdk_installed": sciverse_installed,
        },
        "arxiv": {"available": True, "requires": "no credential"},
        "openalex": {
            "available": True,
            "requires": "no credential; optional OPENALEX_API_KEY for account quota",
        },
        "crossref": {"available": True, "requires": "no credential", "endpoint": CROSSREF_SEARCH_API},
        "semantic_scholar": {
            "available": True,
            "requires": "no credential; SEMANTIC_SCHOLAR_API_KEY or S2_API_KEY avoids the shared public quota",
            "endpoint": SEMANTIC_SCHOLAR_SEARCH_API,
        },
    }

def _scopes(credentials: dict) -> dict:
    endpoints = {
        "ads": ads.ADS_API_BASE,
        "sciverse": os.environ.get("SCIVERSE_BASE_URL") or SCIVERSE_API_BASE,
        "arxiv": ARXIV_API,
        "openalex": OPENALEX_API,
        "crossref": CROSSREF_SEARCH_API,
        "semantic_scholar": SEMANTIC_SCHOLAR_SEARCH_API,
    }
    return {name: hashlib.sha256(f"{endpoints[name]}\n{credentials.get(name) or ''}".encode("utf-8")).hexdigest() for name in LITERATURE_PROVIDERS}
