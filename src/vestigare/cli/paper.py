import json
from pathlib import Path
import click
from vestigare.discovery.contracts import LITERATURE_DEFAULT_LIMIT, LITERATURE_DEFAULT_OUTPUT, LITERATURE_DEFAULT_TIMEOUT_SECONDS, LITERATURE_MAX_LIMIT, LITERATURE_SORTS
from vestigare.providers.catalogs import LITERATURE_PROVIDERS
from vestigare.discovery.projection import filter_literature_role
from vestigare.discovery.presentation import format_literature_result
from vestigare.requests.context import literature_providers
from vestigare.discovery.search import resume_literature, search_literature
from vestigare.discovery.scoring import format_score, score_run
from vestigare.discovery.profile import LITERATURE_PROFILES
from vestigare.reading.review import REVIEW_DEFAULT_CONTEXT, REVIEW_DEFAULT_TOP_K, REVIEW_MODES, format_literature_review, review_literature
from vestigare.discovery.roles import LITERATURE_ROLES
from vestigare.discovery.traversal import SNOWBALL_DIRECTIONS, snowball_literature
from vestigare.citations.verification import format_verification, verify_paper
from vestigare.cli.core import cli
from vestigare.local.click_cli import local_command


@cli.group("paper")
def paper_group():
    """Discover and verify papers across scholarly catalogs."""


# Keep the local subtree reachable from the historical `paper local` route.
paper_group.add_command(local_command)

@paper_group.command("providers")
def paper_providers():
    """Show local credentials/SDK readiness without making network requests."""
    click.echo(json.dumps(literature_providers(), indent=2, ensure_ascii=False))

@paper_group.command("search")
@click.argument("query")
@click.option("-o", "--output", type=click.Path(file_okay=False, path_type=Path), default=LITERATURE_DEFAULT_OUTPUT, help="Parent directory for recorded searches.")
@click.option("--limit", type=click.IntRange(min=1, max=LITERATURE_MAX_LIMIT), default=LITERATURE_DEFAULT_LIMIT, show_default=True, help="Maximum records per provider.")
@click.option("--year-from", type=click.IntRange(min=1, max=9999), help="Inclusive starting publication year.")
@click.option("--year-to", type=click.IntRange(min=1, max=9999), help="Inclusive ending publication year.")
@click.option("--timeout", type=float, default=LITERATURE_DEFAULT_TIMEOUT_SECONDS, show_default=True, help="Request deadline in seconds per provider.")
@click.option("--page", type=click.IntRange(min=1, max=100), default=1, show_default=True, help="Provider page to retrieve (1-based).")
@click.option("--provider", "providers", multiple=True, type=click.Choice(LITERATURE_PROVIDERS), help="Choose providers; repeat to combine. Default: ADS, Sciverse and arXiv. OpenAlex, Crossref and Semantic Scholar are opt-in.")
@click.option("--sort", type=click.Choice(LITERATURE_SORTS), default="relevance", show_default=True, help="Order the fused provider window by relevance, citations, or date.")
@click.option("--profile", type=click.Choice(LITERATURE_PROFILES), default="general", show_default=True, help="Numerical restricts ADS/SciX to method and software venues.")
@click.option("--venue", "venues", multiple=True, help="Restrict ADS/SciX to this bibstem; repeat as needed. Overrides the profile's venue set.")
@click.option("--role", type=click.Choice(LITERATURE_ROLES), help="Keep only titles hinting at this role (heuristic, display-only).")
@click.option("--refresh", is_flag=True, help="Create a new search instead of reusing this query/account cache; service quotas apply.")
@click.option("--json", "json_output", is_flag=True, help="Print structured results, provider status, and source records.")
def paper_search(query, output, limit, year_from, year_to, timeout, page, providers, sort, profile, venues, role, refresh, json_output):
    """Search public paper metadata; don't put confidential text in QUERY."""
    try:
        result = search_literature(
            query, output_dir=output, limit=limit,
            year_from=year_from, year_to=year_to, timeout=timeout, page=page,
            providers=providers or None, sort=sort,
            profile=profile, venues=venues, refresh=refresh,
        )
        result = filter_literature_role(result, role)
    except (RuntimeError, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False) if json_output else format_literature_result(result))
    if result["execution_status"] == "deferred":
        raise click.exceptions.Exit(1)

