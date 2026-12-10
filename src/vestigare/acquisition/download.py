from __future__ import annotations
import os
import urllib.parse
import logging
from typing import Optional

import requests

from vestigare.acquisition.resolver import PaperResolver, PaperNotFoundError
from vestigare.identifiers.doi import normalize_doi, DOI_PATTERN
from vestigare.documents.paths import ensure_dir, sanitize_filename, ensure_unique
from vestigare.providers.scholar.api import GoogleScholarSource
from vestigare.identifiers.arxiv import extract_arxiv_id
from vestigare.providers.http import http_get
from vestigare.documents.pdf import is_valid_pdf
from vestigare.providers.headers import get_default_headers
from vestigare.documents.metadata import extract_pdf_metadata
from vestigare.providers.crossref_metadata import get_crossref_metadata
from vestigare.acquisition.metadata import bind_doi, merge_metadata, save_metadata_json
import vestigare.providers.ads as ads


logger = logging.getLogger(__name__)


def find_existing_paper(target: str, papers_dir: str) -> Optional[str]:
    """Search papers directory for an existing paper by DOI or URL."""
    if not os.path.exists(papers_dir):
        return None

    # Check if the target is a DOI (either direct or inside a URL)
    doi_target = normalize_doi(target)
    ads_identifier = ads.classify_ads_identifier(target)
    bibcode_target = ads_identifier[1] if ads_identifier and ads_identifier[0] == "bibcode" else None
    
    # Also check if target is a URL
    parsed = urllib.parse.urlparse(target)
    is_url = bool(parsed.scheme and parsed.netloc)
    clean_target_url = target.split("?")[0].split("#")[0].rstrip("/") if is_url else ""

    for filename in os.listdir(papers_dir):
        if filename.endswith(".json"):
            json_path = os.path.join(papers_dir, filename)
            pdf_path = os.path.join(papers_dir, filename.replace(".json", ".pdf"))
            if os.path.exists(pdf_path):
                try:
                    import json
                    with open(json_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    
                    # 1. Compare normalized DOIs
                    raw_meta_doi = meta.get("doi")
                    meta_doi = normalize_doi(raw_meta_doi) if isinstance(raw_meta_doi, str) else ""
                    if meta_doi and doi_target and meta_doi == doi_target:
                        logger.info("Found existing paper by DOI in library: %s", pdf_path)
                        return pdf_path

                    if bibcode_target and meta.get("bibcode") == bibcode_target:
                        logger.info("Found existing paper by ADS bibcode in library: %s", pdf_path)
                        return pdf_path

                    # 2. Compare URLs
                    meta_url = meta.get("url")
                    meta_download_url = meta.get("download_url")
                    
                    if clean_target_url:
                        for url_val in (meta_url, meta_download_url):
                            if isinstance(url_val, str) and url_val:
                                clean_val = url_val.split("?")[0].split("#")[0].rstrip("/")
                                if clean_val == clean_target_url:
                                    logger.info("Found existing paper by URL in library: %s", pdf_path)
                                    return pdf_path
                except (OSError, ValueError, TypeError, AttributeError) as e:
                    # A damaged sidecar is skipped, not allowed to hide the rest
                    # of the library scan; the file and reason stay in the log.
                    logger.warning("Ignoring unreadable metadata file %s: %s: %s",
                                   json_path, type(e).__name__, e)
                    continue

    return None

def classify_target(target: str) -> str:
    """Classify target into arXiv, ADS bibcode, DOI, URL, or search query."""
    target_clean = target.strip()
    if extract_arxiv_id(target_clean):
        return "arxiv"
    ads_identifier = ads.classify_ads_identifier(target_clean)
    if ads_identifier and ads_identifier[0] == "bibcode":
        return "bibcode"
    parsed = urllib.parse.urlparse(target_clean)
    if bool(parsed.scheme and parsed.netloc):
        return "url"
    norm = normalize_doi(target_clean)
    if bool(DOI_PATTERN.match(target_clean) or (norm and DOI_PATTERN.match(norm))):
        return "doi"
    return "search"

def download(target: str, output_dir: str = ".", proxy: str = None, email: str = None, config: dict = None) -> str:
    """Download an academic paper by DOI, URL, or search query.

    Args:
        target: DOI, URL (direct PDF or landing page), or search query.
        output_dir: Directory where the PDF and metadata JSON will be saved.
        proxy: Proxy URL (e.g. socks5://127.0.0.1:9050)
        email: Email for politeness (Crossref, OpenAlex, etc.)
        config: Additional configuration options for PaperResolver.

    Returns:
        The file path to the saved PDF.

    Raises:
        PaperNotFoundError: If no paper is found or download fails.
    """
    if not output_dir or output_dir == ".":
        from vestigare.config import load_config
        output_dir = load_config().get("output_dir") or "."
    output_dir = ensure_dir(output_dir)
    config = config or {}
    if proxy:
        config["proxy"] = proxy
    if email:
        config["email"] = email

    # 1. Fast library lookup first
    existing = find_existing_paper(target, output_dir)
    if existing and not config.get("prefer_refereed_pdf"):
        return existing

    kind = classify_target(target)

    # 2. DOI/arXiv -> directly to PaperResolver
    if kind in ("doi", "arxiv", "bibcode"):
        norm_doi = normalize_doi(target) or target
        logger.info("Target detected as %s: %s", kind, norm_doi)
        resolver = PaperResolver(config=config)
        return resolver.resolve_and_save(norm_doi, output_dir=output_dir)

    # 3. URL -> try direct download, fallback to extracted DOI via resolver
    if kind == "url":
        logger.info("Target detected as URL: %s", target)
        source = GoogleScholarSource(proxy=proxy)
        content = None
        download_url = target
        download_failure = None

        if target.lower().endswith(".pdf"):
            logger.debug("Direct PDF download initiated for %s", target)
            try:
                r = http_get(target, headers=get_default_headers(), timeout=60)
                if r.status_code == 200 and is_valid_pdf(r.content):
                    content = r.content
            except requests.RequestException as e:
                # The direct URL is one route; a DOI extracted below can still
                # resolve it through the provider chain.
                download_failure = f"{type(e).__name__}: {e}"
                logger.debug("Direct URL download failed: %s", download_failure)
        else:
            logger.debug("Resolving landing page URL for %s", target)
            resolved = source._resolve_landing_page(target)
            if resolved:
                logger.debug("Resolved landing page to PDF URL: %s", resolved)
                download_url = resolved
                try:
                    r = http_get(resolved, headers=get_default_headers(), timeout=60)
                    if r.status_code == 200 and is_valid_pdf(r.content):
                        content = r.content
                except requests.RequestException as e:
                    download_failure = f"{type(e).__name__}: {e}"
                    logger.debug("Resolved PDF download failed: %s", download_failure)

        if content:
            pdf_meta = extract_pdf_metadata(content)
            doi = pdf_meta.get("doi") or ""
            crossref_meta = {}
            if doi:
                try:
                    crossref_meta = get_crossref_metadata(doi, email)
                except (requests.RequestException, ValueError, TypeError):
                    # Crossref metadata is an optional enrichment; the PDF and
                    # its own extracted metadata are already in hand.
                    logger.warning("Crossref metadata unavailable for %s", doi)

            metadata = merge_metadata(
                {"title": pdf_meta.get("title", "unknown_paper"), "url": target},
                pdf_meta,
                crossref_meta
            )
            bind_doi(metadata, pdf_meta, doi)
            metadata["source"] = "direct_url"
            metadata["download_url"] = download_url

            title = metadata.get("title", "unknown_paper")
            filename = sanitize_filename(title, doi or None) + ".pdf"
            filepath = ensure_unique(os.path.join(output_dir, filename))

            with open(filepath, "wb") as f:
                f.write(content)
            save_metadata_json(filepath, metadata)
            return filepath

        # Fallback: Extract DOI from URL if direct downloading failed
        decoded_target = urllib.parse.unquote(target)
        match = DOI_PATTERN.search(decoded_target)
        if match:
            extracted_doi = match.group(1).rstrip(".,;)]?!")
            logger.info("Fallback: Extracted DOI from URL, delegating to resolver: %s", extracted_doi)
            resolver = PaperResolver(config=config)
            return resolver.resolve_and_save(extracted_doi, output_dir=output_dir)

        detail = f": {download_failure}" if download_failure else ""
        raise PaperNotFoundError(f"Could not download paper from URL: {target}{detail}")

    # 3. Check if it's a DOI
    norm_doi = normalize_doi(target)
    is_doi = bool(DOI_PATTERN.match(target) or DOI_PATTERN.match(norm_doi))

    if is_doi:
        logger.info("Target detected as DOI: %s", norm_doi)
        resolver_config = {
            "proxy": proxy,
            "email": email,
            **(config or {})
        }
        resolver = PaperResolver(config=resolver_config)
        return resolver.resolve_and_save(norm_doi, output_dir=output_dir)

    # 4. Otherwise, treat it as a search query
    logger.info("Target treated as search query: %r", target)
    source = GoogleScholarSource(proxy=proxy)
    try:
        results = source.search(target, limit=5)
    except RuntimeError as exc:
        # A blocked or broken search is a download failure, not an empty result.
        raise PaperNotFoundError(
            f"Google Scholar search failed for query: {target}: {exc}"
        ) from exc
    if not results:
        raise PaperNotFoundError(f"No results found on Google Scholar for query: {target}")

    # Pick the best match
    best_match = None
    for art in results:
        if art.pdf_url:
            best_match = art
            break
    if not best_match:
        for art in results:
            if art.doi:
                best_match = art
                break
    if not best_match:
        best_match = results[0]

    logger.info("Selected best match from search results: %r", best_match.title)

    # Try downloading the selected best match
    content = None
    download_url = None
    download_failure = None

    if best_match.pdf_url:
        logger.debug("Direct PDF download from search result: %s", best_match.pdf_url)
        try:
            r = http_get(best_match.pdf_url, headers=get_default_headers(), timeout=60)
            if r.status_code == 200 and is_valid_pdf(r.content):
                content = r.content
                download_url = best_match.pdf_url
        except requests.RequestException as e:
            # The landing-page route below is a second chance; keep the reason.
            download_failure = f"{type(e).__name__}: {e}"
            logger.debug("Direct download of search result PDF failed: %s", download_failure)

    if not content and best_match.url:
        logger.debug("Resolving landing page from search result: %s", best_match.url)
        try:
            resolved = source._resolve_landing_page(best_match.url)
            if resolved:
                logger.debug("Resolved landing page to PDF URL: %s", resolved)
                r = http_get(resolved, headers=get_default_headers(), timeout=60)
                if r.status_code == 200 and is_valid_pdf(r.content):
                    content = r.content
                    download_url = resolved
        except requests.RequestException as e:
            download_failure = f"{type(e).__name__}: {e}"
            logger.debug("Download of resolved landing page failed: %s", download_failure)

    if content:
        crossref_meta = {}
        if best_match.doi:
            try:
                crossref_meta = get_crossref_metadata(best_match.doi, email)
            except (requests.RequestException, ValueError, TypeError):
                # Optional enrichment; the search result and PDF metadata remain.
                logger.warning("Crossref metadata unavailable for %s", best_match.doi)
        pdf_meta = extract_pdf_metadata(content)
        metadata = merge_metadata(
            best_match.to_dict(),
            pdf_meta,
            crossref_meta
        )
        bind_doi(metadata, pdf_meta, best_match.doi)
        metadata["source"] = "google_scholar"
        metadata["download_url"] = download_url

        title = metadata.get("title", "unknown_paper")
        filename = sanitize_filename(title, best_match.doi or None) + ".pdf"
        filepath = ensure_unique(os.path.join(output_dir, filename))

        with open(filepath, "wb") as f:
            f.write(content)
        save_metadata_json(filepath, metadata)
        return filepath

    if best_match.doi:
        logger.info("Direct search result download failed. Falling back to multi-source resolver for DOI: %s", best_match.doi)
        resolver_config = {
            "proxy": proxy,
            "email": email,
            **(config or {})
        }
        resolver = PaperResolver(config=resolver_config)
        return resolver.resolve_and_save(best_match.doi, output_dir=output_dir)

    detail = f": {download_failure}" if download_failure else ""
    raise PaperNotFoundError(
        f"Could not download best match paper '{best_match.title}' for query: {target}{detail}"
    )
