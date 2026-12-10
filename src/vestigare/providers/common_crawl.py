import logging
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.identifiers.doi import normalize_doi
from vestigare.providers.base import BaseSource, DownloadResult


logger = logging.getLogger(__name__)


class CommonCrawlSource(BaseSource):
    """Common Crawl CDX + S3 Byte-Range PDF Resolver."""
    name = "commoncrawl"
    priority = 6

    _CDX_INDEX_URL = "https://index.commoncrawl.org/collinfo.json"
    _CDX_API_TMPL  = "https://index.commoncrawl.org/{index}-index"
    _S3_BASE       = "https://data.commoncrawl.org/"
    _latest_index  = None
    _latest_index_at = 0.0
    # A new crawl is published roughly monthly; a long process re-reads the list daily.
    _INDEX_TTL_SECONDS = 86400.0

    def _get_latest_index(self):
        import time as _time
        if (CommonCrawlSource._latest_index
                and _time.monotonic() - CommonCrawlSource._latest_index_at < self._INDEX_TTL_SECONDS):
            return CommonCrawlSource._latest_index
        resp = http_get_with_retry(self._CDX_INDEX_URL, timeout=10)
        if resp.status_code == 200:
            colls = resp.json()
            api_url = colls[0]["cdx-api"]
            idx_id = api_url.rstrip("/").split("/")[-1]
            CommonCrawlSource._latest_index = idx_id.replace("-index", "")
            CommonCrawlSource._latest_index_at = _time.monotonic()
            return CommonCrawlSource._latest_index
        return None

    def _cdx_lookup(self, url, index):
        import json as _json
        api_url = self._CDX_API_TMPL.format(index=index)
        params = {
            "url": url,
            "output": "json",
            "filter": "status:200",
            "fl": "filename,offset,length,mime",
            "limit": "3",
        }
        resp = http_get_with_retry(api_url, params=params, timeout=15)
        if resp.status_code != 200:
            return None
        lines = [ln.strip() for ln in resp.text.strip().splitlines() if ln.strip()]
        bad_lines = 0
        record = None
        for line in lines:
            try:
                parsed = _json.loads(line)
                mime = parsed.get("mime", "").lower()
                if mime in ("application/pdf", "application/x-pdf"):
                    record = parsed
                    break
            except (ValueError, TypeError):
                # A malformed CDX line is a damaged record, not a failed lookup;
                # count it so the loss stays visible in the debug log.
                bad_lines += 1
                continue
        if record is None and lines:
            try:
                record = _json.loads(lines[0])
            except (ValueError, TypeError):
                bad_lines += 1
        if bad_lines:
            logger.debug(
                "CommonCrawl CDX: skipped %d unparseable record lines", bad_lines
            )
        return record

    def _fetch_warc_record(self, filename, offset, length):
        s3_url = self._S3_BASE + filename
        byte_end = offset + length - 1
        headers = {"Range": "bytes={}-{}".format(offset, byte_end)}
        resp = http_get_with_retry(s3_url, headers=headers, timeout=40)
        if resp.status_code in (200, 206):
            raw = resp.content
            sep = b"\r\n\r\n"
            pos = raw.find(sep)
            if pos != -1:
                pos = raw.find(sep, pos + 4)
                if pos != -1:
                    body = raw[pos + 4:]
                    return body or raw
            return raw
        return None

    def try_download(self, target, **kwargs):
        import re as _re
        doi = normalize_doi(target)
        try:
            index = self._get_latest_index()
        except PROVIDER_REQUEST_ERRORS as exc:
            # The collection listing is the first external request; a failure
            # here must carry its reason instead of a generic missing index.
            return DownloadResult(
                success=False, source=self.name,
                error=f"Could not determine CC index: {type(exc).__name__}: {exc}",
            )
        if not index:
            return DownloadResult(success=False, source=self.name, error="Could not determine CC index")
        candidates = []
        # A URL target normalizes to itself; it is not a DOI to resolve at doi.org.
        if doi and not doi.startswith("http"):
            candidates.append("https://doi.org/" + doi)
            if "10.3847" in doi or "10.1088" in doi:
                candidates.append("https://iopscience.iop.org/article/" + doi + "/pdf")
            m = _re.search(r"arxiv[./:]([\d]{4}\.[\d]{4,5})", doi, _re.IGNORECASE)
            if m:
                candidates.append("https://arxiv.org/pdf/" + m.group(1) + ".pdf")
        if target.startswith("http"):
            candidates.append(target)
        failure = None
        for url in candidates:
            try:
                record = self._cdx_lookup(url, index)
            except PROVIDER_REQUEST_ERRORS as exc:
                # One URL's lookup failing must not discard the other candidates;
                # the last reason is reported when none yields a PDF.
                failure = f"{type(exc).__name__}: {exc}"
                logger.debug("CommonCrawl CDX lookup failed for %s: %s", url, failure)
                continue
            if not record:
                continue
            try:
                offset = int(record["offset"])
                length = int(record["length"])
                filename = record["filename"]
            except (KeyError, ValueError):
                continue
            try:
                content = self._fetch_warc_record(filename, offset, length)
            except PROVIDER_REQUEST_ERRORS as exc:
                failure = f"{type(exc).__name__}: {exc}"
                logger.debug("CommonCrawl WARC fetch failed for %s: %s", filename, failure)
                continue
            if content and is_valid_pdf(content):
                logger.info("CommonCrawl: valid PDF via WARC byte-range for %s", url)
                return DownloadResult(success=True, content=content, source=self.name,
                                      url=url, metadata={"doi": doi, "warc": filename,
                                                         "snapshot_source": "commoncrawl_cdx"})
        detail = f": {failure}" if failure else ""
        return DownloadResult(
            success=False, source=self.name,
            error=f"No Common Crawl record found{detail}",
        )
