"""Title-based role hints for literature results.

The hint answers a narrow question: does the title name a review, a software
artifact, a method, or an application? It is deliberately conservative and
always carries the matched cue. It is a discovery aid, not a scientific
classification and not a claim about the paper.
"""

from __future__ import annotations

LITERATURE_ROLES = ("review", "software", "method", "application")
_REVIEW_CUES = ("review", "overview", "survey", "tutorial")
_SOFTWARE_CUES = ("package", "software", "toolkit", "library", "code", "engine")
_METHOD_CUES = (
    "algorithm", "method", "framework", "sampler", "estimator", "formalism",
    "technique", "sampling", "inference", "fitting", "regression", "optimization",
    "diagnostic",
)
_APPLICATION_CUES = (
    "observation", "observations", "data", "measurement", "spectrum", "spectra",
    "catalog", "jwst", "tess", "kepler", "exoplanet", "galaxy", "star",
    "supernova", "survey",
)


def _match(title: str, cues) -> str | None:
    for cue in cues:
        if cue in title:
            return cue
    return None


def classify_role(title) -> dict:
    """Return ``{"role": ..., "evidence": ...}`` from the title alone."""
    if not isinstance(title, str) or not title.strip():
        return {"role": "unknown", "evidence": None}
    normalized = " ".join(title.casefold().split())
    if cue := _match(normalized, _REVIEW_CUES):
        return {"role": "review", "evidence": cue}
    if cue := _match(normalized, _SOFTWARE_CUES):
        return {"role": "software", "evidence": cue}
    if cue := _match(normalized, _METHOD_CUES):
        return {"role": "method", "evidence": cue}
    if cue := _match(normalized, _APPLICATION_CUES):
        return {"role": "application", "evidence": cue}
    return {"role": "unknown", "evidence": None}


__all__ = ["LITERATURE_ROLES", "classify_role"]
