"""Cited passage evidence for a literature-review question, via Sciverse.

Only the supplied query/search options and provider document IDs/offsets/limits
are sent. Local source, files, output directories and analysis records are never
attached or read as query input. Obvious paths/code are rejected as an accident
guard, not a comprehensive data-loss-prevention system. The query itself is sent
to Sciverse; do not put confidential material in it.

Retrieval is discovery, not validation: a provider passage is context, not
verified support for a claim.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from pathlib import Path
import re
import uuid

from vestigare.discovery.contracts import LITERATURE_DEFAULT_OUTPUT, LITERATURE_DEFAULT_TIMEOUT_SECONDS, LITERATURE_SCHEMA_VERSION
from vestigare.requests.context import _scopes, _timestamp
from vestigare.requests.storage import read_json, request_lock, write_json
from vestigare.reading.context import recover_source_context
from vestigare.providers.sciverse import call_with_retry, create_sciverse_client, get_sciverse_token, sciverse_error

REVIEW_MODES = ("fast", "balanced", "quality")
REVIEW_DEFAULT_TOP_K = 20
REVIEW_DEFAULT_EVIDENCE = 5
REVIEW_DEFAULT_CONTEXT = 2000
REVIEW_MAX_QUERY_CHARS = 4096
REVIEW_CONTEXT_LIMIT_MAX = 524288  # Sciverse silently clamps larger limits.
REVIEW_MAX_CONTEXT_CALLS = 3  # Bound pagination and provider quota per passage.

_LOCAL_PATH = re.compile(
    r"(?:^|[\s(\"'])(?:~?/|\.{1,2}/|[A-Za-z]:[\\/]|file://"
    r"|(?:candidate|literature|scratch|notes|src|paper)/)\S+",
    re.IGNORECASE,
)
_SOURCE_CODE = re.compile(
    r"(?m)^\s*(?:def\s+\w+\s*\([^\n]*\)|class\s+\w+(?:\([^\n]*\))?)\s*:\s*$"
)


def _public_query(query) -> str:
    """Accept a literal research question, not a local path or pasted code."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Review query must not be empty")
    if _LOCAL_PATH.search(query) or "```" in query or _SOURCE_CODE.search(query):
        raise ValueError("Refusing to send local paths or code; provide a literature question instead")
    query = " ".join(query.split())
    if len(query) > REVIEW_MAX_QUERY_CHARS:
        raise ValueError(f"Review query must be at most {REVIEW_MAX_QUERY_CHARS} characters")
    return query


def _validate(top_k, evidence, context_limit, mode, timeout) -> None:
    if type(top_k) is not int or not 1 <= top_k <= 100:
        raise ValueError("Review top_k must be between 1 and 100")
    if type(evidence) is not int or not 1 <= evidence <= top_k:
        raise ValueError("Review evidence count must be between 1 and top_k")
    if type(context_limit) is not int or not 1 <= context_limit <= REVIEW_CONTEXT_LIMIT_MAX:
        raise ValueError(f"Review context limit must be between 1 and {REVIEW_CONTEXT_LIMIT_MAX}")
    if mode not in REVIEW_MODES:
        raise ValueError(f"Review mode must be one of: {', '.join(REVIEW_MODES)}")
    if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Review timeout must be finite and positive (seconds per request)")


def _empty_result(exc: BaseException) -> bool:
    """The service reports "no matches" as HTTP 400 EMPTY_RESULT, not as zero hits."""
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) != 400:
        return False
    try:
        return response.json().get("code") == "EMPTY_RESULT"
    except (AttributeError, ValueError):
        return False


def _score(hit):
    if not isinstance(hit, dict):
        raise ValueError("Sciverse hit must be an object")
    value = hit.get("score")
    if value is None:
        return None  # Account permissions can omit optional metadata.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Sciverse hit has an invalid score")
    return float(value)


