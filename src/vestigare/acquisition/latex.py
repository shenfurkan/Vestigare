from __future__ import annotations
import asyncio
import os
import json
import hashlib
from pathlib import Path
from vestigare.acquisition.resolver import PaperResolver, PaperNotFoundError
from vestigare.documents.paths import ensure_dir, sanitize_filename, ensure_unique
from vestigare.providers.ads_source import AdsSource
from vestigare.providers.arxiv import ArxivSource
from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.acquisition.metadata import save_metadata_json
from vestigare.conversion.api import MINERU_FILE_SUFFIXES, convert_pdf_to_latex
from vestigare.providers.sciverse import call_sciverse, sciverse_result_count
import vestigare.providers.ads as ads

SCIVERSE_TITLE_FIRST_PAGE = 1
SCIVERSE_TITLE_PAGE_SIZE = 50


def download_latex_source(
    arxiv_id: str,
    output_dir: str | Path = ".",
    proxy: str | None = None,
) -> str:
    """Download and retain the original arXiv LaTeX source archive.

    The returned path points to the source bytes exactly as served by arXiv;
    a JSON sidecar records the resolved arXiv ID, source URL, and archive type.
    """
    if not output_dir or output_dir == ".":
        from vestigare.config import load_config

        output_dir = load_config().get("output_dir") or "."
    result = ArxivSource().try_download_latex(arxiv_id, proxy=proxy)
    if not result.success:
        raise PaperNotFoundError(
            f"Could not download arXiv LaTeX source for {arxiv_id!r}: {result.error}"
        )

    output_dir = os.path.abspath(ensure_dir(str(output_dir)))
    safe_id = result.metadata["arxiv_id"].replace("/", "_")
    filename = sanitize_filename(f"arxiv-{safe_id}-source") + result.metadata["file_extension"]
    filepath = ensure_unique(os.path.join(output_dir, filename))
    with open(filepath, "wb") as source_file:
        source_file.write(result.content)
    save_metadata_json(
        filepath,
        {
            **result.metadata,
            "source": result.source,
            "artifact_type": "arxiv_latex_source",
            "download_url": result.url,
        },
    )
    return filepath

def _artifact_metadata_path(filepath: str | Path) -> Path:
    return Path(str(filepath).rsplit(".", 1)[0] + ".json")

def _annotate_artifact(filepath: str | Path, metadata: dict) -> None:
    metadata_path = _artifact_metadata_path(filepath)
    existing = {}
    if metadata_path.exists():
        try:
            existing = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PaperNotFoundError(
                f"Could not read artifact metadata at {metadata_path.name}"
            ) from exc
        if not isinstance(existing, dict):
            raise PaperNotFoundError("Artifact metadata must be a JSON object")
    existing.update(metadata)
    save_metadata_json(str(filepath), existing)

def _ads_metadata(target: str) -> dict:
    try:
        return AdsSource().lookup_metadata(target)
    except (RuntimeError, ValueError) as exc:
        raise PaperNotFoundError(f"NASA ADS metadata lookup failed: {exc}") from exc

