import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.identifiers.doi import normalize_doi
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class WaybackMachineSource(BaseSource):
    """Internet Archive Wayback Machine CDX API PDF Resolver."""
    name = "wayback"
    priority = 5

    _CDX_API = "https://web.archive.org/cdx/search/cdx"
    _WB_RAW  = "https://web.archive.org/web/{ts}id_/{url}"

    def _cdx_lookup(self, url):
        params = {
            "url": url,
            "output": "json",
            "filter": "statuscode:200",
            "fl": "timestamp,original",
            "limit": "5",
            "collapse": "timestamp:8",
        }
        resp = http_get_with_retry(self._CDX_API, params=params, timeout=15)
        if resp.status_code != 200:
            return None
        rows = resp.json()
        if len(rows) < 2:
            return None
        return rows[-1][0]

    def _try_url(self, original_url):
        ts = self._cdx_lookup(original_url)
        if not ts:
            return None
        raw_url = self._WB_RAW.format(ts=ts, url=original_url)
        resp = http_get_with_retry(raw_url, timeout=40, allow_redirects=True)
        if resp.status_code == 200 and is_valid_pdf(resp.content):
            logger.info("Wayback: valid PDF from %s (snapshot %s)", original_url, ts)
            return resp.content
        return None

    def try_download(self, target, **kwargs):
        doi = normalize_doi(target)
        candidates = []
        # A URL target normalizes to itself; it is not a DOI to resolve at doi.org.
        if doi and not doi.startswith("http"):
            candidates.append("https://doi.org/" + doi)
            if "10.3847" in doi or "10.1088" in doi:
                candidates.append("https://iopscience.iop.org/article/" + doi + "/pdf")
            import re as _re
            m = _re.search(r"arxiv[./:]([\d]{4}\.[\d]{4,5})", doi, _re.IGNORECASE)
            if m:
                candidates.append("https://arxiv.org/pdf/" + m.group(1) + ".pdf")
        if target.startswith("http"):
            candidates.append(target)
        failure = None
        for url in candidates:
            try:
                content = self._try_url(url)
            except PROVIDER_REQUEST_ERRORS as exc:
                # One candidate URL failing must not discard the others; the last
                # reason is reported when no snapshot yields a PDF.
                failure = f"{type(exc).__name__}: {exc}"
                logger.debug("Wayback lookup failed for %s: %s", url, failure)
                continue
            if content:
                return DownloadResult(success=True, content=content, source=self.name,
                                      url=url, metadata={"doi": doi, "snapshot_source": "wayback_cdx"})
        detail = f": {failure}" if failure else ""
        return DownloadResult(
            success=False, source=self.name,
            error=f"No valid Wayback snapshot found{detail}",
        )