def _retrieve(query, top_k, evidence, context_limit, mode, timeout, token, directory) -> dict:
    """Search, bounded slices and cached full-source recovery; no local uploads."""

    async def run():
        search = {"query": query, "top_k": top_k, "mode": mode}
        outbound = {"search": search, "content": []}
        full_sources = {}
        async with create_sciverse_client(token=token, timeout=timeout) as client:
            found = await call_with_retry(
                lambda: client.semantic_search(**search), timeout=timeout
            )
            hits = found.get("hits") if isinstance(found, dict) else None
            if not isinstance(hits, list):
                raise ValueError("Sciverse semantic search response is missing hits")
            records = []
            scored = [(_score(hit), hit) for hit in hits]
            for score, hit in sorted(scored, key=lambda item: item[0] if item[0] is not None else -math.inf, reverse=True)[:evidence]:
                doc_id = hit.get("doc_id")
                offset = hit.get("offset")
                record = {
                    "doc_id": doc_id, "offset": offset, "score": score,
                    "title": hit.get("title"), "chunk": hit.get("chunk"),
                    "chunk_id": hit.get("chunk_id"), "page_no": hit.get("page_no"),
                    "source_metadata": {
                        key: hit[key] for key in (
                            "unique_id", "doi", "author", "publication_published_year",
                            "publication_venue_name_unified", "source", "source_type", "lang",
                        ) if key in hit
                    },
                    "context": None, "next_offset": None, "more": False,
                    "context_status": "completed", "context_slices": [],
                }
                try:
                    if not isinstance(doc_id, str) or not doc_id.strip():
                        raise ValueError("Sciverse hit is missing doc_id")
                    if type(offset) is not int or offset < 0:
                        raise ValueError("Sciverse hit has an invalid offset")
                    remaining = context_limit
                    source_length = None
                    for _ in range(REVIEW_MAX_CONTEXT_CALLS):
                        parameters = {"doc_id": doc_id, "offset": offset, "limit": remaining}
                        outbound["content"].append(parameters)
                        content = await call_with_retry(
                            lambda parameters=parameters: client.read_content(**parameters), timeout=timeout
                        )
                        text = content.get("text") if isinstance(content, dict) else None
                        if not isinstance(text, str) or not text.strip() or len(text) > remaining:
                            raise ValueError("Sciverse content must contain nonempty text within the requested limit")
                        record["context_slices"].append({"offset": offset, "text": text})
                        record["context"] = "".join(part["text"] for part in record["context_slices"])
                        record["next_offset"] = content.get("next_offset")
                        record["more"] = content.get("more") is True
                        end = offset + len(text)
                        length = content.get("text_length")
                        # OpenAPI/live use bytes_returned; the prose API docs use
                        # chars_returned. Validate whichever count the service sends.
                        returned = content.get("bytes_returned")
                        expected = len(text.encode("utf-8"))
                        if returned is None:
                            returned = content.get("chars_returned")
                            expected = len(text)
                        if type(returned) is not int or returned != expected:
                            raise ValueError("Sciverse content character/byte count does not match text")
                        # The live service omits text_length although OpenAPI marks
                        # it required; validate it when present, never fabricate it.
                        if length is not None and (
                            type(length) is not int or length < end
                            or (source_length is not None and length != source_length)
                        ):
                            raise ValueError("Sciverse content length is inconsistent with its source slices")
                        if length is not None:
                            source_length = length
                        if type(record["next_offset"]) is not int or record["next_offset"] != end:
                            record["context_note"] = (
                                "The provider cursor does not match the returned text length. "
                                "This text is retained as returned, but its end position is not verified; "
                                "do not join it to a later slice as a continuous quotation."
                            )
                            if (type(record["next_offset"]) is not int or record["next_offset"] <= offset
                                    or type(content.get("more")) is not bool):
                                raise ValueError("Sciverse continuation offset must advance")
                            if doc_id not in full_sources:
                                outbound["content"].append({"doc_id": doc_id, "mode": "full-source-recovery"})
                            recovered = await recover_source_context(
                                client, doc_id, record["context_slices"][0]["text"], context_limit,
                                directory, full_sources, timeout,
                            )
                            record.update(recovered)
                            source = record["source_document"]
                            record["context_slices"] = [{
                                "offset": source["offset"], "text": record["context"],
                                "coordinate_system": source["coordinate_system"],
                            }]
                            record["provider_next_offset"] = record["next_offset"]
                            record["next_offset"] = None
                            record["more"] = source["more"]
                            record["context_note"] = (
                                "Recovered from complete retained source by a unique exact passage match. "
                                "Quote/continuation offsets refer to source_document, not the provider search cursor."
                            )
                            break
                        if type(content.get("more")) is not bool:
                            raise ValueError("Sciverse content continuation flag must be a boolean")
                        if length is not None and content["more"] != (end < length):
                            raise ValueError("Sciverse content continuation flag is inconsistent with its length")
                        remaining -= len(text)
                        offset = end
                        if not record["more"] or remaining == 0:
                            break
                except Exception as exc:  # noqa: BLE001 - any provider read or payload-validation failure must retain the earlier slices and be recorded, not abort the pack
                    # SDK HTTP errors (including unavailable full text) retain earlier evidence.
                    record["context_status"] = "partial" if record["context_slices"] else "deferred"
                    record["content_error"] = sciverse_error(exc)
                records.append(record)
            return {"hits": len(hits), "records": records, "outbound": outbound}

    return asyncio.run(run())


