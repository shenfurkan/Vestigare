"""Cross-source verification for one paper identifier.

Reports retraction, correction, refereed status and arXiv version only when a
source states it. Unknown fields stay ``None``; a source failure is recorded,
never converted into a negative answer. This is metadata verification, not a
scientific validity claim.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import vestigare.providers.ads as ads
from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.providers.headers import get_default_headers

VERIFY_SCHEMA_VERSION = 1
CROSSREF_API = "https://api.crossref.org/works"
ARXIV_API = "https://export.arxiv.org/api/query"
VERIFY_TIMEOUT_SECONDS = 15.0
_ATOM = {"a": "http://www.w3.org/2005/Atom"}


def _classify(identifier: str) -> tuple[str, str]:
    classified = ads.classify_ads_identifier(identifier)
    if classified:
        return classified
    arxiv_id = extract_arxiv_id(identifier)
    if arxiv_id:
        return "arxiv", arxiv_id
    raise ValueError("Verification requires a DOI, ADS bibcode, or arXiv identifier")


def _get_json(url: str, timeout: float) -> dict:
    request = urllib.request.Request(
        url, headers=get_default_headers()
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Verification source returned a non-object payload")
    return payload


def _crossref(doi: str, timeout: float) -> dict:
    payload = _get_json(f"{CROSSREF_API}/{urllib.parse.quote(doi, safe='/')}", timeout)
    message = payload.get("message")
    if not isinstance(message, dict):
        raise RuntimeError("Crossref response is missing its work record")
    titles = message.get("title")
    title = titles[0] if isinstance(titles, list) and titles else None
    updated_by = message.get("updated-by") if isinstance(message.get("updated-by"), list) else []
    retractions = [
        entry.get("DOI") for entry in updated_by
        if isinstance(entry, dict) and entry.get("type") == "retraction" and entry.get("DOI")
    ]
    corrections = [
        entry.get("DOI") for entry in updated_by
        if isinstance(entry, dict) and entry.get("type") == "correction" and entry.get("DOI")
    ]
    # No retraction notice in Crossref is absence of evidence, not a negative.
    retracted = True if retractions or (isinstance(title, str) and title.upper().startswith("RETRACTED")) else None
    return {
        "title": title,
        "type": message.get("type"),
        "publisher": message.get("publisher"),
        "venue": (message.get("container-title") or [None])[0],
        "citation_count": message.get("is-referenced-by-count") if type(message.get("is-referenced-by-count")) is int else None,
        "retracted": retracted,
        "retraction_dois": retractions,
        "correction_dois": corrections,
    }


def _ads(identifier_type: str, identifier: str, timeout: float, dotenv_path=None) -> dict:
    if identifier_type == "doi":
        query = f'doi:"{identifier}"'
    elif identifier_type == "bibcode":
        query = f'bibcode:"{identifier}"'
    else:
        query = f'identifier:"arXiv:{re.sub(r"v\d+$", "", identifier)}"'
    token = ads.get_ads_token(dotenv_path)
    response = ads.search_ads(query, sort="relevance", rows=1, token=token, timeout=timeout)
    docs = response["docs"]
    if not docs:
        return {"status": "not_found"}
    record = docs[0]
    properties = record.get("property") if isinstance(record.get("property"), list) else []
    identifiers = record.get("identifier") if isinstance(record.get("identifier"), list) else []
    dois = record.get("doi") if isinstance(record.get("doi"), list) else []
    arxiv_id = next(
        (found for value in identifiers if isinstance(value, str) and (found := extract_arxiv_id(value))),
        None,
    )
    return {
        "status": "completed",
        "bibcode": record.get("bibcode"),
        "title": (record.get("title") or [None])[0] if isinstance(record.get("title"), list) else record.get("title"),
        "doi": dois[0] if dois else None,
        "arxiv_id": arxiv_id,
        "refereed": True if "REFEREED" in properties else False if "NOTREFEREED" in properties else None,
        "open_access": "OPENACCESS" in properties,
        "citation_count": record.get("citation_count") if type(record.get("citation_count")) is int else None,
    }


def _arxiv(arxiv_id: str, timeout: float) -> dict:
    params = urllib.parse.urlencode({"id_list": arxiv_id, "max_results": 1})
    request = urllib.request.Request(
        f"{ARXIV_API}?{params}", headers=get_default_headers()
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read().decode("utf-8", errors="replace")
    root = ET.fromstring(payload)
    entry = root.find("a:entry", _ATOM)
    if entry is None:
        return {"status": "not_found"}
    entry_id = entry.findtext("a:id", default="", namespaces=_ATOM)
    match = re.search(r"v(\d+)$", entry_id)
    return {
        "status": "completed",
        "version": int(match.group(1)) if match else None,
        "updated": entry.findtext("a:updated", default=None, namespaces=_ATOM),
        "title": " ".join(entry.findtext("a:title", default="", namespaces=_ATOM).split()),
    }


def verify_paper(identifier, *, timeout=VERIFY_TIMEOUT_SECONDS, dotenv_path=None) -> dict:
    """Verify one exact identifier across Crossref, ADS/SciX, and arXiv."""
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("Verification identifier must not be empty")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("Verification timeout must be positive (seconds)")
    identifier = identifier.strip()
    identifier_type, value = _classify(identifier)

    result = {
        "schema_version": VERIFY_SCHEMA_VERSION,
        "claim_eligible": False,
        "identifier": identifier,
        "identifier_type": identifier_type,
        "doi": value if identifier_type == "doi" else None,
        "bibcode": value if identifier_type == "bibcode" else None,
        "arxiv_id": value if identifier_type == "arxiv" else None,
        "title": None,
        "retracted": None,
        "retraction_dois": [],
        "correction_dois": [],
        "refereed": None,
        "open_access": None,
        "citation_count": None,
        "arxiv_version": None,
        "sources": {},
    }

    doi = result["doi"]
    if doi:
        try:
            crossref = _crossref(doi, timeout)
        except (OSError, ValueError, SyntaxError, RuntimeError) as exc:
            # Only the Crossref request and payload parsing are guarded; URLError
            # is an OSError and XML parse errors are SyntaxError.
            result["sources"]["crossref"] = {"status": "deferred", "error": type(exc).__name__}
        else:
            result["sources"]["crossref"] = {"status": "completed"}
            for key in ("title", "retracted", "retraction_dois", "correction_dois", "citation_count"):
                result[key] = crossref[key]
            result["crossref_type"] = crossref["type"]
            result["venue"] = crossref["venue"]
    else:
        result["sources"]["crossref"] = {"status": "skipped", "reason": "requires a DOI"}

    try:
        ads.get_ads_token(dotenv_path)
    except RuntimeError:
        result["sources"]["ads"] = {"status": "skipped", "reason": "missing or invalid ADS/SciX token"}
    else:
        try:
            ads_record = _ads(identifier_type, value, timeout, dotenv_path)
        except (OSError, ValueError, SyntaxError, RuntimeError) as exc:
            # A configured token means a failure here is a provider failure, not
            # a skipped source; record it as deferred so it cannot read as absent.
            result["sources"]["ads"] = {"status": "deferred", "error": type(exc).__name__}
        else:
            result["sources"]["ads"] = {"status": ads_record.pop("status")}
            if result["sources"]["ads"]["status"] == "completed":
                result["bibcode"] = result["bibcode"] or ads_record.get("bibcode")
                result["doi"] = result["doi"] or ads_record.get("doi")
                result["arxiv_id"] = result["arxiv_id"] or ads_record.get("arxiv_id")
                for key in ("refereed", "open_access", "citation_count"):
                    if result[key] is None:
                        result[key] = ads_record.get(key)
                if result["title"] is None:
                    result["title"] = ads_record.get("title")

    arxiv_id = result["arxiv_id"]
    if arxiv_id:
        try:
            arxiv = _arxiv(arxiv_id, timeout)
        except (OSError, ValueError, SyntaxError, RuntimeError) as exc:
            # Same transport/parse boundary as Crossref for the arXiv API.
            result["sources"]["arxiv"] = {"status": "deferred", "error": type(exc).__name__}
        else:
            result["sources"]["arxiv"] = {"status": arxiv.pop("status")}
            if result["sources"]["arxiv"]["status"] == "completed":
                result["arxiv_version"] = arxiv.get("version")
                if result["title"] is None:
                    result["title"] = arxiv.get("title")
    else:
        result["sources"]["arxiv"] = {"status": "skipped", "reason": "no exact arXiv identifier"}

    if result["doi"] and not DOI_PATTERN.fullmatch(normalize_doi(result["doi"])):
        result["doi"] = None
    return result


def format_verification(result: dict) -> str:
    """Render a compact, explicit verification summary."""
    def flag(value, true, false, unknown):
        return unknown if value is None else true if value is True else false

    arxiv_display = result.get("arxiv_id") or "[unavailable]"
    if result.get("arxiv_version") and not re.search(r"v\d+$", arxiv_display):
        arxiv_display += f"v{result['arxiv_version']}"
    lines = [
        f"Paper: {result.get('title') or '[title unavailable]'}",
        (
            f"DOI: {result.get('doi') or '[unavailable]'} | "
            f"Bibcode: {result.get('bibcode') or '[unavailable]'} | "
            f"arXiv: {arxiv_display}"
        ),
        (
            f"Retracted: {flag(result.get('retracted'), 'YES', 'no', 'unknown')} | "
            f"Refereed: {flag(result.get('refereed'), 'yes', 'no', 'unknown')} | "
            f"Open access: {flag(result.get('open_access'), 'yes', 'no', 'unknown')} | "
            f"Citations: {result.get('citation_count') if result.get('citation_count') is not None else 'unknown'}"
        ),
    ]
    if result.get("retraction_dois"):
        lines.append("Retraction DOI(s): " + ", ".join(result["retraction_dois"]))
    if result.get("correction_dois"):
        lines.append("Correction DOI(s): " + ", ".join(result["correction_dois"]))
    for name, outcome in result["sources"].items():
        detail = outcome.get("reason") or outcome.get("error")
        lines.append(f"  {name}: {outcome['status']}" + (f" — {detail}" if detail else ""))
    return "\n".join(lines)


__all__ = ["VERIFY_SCHEMA_VERSION", "format_verification", "verify_paper"]
