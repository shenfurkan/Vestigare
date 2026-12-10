import logging
import os
import sys
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import click
from vestigare.acquisition.resolver import PaperResolver, PaperNotFoundError
from vestigare.acquisition.latex import download_latex_artifact
from vestigare.config import load_config
from vestigare.providers.scholar.api import GoogleScholarSource
from vestigare.citations.export import fetch_bibtex, fetch_ris
from vestigare.cli.core import cli

logger = logging.getLogger(__name__)


def _save_citations_if_requested(doi: str, filepath: str, bibtex: bool, ris: bool):
    base_path = os.path.splitext(filepath)[0]
    if bibtex:
        bib_content = fetch_bibtex(doi)
        if bib_content:
            bib_path = base_path + ".bib"
            with open(bib_path, "w", encoding="utf-8") as f:
                f.write(bib_content)
            logger.info("Saved BibTeX citation to %s", bib_path)
        else:
            # A requested citation file is missing: say so instead of leaving
            # a successful download that silently lacks its .bib sidecar.
            logger.warning("BibTeX citation unavailable for %s; no .bib file written", doi)

    if ris:
        ris_content = fetch_ris(doi)
        if ris_content:
            ris_path = base_path + ".ris"
            with open(ris_path, "w", encoding="utf-8") as f:
                f.write(ris_content)
            logger.info("Saved RIS citation to %s", ris_path)
        else:
            logger.warning("RIS citation unavailable for %s; no .ris file written", doi)

@cli.command()
@click.argument("doi")
@click.option("-o", "--output", default=lambda: load_config().get("output_dir", str(Path.home() / "Downloads")), help="Output directory or file path")
@click.option(
    "--oa-only/--include-shadow",
    default=True,
    help="Only try Open Access sources (default); --include-shadow also tries non-open sources",
)
@click.option("--shadow-only", is_flag=True, help="Only try SciHub + Anna's Archive")
@click.option("--parallel", is_flag=True, help="Run open access sources in parallel rather than sequential fallback pipeline")
@click.option("--scihub-url", default=None, help="Override SciHub mirror URL")
@click.option("--scihub-urls", multiple=True, help="Additional SciHub mirrors to try")
@click.option("--annas-url", default=None, help="Override Anna's Archive mirror URL")
@click.option("--annas-key", default=None, help="Anna's Archive API key for fast downloads")
@click.option("--proxy", default=None, help="Proxy URL (e.g., socks5://127.0.0.1:9050)")
@click.option("--email", default=None, help="Email for Crossref/OpenAlex polite pool")
@click.option("--use-doi-as-filename", is_flag=True, help="Use DOI as filename")
@click.option("--no-metadata", is_flag=True, help="Skip saving metadata JSON")
@click.option(
    "--prefer-refereed-pdf",
    is_flag=True,
    help="Try an ADS-confirmed refereed publisher PDF before other PDF sources.",
)
@click.option("-b", "--bibtex", is_flag=True, help="Export BibTeX citation file alongside PDF")
@click.option("--ris", is_flag=True, help="Export RIS citation file alongside PDF")
@click.option("--timeout", default=120, type=int, help="Total timeout in seconds")
@click.pass_context
def get(ctx, doi, output, oa_only, shadow_only, parallel, scihub_url, scihub_urls,
        annas_url, annas_key, proxy, email,
        use_doi_as_filename, no_metadata, prefer_refereed_pdf, bibtex, ris, timeout):
    """Download a paper by DOI with sequential fallback pipeline."""
    resolver = PaperResolver(config={
        # An explicit shadow-only request selects the non-open sources alone.
        "oa_only": oa_only and not shadow_only,
        "shadow_only": shadow_only,
        "parallel": parallel,
        "email": email,
        "use_doi_as_filename": use_doi_as_filename,
        "no_metadata": no_metadata,
        "prefer_refereed_pdf": prefer_refereed_pdf,
    })

    click.echo(f"Resolving paper: {doi}")

    def progress_callback(source_name, step, total_steps, status, detail):
        if ctx.obj.get("quiet"):
            return
        if status == "TRYING":
            click.echo(f"  [{step:>2}/{total_steps}] Trying {source_name:<22} ... ", nl=False)
        elif status == "SUCCESS":
            click.echo(f"\r  [{step:>2}/{total_steps}] {source_name:<22} [OK] SUCCESS ({detail})")
        elif status in ("FAILED", "ERROR"):
            click.echo(f"\r  [{step:>2}/{total_steps}] {source_name:<22} [FAIL] {detail[:50]}")

    try:
        filepath = resolver.resolve_and_save(
            doi,
            output_dir=output,
            on_progress=progress_callback,
            scihub_url=scihub_url,
            scihub_urls=list(scihub_urls),
            annas_url=annas_url,
            annas_key=annas_key,
            proxy=proxy,
            timeout=timeout,
        )
        click.echo(f"\nSaved to: {filepath}")
        _save_citations_if_requested(doi, filepath, bibtex, ris)
        click.echo("")
    except (PaperNotFoundError, RuntimeError, ValueError) as e:
        click.echo(f"\nFAILED: {e}\n", err=True)
        sys.exit(1)