def _project_review(request, provider, records, directory, created_at, cached) -> dict:
    read = sum(1 for record in records if record["context_status"] == "completed")
    if provider["status"] == "deferred":
        status = "deferred"
    elif read == len(records):
        status = "completed"
    else:
        status = "partial"
    return {
        "schema_version": LITERATURE_SCHEMA_VERSION,
        "kind": "review", "execution_status": status,
        "query": request["query"], "top_k": request["top_k"], "mode": request["mode"],
        "created_at": created_at, "updated_at": _timestamp(),
        "run_directory": str(directory), "manifest_path": str(directory / "manifest.json"),
        "cached": cached,
        "provider": provider,
        "evidence": records,
        "coverage": (
            "Passage retrieval over Sciverse, not a systematic review. Each passage "
            "is provider-retrieved context, not a verified claim."
        ),
    }


def review_literature(
    query,
    *,
    output_dir=LITERATURE_DEFAULT_OUTPUT,
    top_k=REVIEW_DEFAULT_TOP_K,
    evidence=None,
    context_limit=REVIEW_DEFAULT_CONTEXT,
    mode="balanced",
    timeout=LITERATURE_DEFAULT_TIMEOUT_SECONDS,
    refresh=False,
    dotenv_path=None,
) -> dict:
    """Record a cited evidence pack for one public literature question.

    Search sends ``query``, ``top_k`` and SDK ``mode``; source reads send only
    provider ``doc_id``, ``offset`` and ``limit``. No local file is uploaded.
    At most three paged calls fill the per-passage code-point budget. A rendered
    cursor mismatch can add one bounded complete-source fetch per document.
    ``refresh`` creates a new record; identical requests reuse their cache.
    """
    query = _public_query(query)
    if evidence is None and type(top_k) is int:
        evidence = min(REVIEW_DEFAULT_EVIDENCE, top_k)
    _validate(top_k, evidence, context_limit, mode, timeout)
    request = {
        "kind": "review", "query": query, "top_k": top_k, "mode": mode,
        "evidence": evidence, "context_limit": context_limit,
        "context_max_calls": REVIEW_MAX_CONTEXT_CALLS,
        "content_recovery": "retained-full-source-v1",
    }
    token = get_sciverse_token(dotenv_path)
    scope = _scopes({"sciverse": token})["sciverse"]
    partition = {"request": request, "auth_scope": scope}
    identity = hashlib.sha256(json.dumps(partition, sort_keys=True).encode("utf-8")).hexdigest()[:24]
    suffix = f"-{uuid.uuid4().hex[:12]}" if refresh else ""
    directory = Path(output_dir).resolve() / f"review-{identity}{suffix}"
    with request_lock(directory):
        manifest_path = directory / "manifest.json"
        results_path = directory / "results.json"
        if results_path.exists():
            manifest = read_json(manifest_path)
            if (manifest.get("schema_version") != LITERATURE_SCHEMA_VERSION
                    or manifest.get("request") != request or manifest.get("auth_scope") != scope):
                raise RuntimeError("Existing review record does not match this request")
            return {**read_json(results_path), "cached": True}

        created_at = _timestamp()
        located = None
        try:
            located = _retrieve(query, top_k, evidence, context_limit, mode, timeout, token, directory)
            provider = {"name": "sciverse", "status": "completed", "hits": located["hits"]}
        except Exception as exc:  # noqa: BLE001 - the SDK raises its own error types; every failure is recorded as deferred with its code, never as zero hits
            if _empty_result(exc):
                # No matching literature is an answer, not a retrieval failure.
                located = {"hits": 0, "records": []}
                provider = {"name": "sciverse", "status": "completed", "hits": 0, "empty_result": True}
            else:
                provider = {"name": "sciverse", "status": "deferred", "error": sciverse_error(exc)}
        manifest = {
            "schema_version": LITERATURE_SCHEMA_VERSION, "kind": "review",
            "request": request, "created_at": created_at, "updated_at": _timestamp(),
            "auth_scope": scope, "timeout_seconds": timeout,
            "outbound": (
                located["outbound"] if located and "outbound" in located else
                {"search": {"query": query, "top_k": top_k, "mode": mode}, "content": []}
            ),
            "provider": provider,
        }
        write_json(manifest_path, manifest)
        result = _project_review(
            request, provider, located["records"] if located else [], directory, created_at, False
        )
        (directory / "evidence.md").write_text(format_literature_review(result), encoding="utf-8")
        write_json(results_path, result)
        return result


