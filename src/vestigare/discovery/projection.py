from __future__ import annotations
from pathlib import Path
import re
from vestigare.discovery.roles import LITERATURE_ROLES, classify_role
from vestigare.providers.catalogs import normalise_source_record
from vestigare.providers.sciverse import sciverse_result_count
from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.discovery.contracts import LITERATURE_SCHEMA_VERSION, RRF_K, _PROVIDER_ROWS, _PROVIDER_TOTALS


def _text(value):
    return value if isinstance(value, str) and value.strip() else None

def _integer(value):
    """Accept OpenAPI integers that protobuf JSON emits as integral floats."""
    if type(value) is int:
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.isascii() and value.lstrip("-").isdecimal():
        return int(value)
    return None

def _is_arxiv_doi(value) -> bool:
    """A DataCite arXiv DOI identifies a preprint, never the published record."""
    return isinstance(value, str) and value.casefold().startswith("10.48550/arxiv.")

def _metadata_list(value) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Provider metadata array has an invalid type")
    return value

def _normalise(name: str, raw: dict) -> dict:
    if name == "ads":
        titles = raw.get("title") or []
        title = titles[0] if isinstance(titles, list) and titles else titles
        authors = _metadata_list(raw.get("author"))
        dois = _metadata_list(raw.get("doi"))
        doi_value = dois[0] if isinstance(dois, list) and dois else None
        arxiv_id = next(
            (found for value in _metadata_list(raw.get("identifier")) if isinstance(value, str) and (found := extract_arxiv_id(value))),
            None,
        )
        if not arxiv_id and isinstance(doi_value, str):
            arxiv_id = extract_arxiv_id(doi_value)
        date = _text(raw.get("pubdate"))
        properties = _metadata_list(raw.get("property"))
        peer_reviewed = True if "REFEREED" in properties else False if "NOTREFEREED" in properties else None
        data = {
            "provider_id": raw.get("bibcode"), "title": _text(title), "authors": authors,
            "doi": doi_value,
            "arxiv_id": arxiv_id,
            "year": int(date[:4]) if date and date[:4].isdigit() else None,
            "venue": _text(raw.get("pub")), "is_refereed": peer_reviewed,
            "citation_count": raw.get("citation_count") if type(raw.get("citation_count")) is int else None,
            "abstract": _text(raw.get("abstract")),
            "publication_type": None, "is_retracted": None,
            "url": f"https://ui.adsabs.harvard.edu/abs/{raw['bibcode']}/abstract" if raw.get("bibcode") else None,
        }
    elif name == "sciverse":
        identifier = _text(raw.get("unique_id"))
        doi_value = raw.get("doi")
        # Only exact identifier forms yield an arXiv id; never guess from titles.
        arxiv_id = extract_arxiv_id(identifier.removeprefix("paper:")) if identifier else None
        if not arxiv_id and isinstance(doi_value, str):
            arxiv_id = extract_arxiv_id(doi_value)
        data = {
            "provider_id": identifier, "content_id": _text(raw.get("doc_id")),
            "title": _text(raw.get("title")),
            "authors": [
                value for author in _metadata_list(raw.get("author"))
                if (value := _text(author.get("name") if isinstance(author, dict) else author))
            ],
            "doi": doi_value or (identifier.removeprefix("paper:") if identifier and identifier.startswith("paper:10.") else None),
            "arxiv_id": arxiv_id, "year": _integer(raw.get("publication_published_year")),
            "venue": _text(raw.get("publication_venue_name_unified")),
            "is_refereed": None, "publication_type": None, "is_retracted": None,
            "citation_count": _integer(raw.get("citation_count")),
            "abstract": _text(raw.get("abstract")),
            "subjects": _metadata_list(raw.get("subjects")),
            "keywords": _metadata_list(raw.get("keywords")),
            "url": None, "is_content_accessible": raw.get("is_content_accessible"),
        }
    elif name in ("arxiv", "openalex", "crossref", "semantic_scholar"):
        data = normalise_source_record(name, raw)
    else:
        raise ValueError(f"Unsupported literature provider: {name}")
    doi = data["doi"]
    data["doi"] = normalize_doi(doi).casefold() if isinstance(doi, str) and DOI_PATTERN.fullmatch(normalize_doi(doi)) else None
    data["provider"] = name
    return data