def _resolve_sciverse_title(target: str) -> str:
    """Resolve a title only when Sciverse returns one exact, identified paper."""
    target = target.strip()
    if not target:
        raise PaperNotFoundError("A title is required for Sciverse paper lookup")
    try:
        response = asyncio.run(
            call_sciverse(
                "search_papers",
                collection="papers",
                title_contains=target,
                page=SCIVERSE_TITLE_FIRST_PAGE,
                page_size=SCIVERSE_TITLE_PAGE_SIZE,
                fields=["title", "doi"],
            )
        )
    except Exception as exc:
        raise PaperNotFoundError(
            "Sciverse title lookup failed; provide a DOI, arXiv identifier, or NASA ADS bibcode."
        ) from exc

    if not isinstance(response, dict) or not isinstance(response.get("results"), list):
        raise PaperNotFoundError("Sciverse returned an invalid title-search response")
    results = response["results"]
    try:
        total_count = sciverse_result_count(response.get("total_count"))
    except ValueError as exc:
        raise PaperNotFoundError("Sciverse returned an invalid title-search count") from exc
    if total_count != len(results):
        raise PaperNotFoundError(
            "Sciverse returned an incomplete title search; use an exact DOI or arXiv identifier."
        )

    def normalize_title(value):
        return " ".join(value.casefold().split())

    wanted_title = normalize_title(target)
    matches = [
        item
        for item in results
        if isinstance(item, dict)
        and isinstance(item.get("title"), str)
        and normalize_title(item["title"]) == wanted_title
    ]
    if len(matches) != 1:
        raise PaperNotFoundError(
            "Sciverse did not return exactly one matching title; provide its DOI or arXiv identifier."
        )

    match = matches[0]
    identifiers = [match.get("doi"), match.get("unique_id")]
    for identifier in identifiers:
        if not isinstance(identifier, str):
            continue
        if identifier.startswith("paper:"):
            identifier = identifier.removeprefix("paper:")
        if ads.classify_ads_identifier(identifier) or extract_arxiv_id(identifier):
            return identifier
    raise PaperNotFoundError(
        "Sciverse matched the title but returned no DOI, arXiv identifier, or ADS bibcode."
    )

def _tex_provenance(pdf_metadata: dict) -> str:
    if pdf_metadata.get("source") == "nasa_ads" and pdf_metadata.get("ads_link_type") == "PUB_PDF":
        return "publisher_pdf_mineru"
    if pdf_metadata.get("source") == "arxiv" or pdf_metadata.get("ads_link_type") == "EPRINT_PDF":
        return "arxiv_pdf_mineru"
    return "other_pdf_mineru"

