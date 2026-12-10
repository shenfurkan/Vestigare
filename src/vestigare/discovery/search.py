from __future__ import annotations
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
from urllib.error import HTTPError
import uuid
import vestigare.providers.ads as ads
from vestigare.discovery.profile import LITERATURE_PROFILES, build_ads_query, resolve_venues
from vestigare.providers.catalogs import (
    SEMANTIC_SCHOLAR_SEARCH_LIMIT, arxiv_query, search_arxiv, search_crossref,
    search_openalex, search_semantic_scholar,
)
from vestigare.requests.storage import read_json, request_lock, write_json
from vestigare.providers.sciverse import call_sciverse, call_with_retry, sciverse_error, sciverse_result_count
from vestigare.requests.context import _credentials, _scopes, _timestamp, literature_providers
from vestigare.discovery.contracts import LITERATURE_DEFAULT_LIMIT, LITERATURE_DEFAULT_OUTPUT, LITERATURE_DEFAULT_PROVIDERS, LITERATURE_DEFAULT_TIMEOUT_SECONDS, LITERATURE_MAX_LIMIT, LITERATURE_MAX_PAGE, LITERATURE_SCHEMA_VERSION, LITERATURE_SORTS
from vestigare.providers.catalogs import LITERATURE_PROVIDERS
from vestigare.discovery.projection import _check_metadata, _project


def _validate(query, limit, year_from, year_to, timeout, providers, sort, profile="general", page=1) -> None:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Literature query must not be empty")
    if type(limit) is not int or not 1 <= limit <= LITERATURE_MAX_LIMIT:
        raise ValueError(f"Literature limit must be between 1 and {LITERATURE_MAX_LIMIT} per provider")
    if type(page) is not int or not 1 <= page <= LITERATURE_MAX_PAGE:
        raise ValueError(f"Literature page must be between 1 and {LITERATURE_MAX_PAGE}")
    for year in (year_from, year_to):
        if year is not None and (type(year) is not int or not 1 <= year <= 9999):
            raise ValueError("Publication years must be integers between 1 and 9999")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError("year_from must not exceed year_to")
    if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Literature timeout must be finite and positive (seconds per provider)")
    if not providers or any(provider not in LITERATURE_PROVIDERS for provider in providers):
        raise ValueError(f"Literature providers must be one of: {', '.join(LITERATURE_PROVIDERS)}")
    if sort not in LITERATURE_SORTS:
        raise ValueError(f"Literature sort must be one of: {', '.join(LITERATURE_SORTS)}")
    if profile not in LITERATURE_PROFILES:
        raise ValueError(f"Literature profile must be one of: {', '.join(LITERATURE_PROFILES)}")

