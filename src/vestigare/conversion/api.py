"""LaTeX reconstruction through the MinerU Hosted API v4."""

from __future__ import annotations

from collections.abc import Sequence
import io
import ipaddress
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import time
from urllib.parse import urlsplit
import zipfile
import zlib

from dotenv import load_dotenv
from requests import RequestException, Response, Session
from requests.utils import get_environ_proxies

from vestigare.documents.paths import ensure_unique, sanitize_filename
from vestigare.config import DEFAULT_DOTENV_PATH as _PACKAGE_DOTENV_PATH
from vestigare.providers.http import http_session

MINERU_DEFAULT_API_URL = "https://mineru.net/api"
MINERU_DEFAULT_DOTENV_PATH = _PACKAGE_DOTENV_PATH
MINERU_CONNECT_TIMEOUT_SECONDS = 10
MINERU_REQUEST_TIMEOUT_SECONDS = 60
MINERU_TRANSFER_TIMEOUT_SECONDS = 300
MINERU_POLL_INTERVAL_SECONDS = 3
MINERU_MAX_POLLS = 100
MINERU_FILE_SUFFIXES = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".jp2", ".webp", ".gif", ".bmp"})
MINERU_PENDING_STATES = ("waiting-file", "pending", "running", "converting")


class MinerUAPIError(RuntimeError):
    """A remote MinerU request failed or returned an invalid result."""


def get_mineru_api_key(dotenv_path: Path | None = None) -> str:
    """Resolve the configured MinerU key without exposing it to logs or files."""
    key = os.environ.get("MINERU_API_TOKEN") or os.environ.get("MINERU_API_KEY")
    if not key:
        load_dotenv(
            dotenv_path=dotenv_path or MINERU_DEFAULT_DOTENV_PATH,
            override=False,
        )
        key = os.environ.get("MINERU_API_TOKEN") or os.environ.get("MINERU_API_KEY")
    if not key or not key.strip():
        raise RuntimeError(
            "MinerU remote conversion requires MINERU_API_TOKEN or MINERU_API_KEY"
        )
    return key.strip()


def _origin(url: str) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise MinerUAPIError("MinerU requires a valid HTTP(S) URL") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "#" in url
        or "\\" in url
        or any(char.isspace() or ord(char) < 32 for char in url)
    ):
        raise MinerUAPIError("MinerU requires a valid HTTP(S) URL without credentials or a fragment")
    return (
        parsed.scheme,
        parsed.hostname,
        port if port is not None else (443 if parsed.scheme == "https" else 80),
    )


def _request(
    session: Session, method: str, url: str, stage: str, *, transfer: bool = False, **kwargs,
) -> Response:
    # Keep proxy support, but never let ambient netrc, cookies or redirects move credentials.
    session.cookies.clear()
    try:
        response = session.request(
            method,
            url,
            timeout=(
                MINERU_CONNECT_TIMEOUT_SECONDS,
                MINERU_TRANSFER_TIMEOUT_SECONDS if transfer else MINERU_REQUEST_TIMEOUT_SECONDS,
            ),
            allow_redirects=False,
            proxies=get_environ_proxies(url) if urlsplit(url).scheme == "https" else {},
            verify=True,
            **kwargs,
        )
    except (RequestException, OSError) as exc:
        raise MinerUAPIError(f"MinerU {stage} request failed ({type(exc).__name__})") from None
    if not 200 <= response.status_code < 300:
        raise MinerUAPIError(f"MinerU {stage} request failed with HTTP {response.status_code}")
    return response


