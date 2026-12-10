import json
import logging

logger = logging.getLogger(__name__)



def merge_metadata(source_meta: dict, pdf_meta: dict, crossref_meta: dict) -> dict:
    merged = {'doi': source_meta.get('doi', '')}

    for field, alt in [('title', None), ('author', 'authors'), ('year', None),
                       ('journal', None), ('publisher', None)]:
        for src in [crossref_meta, pdf_meta, source_meta]:
            val = src.get(field)
            if alt and not val:
                val = src.get(alt)
            if val and val not in ('UNKNOWN_TITLE', 'UNKNOWN_AUTHOR', 'UNKNOWN_YEAR', ''):
                merged[field] = val
                break

    if 'author' not in merged and 'authors' in crossref_meta:
        merged['author'] = crossref_meta['authors']

    for extra in ['license', 'references_count', 'source', 'download_url', 'oa_status']:
        for src in [source_meta, crossref_meta]:
            if extra in src and src[extra] is not None:
                merged[extra] = src[extra]
                break

    return merged

def save_metadata_json(filepath: str, metadata: dict) -> None:
    base = filepath.rsplit('.', 1)[0]
    meta_path = base + '.json'
    with open(meta_path, 'w', encoding='utf-8') as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)


def bind_doi(metadata: dict, pdf_meta: dict, requested) -> None:
    """Record the DOI and whether the fetched PDF itself carries it.

    The requested identifier is not evidence of the bytes: a mirror can serve
    another article. ``doi_check`` is ``pdf-metadata-match``, ``pdf-metadata-mismatch``
    (logged) or ``unverified`` when the PDF declares no DOI.
    """
    metadata["doi"] = metadata.get("doi") or requested
    metadata["requested_doi"] = requested
    pdf_doi = pdf_meta.get("pdf_doi")
    if pdf_doi:
        metadata["pdf_doi"] = pdf_doi
    if not pdf_doi or not requested:
        metadata["doi_check"] = "unverified"
    elif pdf_doi == str(requested).lower():
        metadata["doi_check"] = "pdf-metadata-match"
    else:
        metadata["doi_check"] = "pdf-metadata-mismatch"
        logger.warning("fetched PDF declares DOI %s, not the requested %s", pdf_doi, requested)