def format_literature_review(result: dict) -> str:
    """Render the evidence pack; the complete record stays in results.json."""
    provider = result["provider"]
    detail = provider.get("reason") or (provider.get("error") or {}).get("code") or ""
    passages = len(result["evidence"])
    read = sum(1 for record in result["evidence"] if record["context_status"] == "completed")
    lines = [
        f"Literature review evidence: {result['query']}",
        (f"Status: {result['execution_status']} | Passages: {read}/{passages} context reads completed | "
         f"top_k: {result['top_k']} | Mode: {result['mode']}"),
        f"  sciverse: {provider['status']}" + (f" — {detail}" if detail else "")
        + (f" | {provider['hits']} hits" if provider.get("hits") is not None else ""),
    ]
    for number, record in enumerate(result["evidence"], 1):
        lines.append(f"\n{number}. {record['title'] or '[title unavailable]'}")
        metadata = record.get("source_metadata") or {}
        bibliography = []
        authors = metadata.get("author")
        if isinstance(authors, list):
            names = [author.get("name") if isinstance(author, dict) else author for author in authors]
            names = [name for name in names if isinstance(name, str) and name.strip()]
            if names:
                bibliography.append("Provider author entries: " + ", ".join(names))
        for key in ("publication_published_year", "publication_venue_name_unified", "doi", "unique_id", "source"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                bibliography.append(f"{key}: {value}")
            elif key == "publication_published_year" and type(value) in (int, float) and math.isfinite(value):
                bibliography.append(f"year: {value:g}")
        if any(bibliography):
            lines.append("   " + " | ".join(value for value in bibliography if value))
        if (isinstance(record.get("doc_id"), str) and record["doc_id"].strip()
                and type(record.get("offset")) is int and record["offset"] >= 0):
            location = f"   [doc_id {record['doc_id']}, offset {record['offset']}"
            location += f", page {record['page_no']}]" if record.get("page_no") else "]"
        else:
            location = "   [source location unavailable]"
        score = f"{record['score']:.3f}" if record.get("score") is not None else "unavailable"
        lines.append(f"{location} score {score}")
        source = record.get("source_document")
        if source:
            lines.append(
                f"   Retained source: {source['path']} | source offsets "
                f"{source['offset']}:{source['next_offset']} ({source['coordinate_system']})"
            )
            if source.get("text_path"):
                lines.append(f"   Readable source text: {source['text_path']}")
        context = " ".join(record["context"].split()) if record.get("context") else ""
        if isinstance(record.get("chunk"), str) and record["chunk"]:
            chunk = " ".join(record["chunk"].split())
            # The chunk and context are the same passage at different lengths.
            if not (context and (context.startswith(chunk[:80]) or chunk.startswith(context[:80]))):
                lines.append("   " + chunk[:300] + ("…" if len(chunk) > 300 else ""))
        if context:
            lines.extend("> " + line for line in record["context"].splitlines())
            if len(record.get("context_slices", [])) > 1:
                lines.append("   Context slice offsets: " + ", ".join(str(part["offset"]) for part in record["context_slices"]))
        if record["context_status"] != "completed":
            code = (record.get("content_error") or {}).get("code") or "unknown"
            lines.append(f"   Context incomplete or unavailable — {code}")
        if record.get("context_note"):
            lines.append("   " + record["context_note"])
        if record.get("more") and type(record.get("next_offset")) is int and record["next_offset"] > record["offset"]:
            lines.append(f"   More text available at offset {record['next_offset']}.")
        elif source and source.get("more"):
            lines.append(f"   Continue locally in the retained source text at offset {source['next_offset']}.")
    lines.extend((
        f"\nRecorded at: {result['created_at']}",
        f"Evidence: {result['run_directory']}/results.json",
        f"Markdown: {result['run_directory']}/evidence.md",
        result["coverage"],
    ))
    return "\n".join(lines)


__all__ = [
    "REVIEW_MODES",
    "format_literature_review",
    "review_literature",
]