def _search_provider(name: str, request: dict, credential: str | None, timeout: float) -> dict:
    query, limit = request["query"], request["limit"]
    page = request.get("page", 1)
    start = (page - 1) * limit
    years = {key: request[key] for key in ("year_from", "year_to") if request[key] is not None}
    if name == "ads":
        ads_query = build_ads_query(query, request.get("venues", ()))
        if years:
            ads_query = f"({ads_query}) year:{years.get('year_from', '*')}-{years.get('year_to', '*')}"
        response = ads.search_ads(
            ads_query, sort="relevance", rows=limit, start=start, token=credential, timeout=timeout
        )
        return {
            "status": "completed", "query": ads_query, "response": response,
            "has_more": response["numFound"] > start + len(response["docs"]),
        }
    if name == "sciverse":
        async def retrieve():
            return await call_with_retry(
                lambda: call_sciverse(
                    "search_papers", token=credential, timeout=timeout, query=query,
                    collection="papers", page=page, page_size=limit,
                    impact_boost="MILD", **years,
                ),
                timeout=timeout,
            )

        response = asyncio.run(retrieve())
        # Keep the original parsed response even when its metadata is invalid.
        # The shared validator checks fresh and cached responses identically.
        rows = response.get("results") if isinstance(response, dict) else None
        total = response.get("total_count") if isinstance(response, dict) else None
        try:
            total = sciverse_result_count(total)
        except ValueError:
            total = None  # Retain the raw response for the shared validator.
        has_more = (
            total > start + len(rows)
            if type(total) is int and total >= 0 and isinstance(rows, list)
            else None
        )
        return {"status": "completed", "query": query, "response": response, "has_more": has_more}
    if name == "arxiv":
        response = search_arxiv(query, limit, timeout, start=start)
        return {
            "status": "completed", "query": arxiv_query(query), "response": response,
            "has_more": response["numFound"] > start + len(response["docs"]),
        }
    if name == "openalex":
        response = search_openalex(query, limit, timeout, page=page)
        return {
            "status": "completed", "query": query, "response": response,
            "has_more": response["total_count"] > start + len(response["results"]),
        }
    if name == "crossref":
        response = search_crossref(
            query, limit, timeout, start=start,
            year_from=request["year_from"], year_to=request["year_to"],
        )
        total, rows = response["total_count"], response["results"]
        has_more = total > start + len(rows) if type(total) is int and isinstance(rows, list) else None
        return {"status": "completed", "query": query, "response": response, "has_more": has_more}
    if name == "semantic_scholar":
        if start >= SEMANTIC_SCHOLAR_SEARCH_LIMIT:
            return {"status": "unavailable", "reason": "Semantic Scholar exposes only the first 1,000 relevance results"}
        response = search_semantic_scholar(
            query, limit, timeout, token=credential, start=start,
            year_from=request["year_from"], year_to=request["year_to"],
        )
        next_offset = response["next"]
        if next_offset is not None and (type(next_offset) is not int or next_offset <= start):
            return {
                "status": "deferred", "query": response["query"], "response": response,
                "metadata_error": True, "error": {"code": "invalid_provider_pagination"},
            }
        return {
            "status": "completed", "query": response["query"], "response": response,
            "has_more": next_offset is not None and next_offset < SEMANTIC_SCHOLAR_SEARCH_LIMIT,
        }
    raise ValueError(f"Unsupported literature provider: {name}")

def _execute(directory: Path, request: dict, credentials: dict, scopes: dict, readiness: dict, timeout: float) -> dict:
    with request_lock(directory):
        path = directory / "manifest.json"
        manifest = read_json(path) if path.exists() else {
            "schema_version": LITERATURE_SCHEMA_VERSION, "request": request,
            "created_at": _timestamp(), "providers": {}, "claim_eligible": False,
        }
        if manifest.get("schema_version") != LITERATURE_SCHEMA_VERSION or manifest.get("request") != request:
            raise RuntimeError("Existing literature manifest does not match this request")
        if not isinstance(manifest.get("providers"), dict) or not isinstance(manifest.get("created_at"), str):
            raise RuntimeError("Incomplete literature manifest")
        previous_outcomes = {}
        for name in request["providers"]:
            provider_path = directory / f"{name}.json"
            previous = read_json(provider_path) if provider_path.exists() else None
            if previous and previous.get("auth_scope") != scopes[name] and previous.get("status") != "unavailable":
                raise RuntimeError(f"{name} account or API endpoint changed; start a new search")
            previous_outcomes[name] = previous
        manifest.update(updated_at=_timestamp(), timeout_seconds=timeout)
        write_json(path, manifest)

        def retrieve(name):
            provider_path = directory / f"{name}.json"
            previous = previous_outcomes[name]
            if previous and previous.get("status") == "completed":
                outcome = _check_metadata(name, {**previous, "cached": True})
                if outcome.get("metadata_error"):
                    write_json(provider_path, outcome)
                return outcome
            if not readiness[name]["available"]:
                outcome = {"status": "unavailable", "reason": readiness[name]["requires"]}
            else:
                try:
                    outcome = _search_provider(name, request, credentials[name], timeout)
                except HTTPError as exc:
                    outcome = {"status": "deferred", "error": {"code": "HTTPError", "http_status": exc.code}}
                except (RuntimeError, ValueError, TimeoutError, OSError, SyntaxError) as exc:
                    # SyntaxError covers a malformed XML provider payload; the
                    # outcome stays deferred with its code, not an empty result.
                    outcome = {"status": "deferred", "error": {"code": type(exc).__name__}}
                except Exception as exc:  # noqa: BLE001 - each provider's SDK raises its own error types; the failure is recorded as deferred with its code, never as an empty result
                    # Keep the provider code/status, never exception text or credentials.
                    response = getattr(exc, "response", None)
                    error = sciverse_error(exc) if name == "sciverse" else {
                        "code": type(exc).__name__, "http_status": getattr(response, "status_code", None),
                    }
                    outcome = {"status": "deferred", "error": error}
            outcome = _check_metadata(name, outcome)
            outcome.update(auth_scope=scopes[name], retrieved_at=_timestamp(), cached=False)
            write_json(provider_path, outcome)
            return outcome

        # Network-bound work only; reserve two logical CPUs as on other pools.
        cpu_count = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
        workers = min(len(request["providers"]), max(1, cpu_count - 2))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {name: pool.submit(retrieve, name) for name in request["providers"]}
            for name, future in futures.items():
                manifest["providers"][name] = future.result()
                manifest["updated_at"] = _timestamp()
                write_json(path, manifest)
        result = _project(manifest, directory)
        write_json(directory / "results.json", result)
        return result

