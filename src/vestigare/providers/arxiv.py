import gzip
import io
import logging
import re
import tarfile
import urllib.parse
import zipfile
import zlib
from typing import Optional
from vestigare.providers.http import PROVIDER_REQUEST_ERRORS, http_get_with_retry
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.base import BaseSource, DownloadResult
from vestigare.identifiers.arxiv import extract_arxiv_id

logger = logging.getLogger(__name__)


_LATEX_MARKER_PATTERN = re.compile(
    rb"\\(?:documentclass|documentstyle|begin\s*\{\s*document\s*\}|input\b|include\b|usepackage\b)"
)

def _latex_source_extension(content: bytes, content_type: str) -> Optional[str]:
    """Recognize an arXiv source archive or a plain LaTeX source response."""
    if not content:
        return None
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    prefix = content[:4096].lstrip().lower()
    if (
        mime == "text/html"
        or prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))
        or content.startswith(b"%PDF-")
    ):
        return None

    if zipfile.is_zipfile(io.BytesIO(content)):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                return (
                    ".zip"
                    if any(name.lower().endswith((".tex", ".ltx")) for name in archive.namelist())
                    else None
                )
        except (OSError, zipfile.BadZipFile):
            return None

    try:
        with tarfile.open(fileobj=io.BytesIO(content), mode="r:*") as archive:
            has_tex = any(
                member.isfile() and member.name.lower().endswith((".tex", ".ltx"))
                for member in archive.getmembers()
            )
        if has_tex:
            return ".tar.gz" if content.startswith(b"\x1f\x8b") else ".tar"
    except (tarfile.TarError, OSError, EOFError):
        pass

    if content.startswith(b"\x1f\x8b"):
        try:
            uncompressed = gzip.decompress(content)
        except (OSError, EOFError, zlib.error):
            return None
        if b"\x00" not in uncompressed and _LATEX_MARKER_PATTERN.search(uncompressed[:65536]):
            return ".tex.gz"
        return None

    if b"\x00" not in content and _LATEX_MARKER_PATTERN.search(content[:65536]):
        return ".tex"
    return None

class ArxivSource(BaseSource):
    """Resolve and download arXiv PDFs or original LaTeX source archives."""
    name = "arxiv"
    priority = 3

    def try_download(self, target: str, **kwargs) -> DownloadResult:
        arxiv_id = extract_arxiv_id(target)
        if not arxiv_id:
            return DownloadResult(success=False, source=self.name, error="Not an arXiv identifier")

        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
        try:
            resp = http_get_with_retry(pdf_url, timeout=30, allow_redirects=True)
            if resp.status_code == 200 and is_valid_pdf(resp.content):
                logger.info("Arxiv: downloaded valid PDF from %s", pdf_url)
                return DownloadResult(
                    success=True, content=resp.content, source=self.name, url=pdf_url,
                    metadata={"arxiv_id": arxiv_id}
                )
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the arXiv PDF request is guarded; a valid non-PDF response
            # keeps the explicit failure below.
            return DownloadResult(
                success=False, source=self.name,
                error=f"arXiv PDF request failed for {arxiv_id}: {type(exc).__name__}: {exc}",
            )

        return DownloadResult(success=False, source=self.name, error=f"arXiv download failed for {arxiv_id}")

    def try_download_latex(self, target: str, **kwargs) -> DownloadResult:
        """Fetch the original arXiv source, retaining its archive format."""
        arxiv_id = extract_arxiv_id(target)
        if not arxiv_id:
            return DownloadResult(
                success=False,
                source=self.name,
                error="LaTeX source downloads require an arXiv identifier or URL",
            )

        source_url = "https://arxiv.org/src/" + urllib.parse.quote(arxiv_id, safe="/.")
        request_options = {
            "timeout": kwargs.get("timeout", 60),
            "allow_redirects": True,
        }
        proxy = kwargs.get("proxy")
        if proxy:
            request_options["proxies"] = {"http": proxy, "https": proxy}
        try:
            response = http_get_with_retry(source_url, **request_options)
        except PROVIDER_REQUEST_ERRORS as exc:
            # Only the source-archive request is guarded; its reason stays in the result.
            return DownloadResult(
                success=False,
                source=self.name,
                error=f"arXiv source request failed for {arxiv_id}: {type(exc).__name__}: {exc}",
            )

        if response.status_code != 200:
            return DownloadResult(
                success=False,
                source=self.name,
                error=f"arXiv source returned HTTP {response.status_code} for {arxiv_id}",
            )
        headers = getattr(response, "headers", {}) or {}
        content_type = headers.get("Content-Type", "")
        extension = _latex_source_extension(response.content, content_type)
        if not extension:
            return DownloadResult(
                success=False,
                source=self.name,
                error=f"arXiv returned no recognizable LaTeX source archive for {arxiv_id}",
            )
        return DownloadResult(
            success=True,
            content=response.content,
            source=self.name,
            url=source_url,
            metadata={
                "arxiv_id": arxiv_id,
                "content_type": content_type or None,
                "file_extension": extension,
            },
        )
