"""Per-provider query construction for recorded literature searches.

The numerical profile restricts ADS/SciX to venues where method and software
papers appear. It never rewrites the user's search terms: the original query
is kept intact and only a venue clause is appended, so ADS query syntax
remains valid. Venue stems were checked against live ADS records.
"""

from __future__ import annotations

import re

NUMERICAL_VENUES = ("A&A", "AJ", "ApJ", "ApJL", "ApJS", "JCoPh", "JOSS", "MNRAS", "SJNA")
LITERATURE_PROFILES = ("general", "numerical")
_VENUE_PATTERN = re.compile(r"[A-Za-z0-9&.]{1,20}")


def validate_venues(venues) -> tuple[str, ...]:
    """Return a sorted, deduplicated tuple of safe ADS bibstem values."""
    validated = set()
    for venue in venues:
        if not isinstance(venue, str) or not _VENUE_PATTERN.fullmatch(venue.strip()):
            raise ValueError(f"Invalid ADS bibstem: {venue!r}")
        validated.add(venue.strip())
    return tuple(sorted(validated))


def resolve_venues(profile: str, venues=()) -> tuple[str, ...]:
    """An explicit venue list wins; the numerical profile supplies its own."""
    if profile not in LITERATURE_PROFILES:
        raise ValueError(f"Literature profile must be one of: {', '.join(LITERATURE_PROFILES)}")
    if venues:
        return validate_venues(venues)
    return NUMERICAL_VENUES if profile == "numerical" else ()


def build_ads_query(query: str, venues=()) -> str:
    """Append a venue filter without altering the submitted query syntax."""
    if not venues:
        return query
    clauses = " OR ".join(f'bibstem:"{venue}"' for venue in venues)
    return f"({query}) AND ({clauses})"


__all__ = [
    "LITERATURE_PROFILES",
    "NUMERICAL_VENUES",
    "build_ads_query",
    "resolve_venues",
    "validate_venues",
]
