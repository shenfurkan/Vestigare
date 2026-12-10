"""Adapters for retained MinerU job and earlier book-ingestion records."""

from vestigare.local.assets import reference_asset


def _interval(value, record):
    if not (isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)
            and 1 <= value[0] <= value[1]):
        raise ValueError(f"Invalid conversion PDF-page interval: {record}")
    return value


def _coverage(parts):
    expected, issues = 1, []
    for part in parts:
        pages = part["pdf_pages"]
        if pages[0] != expected:
            issues.append({"expected_start": expected, "recorded_start": pages[0],
                           "status": "gap" if pages[0] > expected else "overlap_or_out_of_order"})
        expected = pages[1] + 1
    return issues


def job_contexts(roots, record, job):
    """Bind known converted outputs, not arbitrary notes beside a conversion job."""
    sources = job.get("sources", [job["source"]] if "source" in job else [])
    if not isinstance(sources, list) or not isinstance(job.get("parts", []), list):
        raise ValueError(f"Malformed conversion job: {record}")
    parts = []
    for item in job.get("parts", []):
        if not isinstance(item, dict) or not isinstance(item.get("file"), str):
            raise ValueError(f"Malformed conversion part: {record}")
        pdf = record.parent / item["file"]
        parts.append({"pdf": reference_asset(roots, str(pdf)),
                      "pdf_pages": _interval(item.get("pdf_pages"), record),
                      "text": reference_asset(roots, str(pdf.with_suffix("") / "full.md"))})
    conversion = {"record": str(record), "service": job.get("service"), "date": job.get("date"),
                  "originals": [reference_asset(roots, source) for source in sources], "parts": parts,
                  "coverage_issues": _coverage(parts), "exact_pdf_page": None,
                  "original_part_mapping": "not inferred from PDF basenames"}
    context = {"identity": job.get("identity", {}), "role": "converted_markdown", "conversion": conversion}
    paths = [part["text"]["path"] for part in parts]
    paths.append(str(record.parent / "merged/full.md"))
    return [(path, context) for path in paths]


def ingestion_contexts(roots, record, manifest):
    books = manifest.get("books")
    if not isinstance(books, dict):
        raise ValueError(f"Book ingestion manifest has no book mapping: {record}")
    contexts, references = [], []
    for book in books.values():
        if not isinstance(book, dict) or not isinstance(book.get("chunks"), list):
            raise ValueError(f"Malformed book ingestion entry: {record}")
        parts = []
        for chunk in book["chunks"]:
            output = chunk.get("output") or {}
            if not isinstance(output, dict):
                raise ValueError(f"Malformed retained conversion output: {record}")
            pages = _interval([chunk.get("page_start"), chunk.get("page_end")], record)
            part = {"pdf": reference_asset(roots, chunk["file"]), "pdf_pages": pages,
                    "text": reference_asset(roots, output["tex_path"]) if output.get("tex_path") else None,
                    "job_id": output.get("job_id"), "status": chunk.get("status"),
                    "service": output.get("api_url"), "service_version": output.get("service_version"),
                    "bundle": reference_asset(roots, output["zip_path"]) if output.get("zip_path") else None,
                    "figures": reference_asset(roots, output["assets_dir"]) if output.get("assets_dir") else None}
            parts.append(part)
        conversion = {"record": str(record), "service": manifest.get("channel"),
                      "date": manifest.get("updated_utc"), "originals": [reference_asset(roots, book["source"])],
                      "parts": parts, "coverage_issues": _coverage(parts), "exact_pdf_page": None,
                      "original_part_mapping": "recorded single-original PDF page ranges"}
        context = {"identity": book.get("identity", {}), "role": "reconstructed_tex", "conversion": conversion}
        references.append(context)
        for part in parts:
            if part["text"]:
                contexts.append((part["text"]["path"], context))
    return contexts, references


def document_conversion(path, conversion):
    """Annotate this derivative without mutating shared authoritative projections."""
    if conversion is None:
        return None
    parts = [{**part, "is_this_source": part["text"] is not None and part["text"]["path"] == str(path)}
             for part in conversion["parts"]]
    return {**conversion, "parts": parts}