def _sha256_path(filepath: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(filepath).open("rb") as source_file:
        for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def download_latex_artifact(
    target: str,
    output_dir: str | Path = ".",
    proxy: str | None = None,
    *,
    mineru_fallback: bool = False,
    prefer_refereed_pdf: bool = False,
    model_version: str = "pipeline",
    is_ocr: bool = False,
) -> str:
    """Get original arXiv TeX or opt in to hosted reconstruction of a PDF or local image."""
    if not output_dir or output_dir == ".":
        from vestigare.config import load_config

        output_dir = load_config().get("output_dir") or "."
    output_dir = ensure_dir(str(output_dir))
    if proxy:
        from vestigare.providers.http import set_proxy

        set_proxy(proxy)

    # A local target bypasses paper discovery and requires explicit upload opt-in.
    local = Path(target).expanduser()
    is_paper_id = extract_arxiv_id(target) or ads.classify_ads_identifier(target)
    if (
        local.is_file() or local.is_absolute() or target.startswith(("./", "../", "~/"))
        or (not is_paper_id and local.suffix.lower() in MINERU_FILE_SUFFIXES)
    ):
        if prefer_refereed_pdf or not mineru_fallback:
            raise ValueError("Local files require --mineru-fallback without --prefer-refereed-pdf")
        return _reconstruct_latex(
            str(local), output_dir, None, model_version=model_version, is_ocr=is_ocr,
        )

    if not is_paper_id:
        target = _resolve_sciverse_title(target)

    if prefer_refereed_pdf:
        publisher_result = AdsSource(prefer_refereed_pdf=True).try_download(target)
        ads_metadata = publisher_result.metadata or {}
        if "ads_record_found" not in ads_metadata and publisher_result.error:
            raise PaperNotFoundError(
                f"Could not verify a refereed publisher PDF through NASA ADS: {publisher_result.error}"
            )
        if publisher_result.success and ads_metadata.get("ads_link_type") == "PUB_PDF":
            resolver = PaperResolver(config={"proxy": proxy})
            pdf_path = resolver.save_result(publisher_result, target, output_dir)
            pdf_metadata = json.loads(
                _artifact_metadata_path(pdf_path).read_text(encoding="utf-8")
            )
            return _reconstruct_latex(
                pdf_path, output_dir, pdf_metadata, model_version=model_version, is_ocr=is_ocr,
            )
        if publisher_result.success:
            raise PaperNotFoundError(
                "NASA ADS did not return the requested refereed PUB_PDF artifact."
            )
    else:
        try:
            ads_metadata = _ads_metadata(target)
        except PaperNotFoundError:
            # An arXiv identifier fetches its original TeX without an ADS record.
            if extract_arxiv_id(target) is None:
                raise
            ads_metadata = {}

    arxiv_id = ads_metadata.get("arxiv_id") or extract_arxiv_id(target)

    source_error = None
    if arxiv_id:
        try:
            source_path = download_latex_source(
                arxiv_id, output_dir=output_dir, proxy=proxy
            )
            _annotate_artifact(
                source_path,
                {
                    **ads_metadata,
                    "artifact_type": "arxiv_latex_source",
                    "source_origin": "arxiv_original_tex",
                    "is_refereed": ads_metadata.get("is_refereed"),
                    "refereed_metadata_source": "NASA ADS" if ads_metadata else None,
                },
            )
            return source_path
        except PaperNotFoundError as exc:
            source_error = exc

    if not (mineru_fallback or prefer_refereed_pdf):
        if source_error:
            raise source_error
        raise PaperNotFoundError(
            "No arXiv source archive is linked to this paper; use --mineru-fallback to reconstruct LaTeX from its PDF."
        )

    resolver = PaperResolver(config={"proxy": proxy})
    pdf_path = resolver.resolve_and_save(target, output_dir=output_dir)
    pdf_metadata_path = _artifact_metadata_path(pdf_path)
    pdf_metadata = json.loads(pdf_metadata_path.read_text(encoding="utf-8"))
    if ads_metadata.get("ads_record_found"):
        pdf_metadata.update(ads_metadata)
    else:
        for key, value in ads_metadata.items():
            pdf_metadata.setdefault(key, value)
    _annotate_artifact(pdf_path, pdf_metadata)
    return _reconstruct_latex(
        pdf_path, output_dir, pdf_metadata, model_version=model_version, is_ocr=is_ocr,
    )

def _reconstruct_latex(
    input_path: str,
    output_dir: str,
    pdf_metadata: dict | None,
    *,
    model_version: str,
    is_ocr: bool,
) -> str:
    result = convert_pdf_to_latex(
        input_path, output_dir=output_dir, model_version=model_version, is_ocr=is_ocr,
    )
    tex_path = Path(result["tex_path"])
    provenance = (
        {
            "source_origin": _tex_provenance(pdf_metadata),
            "is_refereed": pdf_metadata.get("is_refereed"),
            "refereed_metadata_source": "NASA ADS",
            "ads_record_found": pdf_metadata.get("ads_record_found"),
            "ads_lookup_status": pdf_metadata.get("ads_lookup_status"),
            "property": pdf_metadata.get("property", []),
            "esources": pdf_metadata.get("esources", []),
            "bibcode": pdf_metadata.get("bibcode"),
            "doi": pdf_metadata.get("doi"),
            "arxiv_id": pdf_metadata.get("arxiv_id"),
            "pdf_source": pdf_metadata.get("source"),
            "pdf_download_url": pdf_metadata.get("download_url"),
            "ads_link_type": pdf_metadata.get("ads_link_type"),
            "input_pdf_sha256": _sha256_path(input_path),
        }
        if pdf_metadata is not None
        else {"source_origin": "local_file_mineru", "input_file": Path(input_path).name}
    )
    _annotate_artifact(
        tex_path,
        {
            **provenance,
            "artifact_type": "reconstructed_latex",
            "source": "mineru-converted",
            "mineru": {
                **{
                    key: result[key]
                    for key in (
                        "batch_id", "api_url", "service_version", "model_version",
                        "is_ocr", "enable_formula", "enable_table", "extra_formats",
                    )
                },
                "assets_dir": "images",
                "asset_count": result["asset_count"],
                "bundle": "mineru-output.zip",
            },
            "conversion_note": (
                "Reconstructed by MinerU; this is not the author's original TeX source."
            ),
        },
    )
    return str(tex_path)
