"""Recorded publication identity, author-source roles and numerical releases."""

from pathlib import Path

from vestigare.local.assets import reference_asset

_IDENTITY_FIELDS = ("title", "authors", "author", "bibcode", "doi", "arxiv_id", "arxiv_version",
                    "edition", "issuer", "document", "revision", "refereed", "version_limit")
_SOURCE_FIELDS = ("authentic_source", "main_source", "primary_source", "main_manuscript", "main_tex", "main_tex_path",
                  "source_manuscripts", "tex_files", "source_files")


def _paths(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [path for path in value if isinstance(path, str)]
    if isinstance(value, dict):
        return list(value)
    return []


def publication_context(roots, record, value):
    """Preserve recorded identity/version; identifiers are not re-verified here."""
    identity = {key: value[key] for key in _IDENTITY_FIELDS if key in value}
    title = identity.get("title")
    if isinstance(title, list) and len(title) == 1 and isinstance(title[0], str):
        identity["title"] = title[0]
    channel = value.get("channel") or value.get("extraction_channel") or value.get("retrieval_channel") or value.get("source_channel")

    def asset(path):
        # Older receipts use workspace-relative paths; publication-local basenames stay local.
        directory = None if Path(path).parts[0] in {"literature", "lectures", "scratch"} else record.parent
        return reference_asset(roots, path, directory=directory)

    originals = []
    for key in ("pdf", "pdfs", "pdf_path", "retained_pdf", "legacy_pdf"):
        originals.extend(asset(path) for path in _paths(value.get(key)))
    sources = [asset(path) for key in _SOURCE_FIELDS for path in _paths(value.get(key))]
    files = value.get("files", [])
    files = files if isinstance(files, list) else []
    source_receipt = None
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        if Path(item["path"]).suffix.lower() == ".pdf":
            originals.append(asset(item["path"]))
        url = item.get("url", "")
        if isinstance(url, str) and url.startswith(("https://arxiv.org/src/", "https://arxiv.org/e-print/")):
            source_receipt = item
    authentic = isinstance(channel, str) and "arxiv" in channel.lower() and "mineru" not in channel.lower()
    # The explicit authentic_source field is itself a retained role declaration.
    authentic = authentic or bool(value.get("authentic_source"))
    authentic = authentic or bool(source_receipt and value.get("source_files"))
    provenance = {"record": str(record), "channel": channel, "originals": originals,
                  "sources": sources, "source_url": value.get("source_url") or (source_receipt or {}).get("url"),
                  "retrieved_at": value.get("retrieval_date") or value.get("retrieved_utc") or value.get("recorded_at") or (source_receipt or {}).get("retrieved_utc"),
                  "version_limit": value.get("version_limit") or value.get("version_note")}
    release = value.get("release")
    if release or (isinstance(channel, str) and "numerical data release" in channel):
        provenance["numerical_release"] = {"release": release, "model_id": value.get("model_id"),
                                           "url": value.get("official_release_url"),
                                           "records": value.get("retrieval_records", [])}
    return {"identity": identity, "kind": "numerical_release" if "numerical_release" in provenance else "publication",
            "role": "authentic_tex" if authentic else "unclassified_text",
            "provenance": provenance, "conversion": None}, sources
