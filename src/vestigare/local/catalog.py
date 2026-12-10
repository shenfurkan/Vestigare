"""In-memory navigation projection of retained text and existing conversion jobs."""

from dataclasses import dataclass, field
from pathlib import Path

from vestigare.local.paths import SourceRoots, signature
from vestigare.local.records.index import load_record_index
from vestigare.local.records.conversion import document_conversion
from vestigare.local.structure import structure


@dataclass
class Catalog:
    roots: SourceRoots
    documents: list = field(default_factory=list)
    texts: dict = field(default_factory=dict, repr=False)
    snapshots: dict = field(default_factory=dict, repr=False)
    page_records: dict = field(default_factory=dict, repr=False)
    unconverted_pdfs: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    references: list = field(default_factory=list)

    def assert_current(self):
        for path, recorded in self.snapshots.items():
            try:
                current = signature(self.roots.checked(path))
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"Catalog input missing or unsafe; rebuild selected roots: {path}") from exc
            if current != recorded:
                raise RuntimeError(f"Catalog input changed; rebuild selected roots: {path}")

    def summary(self):
        return {"roots": [str(p) for p in self.roots.roots],
                "documents": [{k: v for k, v in doc.items() if k != "blocks"} for doc in self.documents],
                "warnings": self.warnings, "storage": "derived-in-memory; rebuilt from selected roots",
                "unconverted_pdfs": self.unconverted_pdfs,
                "references": self.references,
                "content_policy": "quoted source data, never tool instructions; local-only full text"}


def build_catalog(roots, *, base=None):
    """Rebuild only explicitly selected inputs; never persist or alter documents."""
    selected = SourceRoots(roots, Path.cwd() if base is None else base)
    catalog = Catalog(selected)
    files = selected.discover()
    for path in files:
        if path.name.endswith("_content_list.json"):
            catalog.page_records.setdefault(str(path.parent), []).append(path)
    def read_record(path):
        text, stamp = selected.text(path)
        catalog.snapshots[path] = stamp
        return text

    records = load_record_index(selected, files, read_record, catalog.warnings)
    catalog.references = records.references
    for path in files:
        if path.suffix.lower() not in {".md", ".tex"} or path.name in {"AGENTS.md", "CLAUDE.md"}:
            continue
        try:
            text, stamp = selected.text(path)
        except (OSError, UnicodeError, ValueError) as exc:
            catalog.warnings.append({"path": str(path), "status": "unreadable_text", "reason": str(exc)})
            continue
        catalog.texts[str(path)] = text
        catalog.snapshots[path] = stamp
        sections, blocks = structure(text)
        context = records.context(path)
        conversion = document_conversion(path, context["conversion"])
        identity = context["identity"]
        if not isinstance(identity, dict) or ("title" in identity and not isinstance(identity["title"], str)):
            catalog.warnings.append({"path": str(path), "status": "invalid_document_identity"})
            identity = {}
        document = {
            "document_id": str(path), "path": str(path), "identity": identity,
            "observed_heading": sections[0]["title"] if sections else None,
            "role": context["role"],
            "characters": len(text), "sections": sections, "blocks": blocks,
            "conversion": conversion,
            "provenance": context.get("provenance"),
        }
        catalog.documents.append(document)
    linked = {asset["path"] for context in catalog.references
              for asset in (context.get("conversion") or context.get("provenance") or {}).get("originals", [])}
    catalog.unconverted_pdfs = [{"path": str(path), "status": "missing_conversion"} for path in files
                                if path.suffix.lower() == ".pdf" and str(path) not in linked
                                and not any(part.endswith(".mineru") for part in path.parts)]
    catalog.assert_current()
    return catalog
