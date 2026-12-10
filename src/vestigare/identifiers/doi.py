import re



DOI_PATTERN = re.compile(r'\b(10\.\d{4,}(?:\.\d+)*/(?:(?!["&\'<>])\S)+)\b')

def normalize_doi(doi: str) -> str:
    doi = doi.strip()
    doi = doi.split('?')[0].split('#')[0]
    doi = re.sub(r'^https?://', '', doi)
    doi = re.sub(r'^(www\.)?(dx\.)?doi\.org/', '', doi, flags=re.IGNORECASE)
    doi = re.sub(r'^doi:', '', doi, flags=re.IGNORECASE)
    return doi.strip('/')

def extract_doi(text: str) -> str:
    match = DOI_PATTERN.search(text)
    if match:
        return normalize_doi(match.group(1))
    return text
