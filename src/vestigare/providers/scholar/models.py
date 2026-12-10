import re
from dataclasses import dataclass


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        cur = [i + 1]
        for j, cb in enumerate(b):
            cur.append(min(
                prev[j + 1] + 1,
                cur[j] + 1,
                prev[j] + (ca != cb),
            ))
        prev = cur
    return prev[-1]


def _similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    a, b = a.lower().strip(), b.lower().strip()
    max_len = max(len(a), len(b))
    if max_len == 0:
        return 1.0
    return 1.0 - (_levenshtein(a, b) / max_len)


def _strip_title_prefix(title: str) -> str:
    for prefix in ("[PDF]", "[HTML]", "[DOC]", "[CITATION]", "[BOOK]"):
        title = title.removeprefix(prefix)
    return title.strip()


@dataclass
class ScholarArticle:
    title: str
    authors: str = ""
    year: str = ""
    venue: str = ""
    snippet: str = ""
    url: str = ""
    pdf_url: str = ""
    cluster_url: str = ""
    cited_by: int = 0
    num_versions: int = 0
    related_url: str = ""
    scholar_id: str = ""
    doi: str = ""

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "authors": self.authors,
            "year": self.year,
            "venue": self.venue,
            "snippet": self.snippet,
            "url": self.url,
            "pdf_url": self.pdf_url,
            "cluster_url": self.cluster_url,
            "cited_by": self.cited_by,
            "num_versions": self.num_versions,
            "related_url": self.related_url,
            "scholar_id": self.scholar_id,
            "doi": self.doi,
        }


def _parse_authors_line(text: str) -> tuple:
    if not text:
        return "", "", ""
    authors = text
    venue = ""
    if " - " in text:
        authors, venue = text.split(" - ", 1)
    m = re.search(r'\b(19|20)\d{2}\b', authors)
    year = m.group(0) if m else ""
    if m:
        authors = authors[:m.start()].rstrip(" ,")
    m = re.search(r'\b(19|20)\d{2}\b', venue)
    if m and not year:
        year = m.group(0)
        venue = (venue[:m.start()] + venue[m.end():]).strip(" ,")
    return authors.strip(), year, venue.strip(" ,")
