import json
import asyncio
from pathlib import Path
import click
from vestigare.providers.sciverse import call_sciverse
from vestigare.cli.core import cli


def _call_sciverse_sync(tool, **parameters):
    try:
        return asyncio.run(call_sciverse(tool, **parameters))
    except Exception as exc:
        response = getattr(exc, "response", None)
        if response is not None:
            message = f"Sciverse HTTP {response.status_code}: {response.text}"
        else:
            message = str(exc)
        raise click.ClickException(message) from exc

def _json_objects(values, option_name):
    parsed = []
    for value in values:
        try:
            item = json.loads(value)
        except json.JSONDecodeError as exc:
            raise click.BadParameter(f"invalid JSON: {exc.msg}", param_hint=option_name) from exc
        if not isinstance(item, dict):
            raise click.BadParameter("expected a JSON object", param_hint=option_name)
        parsed.append(item)
    return parsed

@cli.group("sciverse")
def sciverse_group():
    """Search Sciverse and retrieve paper text, relations, and resources."""

@sciverse_group.command("catalog")
@click.option("--samples", is_flag=True, help="Include sample values for enum-like fields.")
@click.option("--field-stats", is_flag=True, help="Include cached field statistics.")
@click.option(
    "--collection",
    type=click.Choice(("papers", "authors", "sources")),
    default="papers",
    help="Entity collection whose filter fields to list.",
)
def sciverse_catalog(samples, field_stats, collection):
    """Discover Sciverse fields, operators, and optional sample values."""
    result = _call_sciverse_sync(
        "list_catalog",
        include_sample_values=samples,
        include_field_stats=field_stats,
        collection=collection,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))

@sciverse_group.command("search")
@click.argument("query", required=False)
@click.option("--collection", type=click.Choice(("papers", "authors", "sources")), default="papers")
@click.option("--author", "authors", multiple=True, help="Filter by author; repeat for alternatives.")
@click.option("--year-from", type=int, help="Inclusive starting publication year.")
@click.option("--year-to", type=int, help="Inclusive ending publication year.")
@click.option("--journal", "journals", multiple=True, help="Filter by journal; repeat for alternatives.")
@click.option("--subject", "subjects", multiple=True, help="Filter by subject; repeat for alternatives.")
@click.option("--title-contains", help="Require this phrase in the title.")
@click.option("--abstract-contains", help="Require this phrase in the abstract.")
@click.option("--field", "fields", multiple=True, help="Limit returned fields; discover names with `catalog`.")
@click.option("--filter-json", multiple=True, help="Advanced filter object; repeat for additional filters.")
@click.option("--sort-json", multiple=True, help="Advanced sort object; repeat for additional sorts.")
@click.option("--page", type=click.IntRange(min=1), default=1)
@click.option("--page-size", type=click.IntRange(min=1, max=50), default=25)
@click.option("--sort-by-year", type=click.Choice(("auto", "desc", "asc", "none")), default="auto")
@click.option("--freshness-boost", type=click.Choice(("NONE", "MILD", "STRONG"), case_sensitive=False), default="NONE")
@click.option("--impact-boost", type=click.Choice(("NONE", "MILD", "STRONG"), case_sensitive=False), default="NONE")
@click.option("--language-affinity", type=click.Choice(("NONE", "MILD", "STRONG"), case_sensitive=False), default="NONE")
def sciverse_search(
    query,
    collection,
    authors,
    year_from,
    year_to,
    journals,
    subjects,
    title_contains,
    abstract_contains,
    fields,
    filter_json,
    sort_json,
    page,
    page_size,
    sort_by_year,
    freshness_boost,
    impact_boost,
    language_affinity,
):
    """Search Sciverse papers, authors, or sources with structured filters."""
    parameters = {
        "collection": collection,
        "page": page,
        "page_size": page_size,
        "sort_by_year": sort_by_year,
        "freshness_boost": freshness_boost.upper(),
        "impact_boost": impact_boost.upper(),
        "language_affinity": language_affinity.upper(),
    }
    optional = {
        "query": query,
        "authors": list(authors) or None,
        "year_from": year_from,
        "year_to": year_to,
        "journals": list(journals) or None,
        "subjects": list(subjects) or None,
        "title_contains": title_contains,
        "abstract_contains": abstract_contains,
        "fields": list(fields) or None,
        "filters_advanced": _json_objects(filter_json, "--filter-json") or None,
        "sort_advanced": _json_objects(sort_json, "--sort-json") or None,
    }
    parameters.update({key: value for key, value in optional.items() if value is not None})
    result = _call_sciverse_sync("search_papers", **parameters)
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))