@cli.command("latex")
@click.argument("target")
@click.option(
    "-o",
    "--output",
    default=lambda: load_config().get("output_dir") or str(Path.home() / "Downloads"),
    help="Directory for the LaTeX archive or MinerU reconstruction.",
)
@click.option("--proxy", default=None, help="Proxy URL (e.g., socks5://127.0.0.1:9050)")
@click.option(
    "--mineru-fallback",
    is_flag=True,
    help="Allow MinerU to reconstruct TeX if arXiv source is unavailable, or upload a local PDF/image.",
)
@click.option(
    "--prefer-refereed-pdf",
    is_flag=True,
    help="Use an ADS-confirmed refereed PUB_PDF for MinerU before trying original arXiv TeX.",
)
@click.option("--model-version", type=click.Choice(("pipeline", "vlm")), default="pipeline",
              show_default=True, help="Model for MinerU reconstruction.")
@click.option("--ocr/--no-ocr", default=False, help="Request MinerU OCR for scans or handwritten notes.")
def latex(target, output, proxy, mineru_fallback, prefer_refereed_pdf, model_version, ocr):
    """Get original arXiv TeX or reconstruct it from a PDF or local image."""
    try:
        filepath = download_latex_artifact(
            target,
            output_dir=output,
            proxy=proxy,
            mineru_fallback=mineru_fallback,
            prefer_refereed_pdf=prefer_refereed_pdf,
            model_version=model_version,
            is_ocr=ocr,
        )
    except (PaperNotFoundError, RuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Saved LaTeX artifact to: {filepath}")

@cli.command()
@click.argument("doi_file", type=click.Path(exists=True))
@click.option("-o", "--output", default=lambda: load_config().get("output_dir", str(Path.home() / "Downloads")), help="Output directory")
@click.option("-c", "--concurrency", default=1, type=int, help="Number of concurrent parallel downloads")
@click.option("--proxy-list", default=None, help="File or comma-separated list of proxies for round-robin rotation")
@click.option("--resume", is_flag=True, help="Resume from cached batch state file (.scipy_cache.json)")
@click.option(
    "--oa-only/--include-shadow",
    default=True,
    help="Only try Open Access sources (default); --include-shadow also tries non-open sources",
)
@click.option("--shadow-only", is_flag=True, help="Only try SciHub + Anna's Archive")
@click.option("--parallel", is_flag=True, help="Run open access sources in parallel")
@click.option("--scihub-url", default=None, help="Override SciHub mirror URL")
@click.option("--annas-url", default=None, help="Override Anna's Archive mirror URL")
@click.option("--annas-key", default=lambda: os.environ.get("ANNAS_KEY", None), help="Anna's Archive API key")
@click.option("--proxy", default=None, help="Proxy URL")
@click.option("--email", default=None, help="Email for Crossref/OpenAlex polite pool")
@click.option("--use-doi-as-filename", is_flag=True, help="Use DOI as filename")
@click.option("--no-metadata", is_flag=True, help="Skip saving metadata JSON")
@click.option("-b", "--bibtex", is_flag=True, help="Export BibTeX citation file alongside PDF")
@click.option("--ris", is_flag=True, help="Export RIS citation file alongside PDF")
@click.option("--timeout", default=120, type=int, help="Total timeout in seconds")
@click.pass_context
def batch(ctx, doi_file, output, concurrency, proxy_list, resume, oa_only, shadow_only, parallel,
          scihub_url, annas_url, annas_key, proxy, email,
          use_doi_as_filename, no_metadata, bibtex, ris, timeout):
    """Download papers in batch from a file containing DOIs."""
    with open(doi_file, "r", encoding="utf-8") as f:
        dois = [line.strip() for line in f if line.strip() and not line.startswith("#")]

    if not dois:
        click.echo("No DOIs found in file.", err=True)
        return

    output_dir = os.path.abspath(output)
    os.makedirs(output_dir, exist_ok=True)
    cache_file = os.path.join(output_dir, ".scipy_cache.json")

    completed_dois = set()
    lock = threading.Lock()

    if resume and os.path.exists(cache_file):
        try:
            with open(cache_file, "r", encoding="utf-8") as cf:
                cache_data = json.load(cf)
                completed_dois = set(cache_data.get("completed", []))
                click.echo(f"Resuming batch... {len(completed_dois)} DOIs already processed.")
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            # Silently starting over would redo work the user believes was resumed.
            click.echo(
                f"Warning: ignoring unreadable batch-resume cache {cache_file} "
                f"({type(exc).__name__}); all DOIs will be processed again.",
                err=True,
            )

    proxies = []
    if proxy_list:
        if os.path.exists(proxy_list):
            with open(proxy_list, "r", encoding="utf-8") as pf:
                proxies = [line.strip() for line in pf if line.strip() and not line.startswith("#")]
        else:
            proxies = [p.strip() for p in proxy_list.split(",") if p.strip()]

    target_dois = [d for d in dois if d not in completed_dois]
    if not target_dois:
        click.echo("All DOIs in batch are already completed.")
        return

    resolver = PaperResolver(config={
        # An explicit shadow-only request selects the non-open sources alone.
        "oa_only": oa_only and not shadow_only,
        "shadow_only": shadow_only,
        "parallel": parallel,
        "email": email,
        "use_doi_as_filename": use_doi_as_filename,
        "no_metadata": no_metadata,
    })

    success_count = len(completed_dois)
    fail_count = 0

    def download_single(idx, doi):
        nonlocal success_count, fail_count
        item_proxy = proxy
        if proxies:
            item_proxy = proxies[(idx - 1) % len(proxies)]

        def progress_cb(source_name, step, total_steps, status, detail):
            if concurrency == 1:
                if status == "SUCCESS":
                    click.echo(f"\r  [{step:>2}/{total_steps}] {source_name:<22} [OK] SUCCESS")
                elif status in ("FAILED", "ERROR"):
                    click.echo(f"\r  [{step:>2}/{total_steps}] {source_name:<22} [FAIL] {detail[:40]}")

        with lock:
            click.echo(f"[{idx}/{len(dois)}] Downloading: {doi}")

        try:
            filepath = resolver.resolve_and_save(
                doi,
                output_dir=output,
                on_progress=progress_cb,
                scihub_url=scihub_url,
                annas_url=annas_url,
                annas_key=annas_key,
                proxy=item_proxy,
                timeout=timeout,
            )
            _save_citations_if_requested(doi, filepath, bibtex, ris)
            with lock:
                completed_dois.add(doi)
                success_count += 1
                click.echo(f"  [OK] Saved -> {filepath}")
                try:
                    with open(cache_file, "w", encoding="utf-8") as cf:
                        json.dump({"completed": list(completed_dois)}, cf, indent=2)
                except (OSError, TypeError, ValueError) as exc:
                    # A resume would fetch this DOI again; say so now, not silently.
                    click.echo(
                        f"Warning: could not record {doi} in the batch-resume cache "
                        f"({type(exc).__name__}); a resume will process it again.",
                        err=True,
                    )
            return True, doi, filepath
        except PaperNotFoundError as e:
            with lock:
                fail_count += 1
                click.echo(f"  [FAIL] {doi}: {e}")
            return False, doi, str(e)

    if concurrency <= 1:
        for idx, doi in enumerate(dois, 1):
            if doi in completed_dois:
                continue
            download_single(idx, doi)
    else:
        click.echo(f"Starting batch with {concurrency} parallel worker threads...")
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [
                executor.submit(download_single, idx, doi)
                for idx, doi in enumerate(dois, 1)
                if doi not in completed_dois
            ]
            for future in as_completed(futures):
                future.result()

    click.echo(f"\nBatch complete. {success_count} succeeded, {fail_count} failed.")

@cli.command()
@click.argument("query")
@click.option("-l", "--limit", default=10, type=int, help="Maximum number of results to return")
@click.option("-o", "--output", default=lambda: load_config().get("output_dir", str(Path.home() / "Downloads")), help="Output directory when --download is used")
@click.option("--download", is_flag=True, help="Download best PDF match for each search result")
@click.option("--json", "json_output", is_flag=True, help="Output search results as formatted JSON")
@click.pass_context
def search(ctx, query, limit, output, download, json_output):
    """Search Google Scholar and optionally download matching papers."""
    click.echo(f"Searching Google Scholar for: '{query}'...")
    gs = GoogleScholarSource()
    try:
        articles = gs.search(query, limit=limit)
    except RuntimeError as exc:
        # A blocked or broken search is a failure, not an empty result list.
        raise click.ClickException(str(exc)) from exc

    if not articles:
        click.echo("No articles found.")
        return

    if json_output:
        import json as _json
        click.echo(_json.dumps([a.to_dict() for a in articles], indent=2))
        return

    click.echo(f"Found {len(articles)} results:\n")
    for idx, art in enumerate(articles, 1):
        click.echo(f"[{idx}] {art.title}")
        click.echo(f"    Authors: {art.authors} ({art.year}) - {art.venue}")
        if art.doi:
            click.echo(f"    DOI    : {art.doi}")
        if art.pdf_url:
            click.echo(f"    PDF    : {art.pdf_url}")
        click.echo("")

    if download:
        click.echo("Starting download for search results...")
        resolver = PaperResolver()
        for idx, art in enumerate(articles, 1):
            target = art.doi or art.pdf_url or art.title
            if not target:
                continue
            click.echo(f"[{idx}/{len(articles)}] Downloading: {art.title[:50]}...")
            try:
                fp = resolver.resolve_and_save(target, output_dir=output)
                click.echo(f"  -> Saved: {fp}")
            except (PaperNotFoundError, RuntimeError, ValueError, OSError) as e:
                # Best-effort batch: one result failing is reported and the rest continue.
                click.echo(f"  -> Download failed: {e}")
