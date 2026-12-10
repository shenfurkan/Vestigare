import json
from pathlib import Path

import click

import vestigare.providers.ads as ads
from vestigare.cli.core import cli


@cli.group("ads")
def ads_group():
    """Search and inspect NASA Astrophysics Data System records."""

@ads_group.command("search")
@click.argument("query")
@click.option(
    "-r", "--rows", default=ads.DEFAULT_ADS_ROWS,
    type=click.IntRange(min=ads.ADS_LOOKUP_ROWS), help="Maximum results to return.",
)
@click.option(
    "-s", "--sort", default="citations", type=click.Choice(tuple(ads.ADS_SORTS)),
    help="Sort order.",
)
@click.option("--json", "json_output", is_flag=True, help="Print raw JSON results.")
def ads_search(query, rows, sort, json_output):
    """Search NASA ADS by query, author, DOI, or bibcode."""
    try:
        result = ads.search_ads(query, sort=sort, rows=rows)
    except (RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if json_output:
        click.echo(json.dumps(result["docs"], indent=2, ensure_ascii=False))
        return

    click.echo(f"Found {result['numFound']:,} papers (showing {len(result['docs'])}).")
    for index, doc in enumerate(result["docs"], 1):
        titles = doc.get("title") or ["Untitled"]
        title = titles[0] if isinstance(titles, list) else titles
        authors = doc.get("author") or []
        first_author = authors[0] if authors else "Unknown"
        if len(authors) > 1:
            first_author += " et al."
        pubdate = doc.get("pubdate") or "Unknown"
        year = pubdate[:4] if isinstance(pubdate, str) else "Unknown"
        is_refereed = "REFEREED" in (doc.get("property") or [])
        refereed_status = "Refereed" if is_refereed else "Not marked refereed"
        click.echo(f"\n{index}. {title} [{refereed_status}]")
        click.echo(f"   {first_author} ({year}) | {doc.get('pub', 'Unknown venue')}")
        click.echo(
            f"   Bibcode: {doc.get('bibcode', 'Unknown')} | "
            f"Citations: {doc.get('citation_count', 'Unknown')}"
        )
        for identifier in doc.get("identifier", []):
            if identifier.startswith("arXiv:"):
                arxiv_id = identifier.removeprefix("arXiv:")
                click.echo(f"   arXiv: https://arxiv.org/abs/{arxiv_id}")
                break
        if doc.get("bibcode"):
            click.echo(
                f"   ADS: https://ui.adsabs.harvard.edu/abs/{doc['bibcode']}/abstract"
            )

@ads_group.command("inspect")
@click.argument("bibcode")
@click.option("--json", "json_output", is_flag=True, help="Print raw JSON metadata.")
def ads_inspect(bibcode, json_output):
    """Inspect metadata and abstract for one NASA ADS bibcode."""
    try:
        record = ads.inspect_ads(bibcode)
    except (RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if record is None:
        raise click.ClickException(f"Bibcode {bibcode!r} was not found in NASA ADS.")
    if json_output:
        click.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    titles = record.get("title") or ["Untitled"]
    title = titles[0] if isinstance(titles, list) else titles
    is_refereed = "REFEREED" in (record.get("property") or [])
    click.echo(f"\n# {title}")
    click.echo(
        f"Bibcode: `{record.get('bibcode', 'Unknown')}` "
        f"({'Refereed' if is_refereed else 'Not marked refereed'})"
    )
    click.echo(f"Journal: {record.get('pub', 'Unknown venue')} ({record.get('pubdate', 'Unknown')})")
    click.echo(f"Citations: {record.get('citation_count', 'Unknown')}")
    dois = record.get("doi") or []
    if dois:
        click.echo(f"DOI: {dois[0]}")
    authors = record.get("author") or []
    if authors:
        click.echo(f"Authors: {', '.join(authors)}")
    keywords = record.get("keyword") or []
    if keywords:
        click.echo(f"Keywords: {', '.join(keywords)}")
    if record.get("abstract"):
        click.echo(f"\n## Abstract\n{record['abstract']}")
    bibcode = record.get("bibcode")
    if bibcode:
        click.echo(f"\nADS: https://ui.adsabs.harvard.edu/abs/{bibcode}/abstract")
    for identifier in record.get("identifier", []):
        if identifier.startswith("arXiv:"):
            arxiv_id = identifier.removeprefix("arXiv:")
            click.echo(f"arXiv: https://arxiv.org/abs/{arxiv_id}")
            click.echo(f"arXiv PDF: https://arxiv.org/pdf/{arxiv_id}.pdf")

def _register_literature_download(root: Path, pdf_path: Path, bib_path: Path, metadata: dict) -> None:
    """Append a neutral receipt when assets are stored in the literature registry."""
    registry_dir = (root / "literature").resolve()
    try:
        pdf_path.resolve().relative_to(registry_dir)
    except ValueError:
        return

    bibcode = metadata.get("bibcode")
    doi = metadata.get("doi")
    key = bibcode or doi
    if not key:
        return

    registry = registry_dir / "README.md"
    content = (
        registry.read_text(encoding="utf-8")
        if registry.is_file()
        else (
            "# Literature verification registry\n\n"
            "Automated entries record retrieval only; they do not establish "
            "scientific relevance or applicability.\n"
        )
    )
    marker = f"`{key}`"
    section = "## Retrieved records pending scientific review"
    if section in content:
        section_start = content.index(section)
        next_section = content.find("\n## ", section_start + len(section))
        section_body = content[section_start:next_section if next_section >= 0 else len(content)]
    else:
        section_body = ""
    if marker in section_body:
        return

    title = " ".join(str(metadata.get("title") or pdf_path.stem).split())
    title = title.replace("`", "\\`").replace("[", "\\[").replace("]", "\\]")
    details = []
    if bibcode:
        details.append(f"ADS `{bibcode}`")
    if doi:
        details.append(f"DOI `{doi}`")
    details.extend((f"PDF `{pdf_path.name}`", f"BibTeX `{bib_path.name}`"))
    entry = (
        f"- {title} — "
        + "; ".join(details)
        + ". Downloaded from ADS; not yet scientifically reviewed."
    )
    if section not in content:
        content = content.rstrip() + "\n\n" + section + "\n"
        insert_at = len(content)
    else:
        section_start = content.index(section)
        next_section = content.find("\n## ", section_start + len(section))
        insert_at = next_section if next_section >= 0 else len(content)
    registry.parent.mkdir(parents=True, exist_ok=True)
    updated = content[:insert_at].rstrip() + "\n" + entry + "\n" + content[insert_at:]
    registry.write_text(updated, encoding="utf-8")


@ads_group.command("get")
@click.argument("identifier")
@click.option(
    "--output",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("literature"),
    help="Directory for the PDF, BibTeX, metadata, and literature registry (default: literature/).",
)
def ads_get(identifier, output):
    """Download a paper by NASA ADS bibcode or DOI with citation metadata."""
    from vestigare.acquisition.download import download
    from vestigare.citations.export import fetch_bibtex
    from vestigare.providers.ads import classify_ads_identifier, export_bibtex

    output_dir = output if output.is_absolute() else Path.cwd() / output
    classified = classify_ads_identifier(identifier)
    if classified is None:
        raise click.ClickException("Provide a valid NASA ADS bibcode or DOI")

    try:
        token = ads.get_ads_token()
    except RuntimeError:
        token = None
    pdf_path = Path(download(identifier, output_dir=str(output_dir), config={"oa_only": True}))
    metadata_path = pdf_path.with_suffix(".json")
    if not metadata_path.is_file():
        raise click.ClickException(f"Paper download did not create metadata: {metadata_path}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise click.ClickException(f"Paper metadata is not a JSON object: {metadata_path}")

    input_type, input_value = classified
    bibcode = metadata.get("bibcode") or (input_value if input_type == "bibcode" else None)
    doi = metadata.get("doi") or (input_value if input_type == "doi" else None)
    bibtex = None
    if bibcode and token:
        try:
            bibtex = export_bibtex(bibcode, token=token)
        except (RuntimeError, ValueError):
            bibtex = None
    if not bibtex and doi:
        bibtex = fetch_bibtex(doi)
    if not bibtex:
        raise click.ClickException(
            f"PDF and metadata were saved to {pdf_path}, but no BibTeX record was available"
        )

    bib_path = pdf_path.with_suffix(".bib")
    bib_path.write_text(bibtex.rstrip() + "\n", encoding="utf-8")
    if bibcode:
        metadata["bibcode"] = bibcode
    if doi:
        metadata["doi"] = doi
    metadata["citation_file"] = bib_path.name
    metadata_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    _register_literature_download(Path.cwd(), pdf_path, bib_path, metadata)
    click.echo("Saved PDF, BibTeX, and metadata:")
    click.echo(f"  PDF:      {pdf_path}")
    click.echo(f"  BibTeX:   {bib_path}")
    click.echo(f"  Metadata: {metadata_path}")