@sciverse_group.command("semantic-search")
@click.argument("query")
@click.option("--top-k", type=click.IntRange(min=1, max=100), default=10)
@click.option("--mode", type=click.Choice(("fast", "balanced", "quality")), default="balanced")
@click.option("--source-type", "source_types", multiple=True, type=click.Choice(("web", "pdf")))
@click.option("--filters-json", help="Sciverse semantic filter object as JSON.")
def sciverse_semantic_search(query, top_k, mode, source_types, filters_json):
    """Search paper passages semantically for retrieval-augmented reading."""
    parameters = {"query": query, "top_k": top_k, "mode": mode}
    if source_types:
        parameters["source_types"] = list(source_types)
    if filters_json:
        try:
            filters = json.loads(filters_json)
        except json.JSONDecodeError as exc:
            raise click.BadParameter(f"invalid JSON: {exc.msg}", param_hint="--filters-json") from exc
        if not isinstance(filters, dict):
            raise click.BadParameter("expected a JSON object", param_hint="--filters-json")
        parameters["filters"] = filters
    result = _call_sciverse_sync("semantic_search", **parameters)
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))

@sciverse_group.command("relations")
@click.argument("unique_id")
@click.option(
    "--relation",
    required=True,
    type=click.Choice(("CITATIONS", "REFERENCES", "RELATED_WORKS")),
    help="Relation direction; CITATIONS and REFERENCES are opposites.",
)
@click.option("--page", type=click.IntRange(min=1), default=1)
@click.option("--page-size", type=click.IntRange(min=1, max=200), default=25)
def sciverse_relations(unique_id, relation, page, page_size):
    """Page through relations using the paper's Sciverse unique_id, not its doc_id."""
    result = _call_sciverse_sync(
        "list_paper_relations",
        unique_id=unique_id,
        relation=relation,
        page=page,
        page_size=page_size,
    )
    click.echo(json.dumps(result, indent=2, ensure_ascii=False))

@sciverse_group.command("content")
@click.argument("doc_id")
@click.option("--offset", type=click.IntRange(min=0), default=0, help="Unicode code-point offset.")
@click.option("--limit", type=click.IntRange(min=1, max=524288), default=4096)
@click.option("-o", "--output", type=click.Path(dir_okay=False, path_type=Path), help="Write the text slice to a file.")
def sciverse_content(doc_id, offset, limit, output):
    """Read a Unicode code-point range from an accessible paper's original text."""
    result = _call_sciverse_sync("read_content", doc_id=doc_id, offset=offset, limit=limit)
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise click.ClickException("Sciverse returned an invalid content response")
    if output:
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(result["text"], encoding="utf-8")
        except OSError as exc:
            raise click.ClickException(f"Could not save Sciverse content: {exc}") from exc
        click.echo(f"Saved text slice to: {output}")
    else:
        click.echo(json.dumps(result, indent=2, ensure_ascii=False))

@sciverse_group.command("resource")
@click.argument("file_name")
@click.option("-o", "--output", required=True, type=click.Path(dir_okay=False, path_type=Path))
def sciverse_resource(file_name, output):
    """Download a figure or table image referenced by Sciverse paper content."""
    content, mime_type = _call_sciverse_sync("get_resource", file_name=file_name)
    if not isinstance(content, bytes) or not isinstance(mime_type, str):
        raise click.ClickException("Sciverse returned an invalid resource response")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)
    except OSError as exc:
        raise click.ClickException(f"Could not save Sciverse resource: {exc}") from exc
    click.echo(f"Saved {mime_type} resource to: {output}")
