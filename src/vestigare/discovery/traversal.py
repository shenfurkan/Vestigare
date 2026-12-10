"""Citation-graph expansion around one seed paper.

Forward and backward traversal use the ADS/SciX second-order operators. This
is discovery, not verification: a citation edge does not show that the citing
paper supports the cited claim.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

import vestigare.providers.ads as ads
from vestigare.discovery.contracts import LITERATURE_DEFAULT_OUTPUT, LITERATURE_DEFAULT_TIMEOUT_SECONDS, LITERATURE_MAX_LIMIT, LITERATURE_SCHEMA_VERSION
from vestigare.discovery.projection import _project
from vestigare.requests.context import _scopes, _timestamp
from vestigare.requests.storage import read_json, request_lock, write_json
from vestigare.identifiers.arxiv import extract_arxiv_id

SNOWBALL_DIRECTIONS = ("forward", "backward", "similar")
_DIRECTION_OPERATOR = {"forward": "citations", "backward": "references", "similar": "similar"}
# Forward finds new work building on the seed; backward finds foundational work.
_DIRECTION_SORT = {"forward": "date", "backward": "citations", "similar": "relevance"}


def _seed_query(seed: str) -> str:
    """Use one exact identifier form; never resolve by title."""
    classified = ads.classify_ads_identifier(seed)
    if classified:
        kind, value = classified
        return f'{kind}:"{value}"'
    arxiv_id = extract_arxiv_id(seed)
    if arxiv_id:
        return f'identifier:"arXiv:{re.sub(r"v\d+$", "", arxiv_id)}"'
    raise ValueError("Snowball seed must be a DOI, ADS bibcode, or arXiv identifier")


def _direction_query(bibcode: str, direction: str) -> str:
    escaped = bibcode.replace("\\", "\\\\").replace('"', '\\"')
    return f'{_DIRECTION_OPERATOR[direction]}(bibcode:"{escaped}")'


def snowball_literature(
    seed,
    *,
    direction="forward",
    limit=25,
    output_dir=LITERATURE_DEFAULT_OUTPUT,
    timeout=LITERATURE_DEFAULT_TIMEOUT_SECONDS,
    dotenv_path=None,
) -> dict:
    """Record one citation-graph expansion around an exact seed identifier."""
    if direction not in SNOWBALL_DIRECTIONS:
        raise ValueError(f"Snowball direction must be one of: {', '.join(SNOWBALL_DIRECTIONS)}")
    if type(limit) is not int or not 1 <= limit <= LITERATURE_MAX_LIMIT:
        raise ValueError(f"Snowball limit must be between 1 and {LITERATURE_MAX_LIMIT}")
    if not isinstance(seed, str) or not seed.strip():
        raise ValueError("Snowball seed must not be empty")
    seed = seed.strip()
    request = {
        "kind": "snowball", "query": seed, "seed": seed, "direction": direction,
        "limit": limit, "year_from": None, "year_to": None, "providers": ["ads"],
        "sort": _DIRECTION_SORT[direction], "profile": "general", "venues": [],
    }
    seed_query = _seed_query(seed)
    token = ads.get_ads_token(dotenv_path)
    scope = _scopes({"ads": token})["ads"]
    partition = {"request": request, "auth_scope": scope}
    identity = hashlib.sha256(json.dumps(partition, sort_keys=True).encode("utf-8")).hexdigest()[:24]
    directory = Path(output_dir).resolve() / f"snowball-{identity}"
    with request_lock(directory):
        manifest_path = directory / "manifest.json"
        results_path = directory / "results.json"
        if results_path.exists():
            manifest = read_json(manifest_path)
            if (manifest.get("schema_version") != LITERATURE_SCHEMA_VERSION
                    or manifest.get("request") != request or manifest.get("auth_scope") != scope):
                raise RuntimeError("Existing snowball record does not match this request")
            return read_json(results_path)

        lookup = ads.search_ads(seed_query, rows=1, sort="citations", token=token, timeout=timeout)
        records = lookup["docs"]
        if not records:
            raise LookupError(f"Snowball seed not found in ADS: {seed}")
        bibcode = records[0].get("bibcode")
        if not bibcode:
            raise RuntimeError("ADS seed record has no bibcode")

        query = _direction_query(bibcode, direction)
        response = ads.search_ads(
            query, rows=limit, sort=_DIRECTION_SORT[direction], token=token, timeout=timeout
        )
        now = _timestamp()
        manifest = {
            "schema_version": LITERATURE_SCHEMA_VERSION,
            "kind": "snowball", "request": request,
            "auth_scope": scope, "timeout_seconds": timeout,
            "seed_record": records[0], "created_at": now, "updated_at": now,
            "providers": {
                "ads": {
                    "status": "completed", "query": query, "response": response,
                    "has_more": response["numFound"] > len(response["docs"]),
                    "retrieved_at": now, "cached": False,
                }
            },
            "claim_eligible": False,
        }
        write_json(manifest_path, manifest)
        result = _project(manifest, directory)
        result["kind"] = "snowball"
        result["direction"] = direction
        result["seed_bibcode"] = bibcode
        write_json(results_path, result)
        return result


__all__ = ["SNOWBALL_DIRECTIONS", "snowball_literature"]