def _provider_rows(name: str, outcome: dict) -> list:
    response = outcome.get("response") or {}
    if not isinstance(response, dict):
        raise ValueError("Provider response must be an object")
    key = _PROVIDER_ROWS[name]
    rows = response.get(key, [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Provider records must be a list of objects")
    return rows

def _check_metadata(name: str, outcome: dict) -> dict:
    """Preserve malformed raw payloads without losing another source's results."""
    try:
        if "response" in outcome or outcome.get("status") == "completed":
            response = outcome.get("response")
            rows_key, total_key = _PROVIDER_ROWS[name], _PROVIDER_TOTALS[name]
            if not isinstance(response, dict) or not isinstance(response.get(rows_key), list):
                raise ValueError("Provider response is missing its metadata records")
            total = response.get(total_key)
            if name == "sciverse":
                total = sciverse_result_count(total)
            if type(total) is not int or total < 0:
                raise ValueError("Provider response has an invalid result count")
        for row in _provider_rows(name, outcome):
            record = _normalise(name, row)
            if name != "sciverse" and not _text(record["provider_id"]):
                raise ValueError("Provider paper identifier is missing")
    except (TypeError, ValueError, KeyError, AttributeError):
        outcome.update(status="deferred", metadata_error=True)
        outcome.setdefault("error", {"code": "invalid_provider_metadata"})
    return outcome

def _project(manifest: dict, directory: Path) -> dict:
    papers = []
    index = {}
    providers = {}
    for name in manifest["request"]["providers"]:
        outcome = manifest["providers"][name]
        providers[name] = {key: value for key, value in outcome.items() if key not in {"response", "auth_scope"}}
        rows = [] if outcome.get("metadata_error") else _provider_rows(name, outcome)
        for rank, row in enumerate(rows, 1):
            record = _normalise(name, row)
            record["provider_rank"] = rank
            # A DOI identifies one work: provider preprint flags and arXiv
            # versions must not split it into duplicate results. Titles never
            # identify a paper.
            if record["doi"]:
                key = ("doi", record["doi"])
            else:
                # Permission-trimmed rows without identifiers must not merge.
                key = (name, record["provider_id"] or rank)
            if key not in index:
                group = {
                    "title": record["title"], "doi": record["doi"], "sources": [],
                    "records": [], "versions_equivalent": None, "rank_score": 0.0,
                }
                index[key] = group
                papers.append(group)
            group = index[key]
            if name not in group["sources"]:
                group["sources"].append(name)
            group["records"].append(record)

    # An arXiv-only record and a DOI record sharing one exact arXiv identifier
    # describe the same work. Merge the listing but never claim version
    # equivalence; both provider records stay intact.
    for group in papers:
        identifiers = {
            re.sub(r"v\d+$", "", record["arxiv_id"])
            for record in group["records"]
            if record.get("arxiv_id")
        }
        if identifiers:
            group["arxiv_id"] = min(identifiers)
    by_arxiv = {}
    for group in papers:
        if group.get("arxiv_id"):
            by_arxiv.setdefault(group["arxiv_id"], []).append(group)
    merged = set()
    for groups in by_arxiv.values():
        if len(groups) < 2:
            continue
        # The arXiv identifier anchors the same work. A publisher DOI is the
        # stronger anchor; groups with different publisher DOIs are a conflict,
        # not a duplicate.
        publisher_dois = {
            group["doi"]
            for group in groups
            if group.get("doi") and not _is_arxiv_doi(group["doi"])
        }
        if len(publisher_dois) > 1:
            continue
        target = next(
            (group for group in groups if group.get("doi") in publisher_dois),
            groups[0],
        )
        for group in groups:
            if group is target:
                continue
            target["records"].extend(group["records"])
            target["sources"] = sorted(set(target["sources"]) | set(group["sources"]))
            target["linked_by"] = "arxiv_id"
            merged.add(id(group))
    papers = [group for group in papers if id(group) not in merged]

    for group in papers:
        # Multiple versions from one provider are not independent discovery votes.
        best_ranks: dict[str, int] = {}
        for record in group["records"]:
            provider = record["provider"]
            rank: int = record["provider_rank"]
            best_ranks[provider] = min(rank, best_ranks.get(provider, rank))
        group["rank_score"] = round(sum(1.0 / (RRF_K + rank) for rank in best_ranks.values()), 6)
        hint = classify_role(group["title"])
        group["role_hint"] = hint["role"]
        group["role_evidence"] = hint["evidence"]
        group["citation_count"] = max(
            (record["citation_count"] for record in group["records"] if record.get("citation_count") is not None),
            default=None,
        )
        group["year"] = max(
            (record["year"] for record in group["records"] if type(record.get("year")) is int),
            default=None,
        )
        group["is_refereed"] = next(
            (record["is_refereed"] for record in group["records"] if record.get("is_refereed") is not None),
            None,
        )
    sort_order = manifest["request"].get("sort", "relevance")
    if sort_order == "citations":
        papers.sort(key=lambda group: (group["citation_count"] or -1, group["rank_score"]), reverse=True)
    elif sort_order == "date":
        papers.sort(key=lambda group: (group["year"] or 0, group["rank_score"]), reverse=True)
    else:
        papers.sort(
            key=lambda group: (group["rank_score"], group["citation_count"] or -1, group["year"] or 0),
            reverse=True,
        )

    statuses = [outcome["status"] for outcome in providers.values()]
    completed = statuses.count("completed")
    execution_status = "completed" if completed == len(statuses) else "partial" if completed else "deferred"
    return {
        "schema_version": LITERATURE_SCHEMA_VERSION,
        "execution_status": execution_status, "claim_eligible": False,
        "query": manifest["request"]["query"], "sort": sort_order,
        "profile": manifest["request"].get("profile", "general"),
        "created_at": manifest["created_at"],
        "updated_at": manifest["updated_at"], "run_directory": str(directory),
        "manifest_path": str(directory / "manifest.json"),
        "providers": providers, "papers": papers, "answers": [],
        "coverage": "Bounded provider metadata search, not an exhaustive or systematic review.",
    }

def filter_literature_role(result: dict, role) -> dict:
    """Return a display-only view filtered by the title-based role hint."""
    if role is None:
        return result
    if role not in LITERATURE_ROLES:
        raise ValueError(f"Literature role must be one of: {', '.join(LITERATURE_ROLES)}")
    return {
        **result,
        "papers": [paper for paper in result["papers"] if paper.get("role_hint") == role],
        "role_filter": role,
    }