@paper_group.command("resume")
@click.argument("run_directory", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--role", type=click.Choice(LITERATURE_ROLES), help="Keep only titles hinting at this role (heuristic, display-only).")
@click.option("--json", "json_output", is_flag=True, help="Print structured results and provider status.")
def paper_resume(run_directory, role, json_output):
    """Resume a recorded search without resubmitting completed provider work."""
    try:
        result = resume_literature(run_directory)
        result = filter_literature_role(result, role)
    except (RuntimeError, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False) if json_output else format_literature_result(result))
    if result["execution_status"] == "deferred":
        raise click.exceptions.Exit(1)

@paper_group.command("score")
@click.argument("run_directory", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.argument("gold", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--json", "json_output", is_flag=True, help="Print structured metrics.")
def paper_score(run_directory, gold, json_output):
    """Score a recorded run against a hand-curated gold set (offline)."""
    try:
        gold_data = json.loads(gold.read_text(encoding="utf-8"))
        result = score_run(run_directory, gold_data)
    except (RuntimeError, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False) if json_output else format_score(result))

@paper_group.command("verify")
@click.argument("identifier")
@click.option("--json", "json_output", is_flag=True, help="Print the full verification record.")
def paper_verify(identifier, json_output):
    """Verify retraction, refereed status, and arXiv version for one identifier."""
    try:
        result = verify_paper(identifier)
    except (RuntimeError, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False) if json_output else format_verification(result))

@paper_group.command("snowball")
@click.argument("seed")
@click.option("--direction", type=click.Choice(SNOWBALL_DIRECTIONS), default="forward", show_default=True, help="Forward citations, backward references, or ADS similar papers.")
@click.option("--limit", type=click.IntRange(min=1, max=LITERATURE_MAX_LIMIT), default=25, show_default=True, help="Maximum records to retrieve.")
@click.option("-o", "--output", type=click.Path(file_okay=False, path_type=Path), default=LITERATURE_DEFAULT_OUTPUT, help="Parent directory for the recorded snowball.")
@click.option("--json", "json_output", is_flag=True, help="Print structured results and source records.")
def paper_snowball(seed, direction, limit, output, json_output):
    """Expand one exact seed through the ADS/SciX citation graph."""
    try:
        result = snowball_literature(seed, direction=direction, limit=limit, output_dir=output)
    except (RuntimeError, ValueError, LookupError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False) if json_output else format_literature_result(result))

@paper_group.command("review")
@click.argument("query")
@click.option("-o", "--output", type=click.Path(file_okay=False, path_type=Path), default=LITERATURE_DEFAULT_OUTPUT, help="Parent directory for the recorded evidence pack.")
@click.option("--top-k", type=click.IntRange(min=1, max=100), default=REVIEW_DEFAULT_TOP_K, show_default=True, help="Passages requested from Sciverse.")
@click.option("--evidence", type=click.IntRange(min=1, max=100), default=None, help="Highest-scoring passages whose context is read (default: min(5, top-k)).")
@click.option("--context-limit", type=click.IntRange(min=1, max=524288), default=REVIEW_DEFAULT_CONTEXT, show_default=True, help="Maximum source code points read per passage, across at most three content calls.")
@click.option("--mode", type=click.Choice(REVIEW_MODES), default="balanced", show_default=True, help="Sciverse retrieval mode; quality also rewrites the query.")
@click.option("--timeout", type=float, default=LITERATURE_DEFAULT_TIMEOUT_SECONDS, show_default=True, help="Request deadline in seconds per Sciverse call.")
@click.option("--refresh", is_flag=True, help="Create a new evidence pack instead of reusing this query's record.")
@click.option("--json", "json_output", is_flag=True, help="Print the structured evidence pack.")
def paper_review(query, output, top_k, evidence, context_limit, mode, timeout, refresh, json_output):
    """Build a cited passage pack for one public literature question.

    Sends QUERY/search options and source doc_id/offset/limit parameters only.
    No local files or source code are uploaded. Do not put confidential data in QUERY.
    """
    try:
        result = review_literature(
            query, output_dir=output, top_k=top_k, evidence=evidence,
            context_limit=context_limit, mode=mode, timeout=timeout, refresh=refresh,
        )
    except (RuntimeError, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, indent=2, ensure_ascii=False) if json_output else format_literature_review(result))
    if result["execution_status"] == "deferred":
        raise click.exceptions.Exit(1)
