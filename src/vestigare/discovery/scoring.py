"""Offline relevance metrics for recorded literature runs.

Scores a recorded ``results.json`` against a hand-curated gold set. This
measures retrieval order only: a paper is relevant because the gold file says
so, not because a provider returned it. No network access and no claim about
scientific validity.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from vestigare.requests.storage import read_json
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi

_ARXIV_PATTERN = re.compile(r"\d{4}\.\d{4,5}")
_BIBCODE_PATTERN = re.compile(r"\d{4}[A-Za-z0-9.&]{15}")


def _gold_identifier(value: str) -> str | None:
    """Canonicalize one gold-set identifier; unknown forms are rejected."""
    if not isinstance(value, str) or not value.strip():
        return None
    clean = value.strip()
    if clean.lower().startswith("arxiv:"):
        clean = clean.split(":", 1)[1].strip()
    clean = re.sub(r"v\d+$", "", clean)
    if _ARXIV_PATTERN.fullmatch(clean):
        return f"arxiv:{clean}"
    if _BIBCODE_PATTERN.fullmatch(clean):
        return f"bibcode:{clean}"
    doi = normalize_doi(clean).casefold()
    return f"doi:{doi}" if DOI_PATTERN.fullmatch(doi) else None


def _paper_identifiers(paper: dict) -> set[str]:
    """Collect exact identifiers from one fused paper group."""
    values = set()

    def add(value):
        identifier = _gold_identifier(value) if isinstance(value, str) else None
        if identifier:
            values.add(identifier)

    add(paper.get("doi"))
    records = paper.get("records")
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        add(record.get("doi"))
        add(record.get("arxiv_id"))
        if record.get("provider") == "ads":
            add(record.get("provider_id"))
    return values


def _gains(ranked: list[set[str]], gold: set[str]) -> list[float]:
    """Binary gain per rank; a gold paper matched twice still counts once."""
    seen = set()
    gains = []
    for identifiers in ranked:
        overlap = identifiers & gold - seen
        gains.append(1.0 if overlap else 0.0)
        seen |= overlap
    return gains


def score_run(run_directory, gold: dict, k_values=(5, 10)) -> dict:
    """Score one recorded run against ``{"query": ..., "relevant": [...]}``.

    ``recall@k`` counts distinct gold identifiers found in the top ``k`` and is
    therefore bounded by 1 even when a provider returns the same paper twice.
    """
    directory = Path(run_directory)
    result = read_json(directory / "results.json")
    papers = result.get("papers")
    if not isinstance(papers, list):
        raise RuntimeError("Recorded results have no paper list")
    relevant = gold.get("relevant") if isinstance(gold, dict) else None
    if not isinstance(relevant, list):
        raise ValueError("Gold set requires a 'relevant' list")
    gold_ids = {identifier for identifier in map(_gold_identifier, relevant) if identifier}
    if not gold_ids:
        raise ValueError("Gold set has no usable DOI, arXiv, or bibcode identifiers")

    ranked = [_paper_identifiers(paper) for paper in papers if isinstance(paper, dict)]
    gains = _gains(ranked, gold_ids)
    first = next((position for position, gain in enumerate(gains, 1) if gain), None)

    metrics = {}
    for k in sorted({int(value) for value in k_values}):
        if k < 1:
            raise ValueError("Score cutoffs must be positive")
        window = gains[:k]
        dcg = sum(gain / math.log2(position + 1) for position, gain in enumerate(window, 1))
        ideal = [1.0] * min(len(gold_ids), k)
        idcg = sum(gain / math.log2(position + 1) for position, gain in enumerate(ideal, 1))
        metrics[f"recall@{k}"] = round(sum(window) / len(gold_ids), 4)
        metrics[f"ndcg@{k}"] = round(dcg / idcg, 4) if idcg else 0.0
    metrics["mrr"] = round(1.0 / first, 4) if first else 0.0
    return {
        "query": gold.get("query", result.get("query")),
        "run_directory": str(directory),
        "papers": len(ranked),
        "gold_identifiers": len(gold_ids),
        "gold_found": int(sum(gains)),
        **metrics,
    }


def format_score(result: dict) -> str:
    """Render one compact line per metric."""
    names = sorted(
        (name for name in result if name.startswith(("recall@", "ndcg@"))),
        key=lambda name: (name.split("@")[0], int(name.split("@")[1])),
    )
    metrics = " | ".join(f"{name}: {result[name]}" for name in [*names, "mrr"])
    return (
        f"Query: {result['query']}\n"
        f"Run: {result['run_directory']}\n"
        f"Papers: {result['papers']} | Gold identifiers: {result['gold_identifiers']} | Found: {result['gold_found']}\n"
        f"{metrics}"
    )


__all__ = ["score_run", "format_score"]
