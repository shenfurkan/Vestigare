import logging
import urllib.parse
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.identifiers.doi import DOI_PATTERN, normalize_doi
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.providers.arxiv import ArxivSource
from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.providers.credentials import get_semantic_scholar_api_key

logger = logging.getLogger(__name__)


SEMANTIC_SCHOLAR_API_BASE = "https://api.semanticscholar.org/graph/v1"

class SemanticScholarSource(BaseSource):
    """Semantic Scholar Academic Graph Source."""
    name = "semantic_scholar"
    priority = 25

    def __init__(self, api_key: str = None):
        self.api_key = api_key

    def try_download(self, target: str, **kwargs) -> DownloadResult:
        doi = normalize_doi(kwargs.get("ads_doi") or target)
        if DOI_PATTERN.fullmatch(doi):
            paper_identifier = f"DOI:{doi}"
            search_query = doi
        else:
            arxiv_id = extract_arxiv_id(kwargs.get("ads_arxiv_id") or target)
            if not arxiv_id:
                return DownloadResult(
                    success=False,
                    source=self.name,
                    error="Semantic Scholar requires a DOI or arXiv identifier",
                )
            doi = None
            paper_identifier = f"ARXIV:{arxiv_id}"
            search_query = arxiv_id

        fields = "title,authors,openAccessPdf,externalIds"
        paper_url = (
            f"{SEMANTIC_SCHOLAR_API_BASE}/paper/"
            f"{urllib.parse.quote(paper_identifier, safe=':/')}"
        )
        token = self.api_key or get_semantic_scholar_api_key()
        headers = {"x-api-key": token} if token else {}
        request_options = {
            "params": {"fields": fields},
            "headers": headers,
            "timeout": 15,
            "retry_statuses": (502, 503, 504),
        }
        try:
            resp = http_get_with_retry(paper_url, **request_options)
            if resp.status_code == 404:
                resp = http_get_with_retry(
                    f"{SEMANTIC_SCHOLAR_API_BASE}/paper/search/match",
                    params={"query": search_query, "fields": fields},
                    headers=headers,
                    timeout=15,
                    retry_statuses=(502, 503, 504),
                )
            if resp.status_code != 200:
                retry_after = (getattr(resp, "headers", {}) or {}).get("Retry-After")
                detail = f"Semantic Scholar HTTP {resp.status_code}"
                if resp.status_code == 429 and retry_after:
                    detail += f" (Retry-After: {retry_after})"
                return DownloadResult(success=False, source=self.name, error=detail)

            data = resp.json()
            # /paper/search/match wraps its single best match in {"data": [...]}.
            if isinstance(data, dict) and isinstance(data.get("data"), list) and "paperId" not in data:
                data = data["data"][0] if data["data"] else None
            if not isinstance(data, dict):
                return DownloadResult(
                    success=False,
                    source=self.name,
                    error="Semantic Scholar returned an invalid paper record",
                )
            external_ids = data.get("externalIds") or {}
            matched_doi = external_ids.get("DOI") if isinstance(external_ids, dict) else None
            if doi and matched_doi and normalize_doi(matched_doi).casefold() != doi.casefold():
                return DownloadResult(
                    success=False,
                    source=self.name,
                    error="Semantic Scholar returned a record with a different DOI",
                )
            metadata = {
                "doi": doi or matched_doi,
                "title": data.get("title", ""),
                "paper_id": data.get("paperId"),
                "external_ids": external_ids,
            }
            ads_bibcode = kwargs.get("ads_bibcode")
            if ads_bibcode:
                metadata["bibcode"] = ads_bibcode
            oa_pdf = data.get("openAccessPdf") or {}
            if not isinstance(oa_pdf, dict):
                oa_pdf = {}
            pdf_url = oa_pdf.get("url")
            if pdf_url:
                pdf_resp = http_get_with_retry(
                    pdf_url,
                    timeout=30,
                    allow_redirects=True,
                    retry_statuses=(502, 503, 504),
                )
                if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                    logger.info("SemanticScholar: downloaded valid PDF from %s", pdf_url)
                    return DownloadResult(
                        success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                        metadata=metadata,
                    )

            # Delegate to arXiv if externalIds contains arXiv ID
            arxiv_id = external_ids.get("ArXiv") if isinstance(external_ids, dict) else None
            if arxiv_id:
                arxiv_result = ArxivSource().try_download(arxiv_id)
                if arxiv_result.success:
                    arxiv_result.metadata.update(metadata)
                return arxiv_result

        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the Semantic Scholar request and payload parsing are guarded.
            return DownloadResult(
                success=False, source=self.name,
                error=f"SemanticScholar resolution failed: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error="SemanticScholar resolution failed")
