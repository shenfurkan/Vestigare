import re
import urllib.parse
from typing import Optional
from vestigare.identifiers.doi import normalize_doi



_ARXIV_ID_PATTERN = re.compile(
    r"(?:\d{4}\.\d{4,5}(?:v\d+)?|[a-z][a-z.\-]*/\d{7}(?:v\d+)?)",
    re.IGNORECASE,
)

def extract_arxiv_id(target: str) -> Optional[str]:
    """Extract a complete modern or legacy arXiv ID from a supported input."""
    clean = str(target or "").strip()
    if _ARXIV_ID_PATTERN.fullmatch(clean):
        return clean
    if clean.lower().startswith("arxiv:"):
        candidate = clean.split(":", 1)[1].strip()
        return candidate if _ARXIV_ID_PATTERN.fullmatch(candidate) else None

    parsed = urllib.parse.urlparse(clean)
    if parsed.hostname and parsed.hostname.lower() in {
        "arxiv.org",
        "www.arxiv.org",
        "export.arxiv.org",
    }:
        parts = parsed.path.strip("/").split("/")
        for index in range(len(parts)):
            candidate = "/".join(parts[index:]).removesuffix(".pdf")
            if _ARXIV_ID_PATTERN.fullmatch(candidate):
                return candidate

    doi = normalize_doi(clean)
    match = re.fullmatch(r"10\.48550/arxiv\.(.+)", doi, re.IGNORECASE)
    if match and _ARXIV_ID_PATTERN.fullmatch(match.group(1)):
        return match.group(1)
    return None
