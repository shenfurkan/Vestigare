"""Load selected authoritative records once; missing/bad records remain visible."""

from dataclasses import dataclass, field
import json

from vestigare.local.records.conversion import ingestion_contexts, job_contexts
from vestigare.local.records.publication import publication_context


@dataclass
class RecordIndex:
    texts: dict = field(default_factory=dict)
    dossiers: dict = field(default_factory=dict)
    references: list = field(default_factory=list)

    def context(self, path):
        if str(path) in self.texts:
            return self.texts[str(path)]
        dossier = next((self.dossiers[parent] for parent in path.parents if parent in self.dossiers), None)
        if dossier:
            return {**dossier, "role": "unclassified_text"}
        return {"identity": {}, "role": "unclassified_text", "conversion": None}


def load_record_index(roots, files, read, warnings):
    index = RecordIndex()
    for path in files:
        if path.name not in {"job.json", "ingestion_manifest.json", "provenance.json"}:
            continue
        try:
            value = json.loads(read(path))
            if not isinstance(value, dict):
                raise ValueError("Reference record must be an object")
            if path.name == "job.json":
                bindings = job_contexts(roots, path, value)
                if bindings:
                    index.references.append(bindings[0][1])
            elif path.name == "ingestion_manifest.json":
                bindings, references = ingestion_contexts(roots, path, value)
                index.references.extend(references)
            else:
                context, sources = publication_context(roots, path, value)
                index.dossiers[path.parent] = context
                index.references.append(context)
                bindings = [(source["path"], context) for source in sources]
            for target, context in bindings:
                if target in index.texts and index.texts[target] != context:
                    warnings.append({"path": target, "status": "conflicting_reference_records", "record": str(path)})
                    continue
                index.texts[target] = context
        except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
            warnings.append({"path": str(path), "status": "unreadable_reference_record", "reason": str(exc)})
    return index
