import logging
import re
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
import vestigare.providers.ads as ads
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.identifiers.arxiv import extract_arxiv_id

logger = logging.getLogger(__name__)


class AdsSource(BaseSource):
    """NASA Astrophysics Data System Source."""
    name = "nasa_ads"
    priority = 18

    def __init__(self, api_key: str = None, prefer_refereed_pdf: bool = False):
        self.api_key = api_key
        self.prefer_refereed_pdf = prefer_refereed_pdf

    def _lookup_record(self, identifier: str):
        classified = ads.classify_ads_identifier(identifier)
        arxiv_id = extract_arxiv_id(identifier)
        if classified is None and arxiv_id is None:
            raise ValueError("Expected a DOI, arXiv identifier, or NASA ADS bibcode")
        if classified:
            identifier_type, normalized = classified
        else:
            identifier_type, normalized = "identifier", arxiv_id
        query_value = (
            re.sub(r"v\d+$", "", normalized, flags=re.IGNORECASE)
            if identifier_type == "identifier"
            else normalized
        )
        escaped = query_value.replace("\\", "\\\\").replace('"', '\\"')
        query = (
            f"identifier:{escaped}"
            if identifier_type == "identifier"
            else f'{identifier_type}:"{escaped}"'
        )
        token = self.api_key or ads.get_ads_token()
        response = ads.query_ads(
            query,
            fields=ads.ADS_SOURCE_FIELDS,
            rows=ads.ADS_LOOKUP_ROWS,
            sort=ads.ADS_SORTS["relevance"],
            token=token,
        )
        docs = response.get("response", {}).get("docs", [])
        return (docs[0], identifier_type, normalized) if docs else (None, identifier_type, normalized)

    @staticmethod
    def _list_field(value):
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple, set)):
            return list(value)
        return []

    def lookup_metadata(self, identifier: str) -> dict:
        """Return source availability and refereed status from one exact ADS record."""
        record, identifier_type, normalized = self._lookup_record(identifier)
        if record is None:
            return {
                identifier_type: normalized,
                "ads_record_found": False,
                "ads_lookup_status": "not_found",
                "is_refereed": None,
                "property": [],
                "esources": [],
            }

        properties = self._list_field(record.get("property"))
        esources = self._list_field(record.get("esources"))
        dois = self._list_field(record.get("doi"))
        identifiers = self._list_field(record.get("identifier"))
        metadata = {
            "bibcode": record.get("bibcode"),
            "ads_record_found": True,
            "ads_lookup_status": "matched",
            "is_refereed": "REFEREED" in properties,
            "property": properties,
            "esources": esources,
        }
        if doi := (normalized if identifier_type == "doi" else next(iter(dois), None)):
            metadata["doi"] = doi
        for value in identifiers:
            if arxiv_id := extract_arxiv_id(value):
                metadata["arxiv_id"] = arxiv_id
                break
        if arxiv_id := extract_arxiv_id(identifier):
            metadata["arxiv_id"] = arxiv_id
        return metadata

    def try_download(self, identifier: str, **kwargs) -> DownloadResult:
        pdf_failure = None
        try:
            metadata = self.lookup_metadata(identifier)
            if not metadata["ads_record_found"]:
                return DownloadResult(
                    success=False,
                    source=self.name,
                    metadata=metadata,
                    error="Not found in ADS",
                )
            bibcode = metadata.get("bibcode")
            if not bibcode:
                return DownloadResult(
                    success=False,
                    source=self.name,
                    metadata=metadata,
                    error="ADS record is missing its bibcode",
                )

            prefer_refereed_pdf = kwargs.get(
                "prefer_refereed_pdf", self.prefer_refereed_pdf
            )
            if prefer_refereed_pdf:
                link_types = (
                    ["PUB_PDF"]
                    if metadata["is_refereed"] is True
                    and "PUB_PDF" in metadata["esources"]
                    else []
                )
            else:
                link_types = [
                    link_type
                    for link_type in ("PUB_PDF", "EPRINT_PDF", "ADS_PDF")
                    if link_type in metadata["esources"]
                ]

            for link_type in link_types:
                pdf_url = f"https://ui.adsabs.harvard.edu/link_gateway/{bibcode}/{link_type}"
                try:
                    pdf_resp = http_get_with_retry(
                        pdf_url, timeout=30, allow_redirects=True
                    )
                except PROVIDER_REQUEST_ERRORS as exc:
                    # One link type failing must not discard the others; the last
                    # reason is reported when no link yields a PDF.
                    pdf_failure = f"{type(exc).__name__}: {exc}"
                    logger.debug("ADS PDF request failed for %s: %s", bibcode, pdf_failure)
                    continue
                if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                    logger.info("ADS: downloaded valid %s PDF for %s", link_type, bibcode)
                    pdf_origin = {
                        "PUB_PDF": "publisher_pdf",
                        "EPRINT_PDF": "arxiv_pdf",
                        "ADS_PDF": "ads_pdf",
                    }[link_type]
                    return DownloadResult(
                        success=True,
                        content=pdf_resp.content,
                        source=self.name,
                        url=pdf_url,
                        metadata={
                            **metadata,
                            "ads_link_type": link_type,
                            "pdf_origin": pdf_origin,
                        },
                    )
        except RuntimeError as exc:
            logger.debug("ADS error for %s: %s", identifier, exc)
            return DownloadResult(success=False, source=self.name, error=str(exc))
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the ADS lookup/download and record parsing are guarded; an
            # ADS outage must not read as "Not found in ADS".
            logger.debug("ADS error for %s: %s", identifier, exc)
            return DownloadResult(
                success=False, source=self.name,
                error=f"ADS resolution failed: {type(exc).__name__}: {exc}",
            )

        detail = f": {pdf_failure}" if pdf_failure else ""
        return DownloadResult(
            success=False,
            source=self.name,
            metadata=metadata,
            error=f"ADS resolution failed: no eligible PDF link{detail}",
        )