def _response_data(response: Response, stage: str) -> dict:
    try:
        payload = response.json()
    except ValueError:
        raise MinerUAPIError(f"MinerU {stage} returned invalid JSON") from None
    if not isinstance(payload, dict):
        raise MinerUAPIError(f"MinerU {stage} returned an invalid response")
    code = payload.get("code")
    if type(code) is not int:
        raise MinerUAPIError(f"MinerU {stage} omitted a valid response code")
    if code != 0:
        raise MinerUAPIError(f"MinerU {stage} failed with API code {code}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise MinerUAPIError(f"MinerU {stage} omitted its response data")
    return data


def _transfer_url(url: object, base_url: str) -> str:
    if not isinstance(url, str) or not url:
        raise MinerUAPIError("MinerU omitted a required transfer URL")
    origin = _origin(url)
    if origin[0] != "https" and origin != _origin(base_url):
        raise MinerUAPIError("MinerU transfers require HTTPS or the configured loopback origin")
    return url


def _wait_for_zip(session: Session, endpoint: str, headers: dict, batch_id: str, filename: str) -> str:
    for poll in range(MINERU_MAX_POLLS):
        if poll:
            time.sleep(MINERU_POLL_INTERVAL_SECONDS)
        data = _response_data(
            _request(
                session, "GET", f"{endpoint}/extract-results/batch/{batch_id}", "batch polling",
                headers=headers,
            ),
            "batch polling",
        )
        results = data.get("extract_result")
        if data.get("batch_id") != batch_id or not isinstance(results, list):
            raise MinerUAPIError("MinerU returned invalid results for the requested batch")
        if not results:
            continue
        result = results[0]
        if len(results) != 1 or not isinstance(result, dict) or result.get("file_name") != filename:
            raise MinerUAPIError("MinerU batch result did not match the uploaded file")
        state = result.get("state")
        if state == "done":
            zip_url = result.get("full_zip_url")
            if not isinstance(zip_url, str) or not zip_url:
                raise MinerUAPIError("MinerU completed batch omitted its full_zip_url")
            return zip_url
        if state == "failed":
            raise MinerUAPIError("MinerU batch extraction failed")
        if state not in MINERU_PENDING_STATES:
            raise MinerUAPIError("MinerU batch returned an unsupported state")
    raise MinerUAPIError("MinerU batch exceeded the polling limit")


def _extract_latex(zip_bytes: bytes, output_dir: Path, safe_stem: str) -> int:
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            files: dict[PurePosixPath, zipfile.ZipInfo] = {}
            for member in archive.infolist():
                relative = PurePosixPath(member.filename)
                if (
                    relative.is_absolute()
                    or ".." in relative.parts
                    or "\\" in member.orig_filename
                    or "\0" in member.orig_filename
                    or any(":" in part or part.endswith((" ", ".")) for part in relative.parts)
                ):
                    raise MinerUAPIError("MinerU ZIP contains an unsafe path")
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise MinerUAPIError("MinerU ZIP contains a symbolic link")
                if not member.is_dir():
                    if relative in files:
                        raise MinerUAPIError("MinerU ZIP contains a duplicate file path")
                    files[relative] = member

            candidates = [path for path in files if path.suffix.lower() == ".tex"]
            if not candidates:
                raise MinerUAPIError("MinerU ZIP did not contain a .tex artifact")
            for name in ("full.tex", f"{safe_stem}.tex"):
                matches = [path for path in candidates if path.name == name]
                if matches:
                    candidates = matches
                    break
            if len(candidates) != 1:
                raise MinerUAPIError("MinerU ZIP contains ambiguous .tex artifacts")
            source = candidates[0]
            latex_bytes = archive.read(files[source])
            if not latex_bytes.decode("utf-8-sig").strip():
                raise MinerUAPIError("MinerU returned an empty .tex artifact")

            (output_dir / f"{safe_stem}.tex").write_bytes(latex_bytes)
            images = source.parent / "images"
            if not any(images in path.parents for path in files):
                images = PurePosixPath("images")
            assets_dir = output_dir / "images"
            assets_dir.mkdir()
            count = 0
            for path, member in files.items():
                if images not in path.parents:
                    continue
                destination = assets_dir / path.relative_to(images)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source_file, destination.open("xb") as target:
                    shutil.copyfileobj(source_file, target)
                count += 1
            return count
    except UnicodeDecodeError:
        raise MinerUAPIError("MinerU .tex artifact is not UTF-8 text") from None
    except MinerUAPIError:
        raise
    except (FileExistsError, NotADirectoryError, IsADirectoryError):
        raise MinerUAPIError("MinerU ZIP contains conflicting output paths") from None
    except (zipfile.BadZipFile, zlib.error, RuntimeError):
        raise MinerUAPIError("MinerU ZIP output is invalid or unreadable") from None


def convert_pdf_to_latex(
    pdf_path: str | Path,
    *,
    output_dir: str | Path,
    api_key: str | None = None,
    api_url: str | None = None,
    dotenv_path: Path | None = None,
    model_version: str = "pipeline",
    is_ocr: bool = False,
    enable_formula: bool = True,
    enable_table: bool = True,
    extra_formats: Sequence[str] = ("latex",),
) -> dict:
    """Upload one local PDF or supported image and retain its UTF-8 TeX, images and ZIP.

    The V4 ``extra_formats`` must include ``latex``; additional formats remain in
    the raw ZIP. Missing or unreadable TeX raises ``MinerUAPIError`` without
    publishing an output directory.
    """
    input_path = Path(pdf_path)
    if not input_path.is_file() or input_path.suffix.lower() not in MINERU_FILE_SUFFIXES:
        raise ValueError("MinerU conversion requires an existing PDF or supported image file")
    if model_version not in ("vlm", "pipeline"):
        raise ValueError("MinerU model_version must be 'vlm' or 'pipeline'")
    if not all(isinstance(flag, bool) for flag in (is_ocr, enable_formula, enable_table)):
        raise ValueError("MinerU OCR, formula and table options must be boolean")
    formats = list(extra_formats)
    if "latex" not in formats or any(fmt not in ("latex", "docx", "html") for fmt in formats):
        raise ValueError("MinerU extra_formats must include 'latex' and may add 'docx' or 'html'")

    key = (api_key or "").strip() or get_mineru_api_key(dotenv_path)
    base_url = (api_url or os.environ.get("MINERU_API_URL") or MINERU_DEFAULT_API_URL).rstrip("/")
    scheme, hostname, _ = _origin(base_url)
    if scheme != "https":
        try:
            is_loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            is_loopback = hostname.lower() == "localhost"
        if not is_loopback:
            raise ValueError("MinerU API keys may only be sent over HTTPS or loopback HTTP")
    base_parts = urlsplit(base_url)
    if "?" in base_url:
        raise ValueError("MINERU_API_URL must not contain a query")
    if not base_parts.path:
        base_url += "/api"
    endpoint = f"{base_url.removesuffix('/v4')}/v4"
    headers = {"Authorization": f"Bearer {key}"}

    with http_session() as session:
        session.trust_env = False
        batch = _response_data(
            _request(
                session, "POST", f"{endpoint}/file-urls/batch", "batch creation",
                headers=headers,
                json={
                    "files": [{"name": input_path.name, "is_ocr": is_ocr}],
                    "model_version": model_version,
                    "enable_formula": enable_formula,
                    "enable_table": enable_table,
                    "extra_formats": formats,
                },
            ),
            "batch creation",
        )
        batch_id = batch.get("batch_id")
        if not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", batch_id):
            raise MinerUAPIError("MinerU batch creation omitted a valid batch ID")
        urls = batch.get("file_urls")
        if not isinstance(urls, list) or len(urls) != 1:
            raise MinerUAPIError("MinerU batch creation did not return one upload URL")
        upload_url = _transfer_url(urls[0], base_url)
        with input_path.open("rb") as source_file:
            _request(session, "PUT", upload_url, "OSS upload", transfer=True, data=source_file)
        zip_url = _wait_for_zip(session, endpoint, headers, batch_id, input_path.name)
        zip_bytes = _request(
            session, "GET", _transfer_url(zip_url, base_url), "ZIP download", transfer=True,
        ).content

    output_parent = Path(output_dir)
    output_parent.mkdir(parents=True, exist_ok=True)
    safe_stem = sanitize_filename(input_path.stem)
    output_root = Path(
        ensure_unique(str(output_parent / f"{safe_stem}.mineru"), reserve=False)
    )
    with tempfile.TemporaryDirectory(prefix=".mineru-", dir=output_parent) as staging:
        staging_root = Path(staging)
        asset_count = _extract_latex(zip_bytes, staging_root, safe_stem)
        (staging_root / "mineru-output.zip").write_bytes(zip_bytes)
        staging_root.replace(output_root)
    tex_path = output_root / f"{safe_stem}.tex"
    zip_path = output_root / "mineru-output.zip"
    return {
        "tex_path": str(tex_path),
        "assets_dir": str(output_root / "images"),
        "asset_count": asset_count,
        "zip_path": str(zip_path),
        "batch_id": batch_id,
        "api_url": base_url,
        "service_version": "v4",
        "model_version": model_version,
        "is_ocr": is_ocr,
        "enable_formula": enable_formula,
        "enable_table": enable_table,
        "extra_formats": formats,
    }


__all__ = [
    "MINERU_DEFAULT_API_URL",
    "MinerUAPIError",
    "convert_pdf_to_latex",
    "get_mineru_api_key",
]