def search_literature(query: str, *, output_dir=LITERATURE_DEFAULT_OUTPUT, limit=LITERATURE_DEFAULT_LIMIT, year_from=None, year_to=None, timeout=LITERATURE_DEFAULT_TIMEOUT_SECONDS, providers=None, sort="relevance", profile="general", venues=(), page=1, refresh=False, dotenv_path=None) -> dict:
    """Search federated metadata catalogs; preserve provider outcomes and cache identity.

    ``limit`` is per provider; ``page`` selects the provider page (1-based) and
    is recorded in the request. The federation never silently truncates results.
    ``sort`` orders the fused provider window after retrieval; it does not ask a
    provider for a globally most-cited or newest result set.
    ``profile`` and ``venues`` restrict the ADS/SciX venue set without rewriting
    the submitted query.
    Crossref, Semantic Scholar and OpenAlex are opt-in. Each selected provider
    receives the public query; never include confidential text.
    ``refresh`` deliberately creates a new run; normal identical calls reuse it.
    """
    venues = resolve_venues(profile, venues)
    providers = tuple(dict.fromkeys(LITERATURE_DEFAULT_PROVIDERS if providers is None else providers))
    _validate(query, limit, year_from, year_to, timeout, providers, sort, profile, page)
    # A provider selection is a set. Reordering CLI flags must not create a
    # different cache partition or a duplicate remote search.
    providers = tuple(name for name in LITERATURE_PROVIDERS if name in providers)
    credentials = _credentials(dotenv_path)
    scopes = _scopes(credentials)
    request = {"query": query.strip(), "limit": limit, "year_from": year_from, "year_to": year_to, "providers": list(providers), "sort": sort, "profile": profile, "venues": list(venues), "page": page}
    partition = {"request": request, "auth_scopes": {name: scopes[name] for name in providers}}
    identity = hashlib.sha256(json.dumps(partition, sort_keys=True).encode("utf-8")).hexdigest()[:24]
    suffix = f"-{uuid.uuid4().hex[:12]}" if refresh else ""
    directory = Path(output_dir).resolve() / f"search-{identity}{suffix}"
    return _execute(directory, request, credentials, scopes, literature_providers(dotenv_path=dotenv_path), timeout)

def resume_literature(run_directory, *, dotenv_path=None) -> dict:
    """Resume only this recorded search; completed providers are not rerun."""
    directory = Path(run_directory).resolve()
    manifest = read_json(directory / "manifest.json")
    if manifest.get("schema_version") != LITERATURE_SCHEMA_VERSION:
        raise RuntimeError("Unsupported literature manifest version; start a new paper search")
    if manifest.get("kind") == "snowball":
        raise RuntimeError("Snowball runs are a single recorded request; run `paper snowball` again")
    try:
        request = manifest["request"]
        timeout = manifest["timeout_seconds"]
        profile = request.get("profile", "general")
        resolve_venues(profile, request.get("venues") or ())
        _validate(request["query"], request["limit"], request["year_from"], request["year_to"], timeout, request["providers"], request.get("sort", "relevance"), profile, request.get("page", 1))
    except (KeyError, TypeError) as exc:
        raise RuntimeError("Incomplete literature manifest") from exc
    credentials = _credentials(dotenv_path)
    return _execute(directory, request, credentials, _scopes(credentials), literature_providers(dotenv_path=dotenv_path), timeout)
