"""Shared offline argparse surface, callable from the standalone CLI.

Only argparse-level registration is eager; the catalog, reader and search
implementations import inside ``dispatch_local`` so building the parser tree
(``--help``) never loads the local-reference modules.
"""

import argparse
import json
from pathlib import Path


def add_local_parser(actions):
    local = actions.add_parser("local", help="Offline catalog/search/read; no provider, upload or credentials.")
    operations = local.add_subparsers(dest="local_action", required=True)
    descriptions = {"catalog": "List retained sources and their actual section maps.",
                    "search": "Search selected local text; no remote query or upload.",
                    "read": "Read exact source blocks with continuation and PDF/figure locators."}
    for name, description in descriptions.items():
        parser = operations.add_parser(name, help=description)
        parser.add_argument("--source-root", action="append", required=True,
                            help="Explicit local reference directory/file; repeat to combine.")
        if name == "search":
            parser.add_argument("query")
            parser.add_argument("--limit", type=int, default=10, help="Maximum returned hits (1–100).")
        if name == "read":
            parser.add_argument("document_id", help="Exact document_id returned by catalog/search.")
            parser.add_argument("--section", type=int, help="Section number from the document's heading map.")
            parser.add_argument("--offset", type=int, help="Source-local Unicode code-point offset, not a provider or byte offset.")
            parser.add_argument("--limit", type=int, default=2000, help="Soft Unicode character budget, preserving whole blocks (maximum 16000).")
            parser.add_argument("--context", type=int, default=0, help="Include up to three preceding atomic blocks.")
    return local


def dispatch_local(args, *, base):
    from vestigare.local.catalog import build_catalog
    from vestigare.local.reader import read_document
    from vestigare.local.search import search_catalog

    catalog = build_catalog(args.source_root, base=base)
    if args.local_action == "catalog":
        return catalog.summary()
    if args.local_action == "search":
        return search_catalog(catalog, args.query, limit=args.limit)
    return read_document(catalog, args.document_id, section=args.section, offset=args.offset,
                         limit=args.limit, context=args.context)


def run_local(argv, *, base=None):
    parser = argparse.ArgumentParser(description="Offline reference navigation (no network or uploads).")
    actions = parser.add_subparsers(dest="action", required=True)
    add_local_parser(actions)
    args = parser.parse_args(["local", *argv])
    try:
        result = dispatch_local(args, base=Path.cwd() if base is None else base)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(2, f"Local reference error: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
