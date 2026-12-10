import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class OpenAlexSource(BaseSource):
    """OpenAlex Deep Location Source with IOP/AAS direct PDF fallback.

    AAS journals (RNAAS, ApJ, ApJL, AJ, PSJ, ApJS) are Gold Open Access
    since Jan 2022 (CC BY 4.0). However OpenAlex occasionally labels them
    as 'hybrid' and omits the pdf_url. We therefore construct the IOP
    direct PDF URL as a guaranteed fallback for 10.3847/10.1088 DOIs.
    """
    name = "openalex"
    priority = 20

    # IOP Science direct PDF URL pattern — works for all AAS/IOP Gold OA DOIs
    _IOP_PDF = "https://iopscience.iop.org/article/{doi}/pdf"
    # Known IOP/AAS DOI prefixes that are always Gold OA
    _IOP_PREFIXES = ("10.3847/", "10.1088/")

    def try_download(self, doi: str, **kwargs) -> DownloadResult:
        url = f"https://api.openalex.org/works/https://doi.org/{doi}"
        oa_status = "unknown"
        try:
            resp = http_get_with_retry(url, timeout=15)
            if resp.status_code != 200:
                return DownloadResult(success=False, source=self.name, error=f"OpenAlex HTTP {resp.status_code}")

            data = resp.json()
            oa_status = (data.get("open_access") or {}).get("oa_status", "unknown")
            pdf_urls = []

            for loc in (
                [data.get("best_oa_location"), data.get("primary_location")]
                + data.get("locations", [])
                + data.get("alternate_locations", [])
            ):
                if not loc:
                    continue
                if loc.get("pdf_url"):
                    pdf_urls.append(loc["pdf_url"])
                elif loc.get("landing_page_url") and ".pdf" in loc["landing_page_url"].lower():
                    pdf_urls.append(loc["landing_page_url"])

            # --- IOP/AAS Gold OA fallback -------------------------------------------
            # RNAAS / ApJ / AJ etc. are always CC BY since 2022; IOP serves PDF
            # at a predictable URL even when OpenAlex omits the pdf_url field.
            if doi and any(doi.startswith(p) for p in self._IOP_PREFIXES):
                iop_url = self._IOP_PDF.format(doi=doi)
                if iop_url not in pdf_urls:
                    pdf_urls.append(iop_url)

            failure = None
            for pdf_url in list(dict.fromkeys(pdf_urls)):
                try:
                    pdf_resp = http_get_with_retry(pdf_url, timeout=30, allow_redirects=True)
                    if pdf_resp.status_code == 200 and is_valid_pdf(pdf_resp.content):
                        logger.info("OpenAlex: downloaded valid PDF from %s", pdf_url)
                        return DownloadResult(
                            success=True, content=pdf_resp.content, source=self.name, url=pdf_url,
                            metadata={"doi": doi, "title": data.get("title", ""), "oa_status": oa_status}
                        )
                except PROVIDER_REQUEST_ERRORS as exc:
                    # One location failing must not discard the others; the last
                    # reason is reported when no location yields a PDF.
                    failure = f"{type(exc).__name__}: {exc}"
                    logger.debug("OpenAlex PDF attempt error for %s: %s", pdf_url, failure)

            detail = f": {failure}" if failure else ""
            return DownloadResult(
                success=False, source=self.name,
                error=f"No PDF URL found (oa_status: {oa_status}){detail}",
            )

        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the OpenAlex work lookup and payload parsing are guarded.
            return DownloadResult(
                success=False, source=self.name,
                error=f"OpenAlex resolution failed: {type(exc).__name__}: {exc}",
            )
