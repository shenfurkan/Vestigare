import re

SCHOLAR_BASE = "https://scholar.google.com/scholar"

SIMILARITY_THRESHOLD = 0.7

MAX_CLUSTER_LINKS = 10

CAPTCHA_WAIT_SECONDS = 10

SEARCH_RESULTS_PER_PAGE = 10

DEFAULT_SEARCH_LIMIT = 20

_LANDING_PAGE_RULES = [
    ("researchgate.net/publication/", "rg"),
    ("/handle/", "dspace"),
    ("/article/view/", "ojs"),
    ("psyarxiv.com/", "osf"),
    ("osf.io/", "osf"),
    ("arxiv.org/abs/", "arxiv"),
    ("biorxiv.org/", "biorxiv"),
    ("medrxiv.org/", "biorxiv"),
    ("ncbi.nlm.nih.gov/pmc/articles/pmc", "pmc"),
    ("hal.science/", "hal"),
    ("archives-ouvertes.fr/", "hal"),
]

def _detect_landing_kind(url: str) -> str:
    lower = url.lower()
    for pattern, kind in _LANDING_PAGE_RULES:
        if pattern in lower:
            return kind
    return ""

_CITED_BY_RE = re.compile(r'Cited by\s*(\d+)', re.IGNORECASE)

_VERSIONS_RE = re.compile(r'(\d+)\s*version', re.IGNORECASE)
