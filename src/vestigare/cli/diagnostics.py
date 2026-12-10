import os
import urllib.parse

import click
import requests
from vestigare.providers.domains import DomainManager
import vestigare.providers.ads as ads
from vestigare.cli.core import cli


@cli.command()
@click.option("--proxy", default=None, help="Proxy URL (e.g., socks5://127.0.0.1:9050)")
@click.pass_context
def doctor(ctx, proxy):
    """Run system diagnostics for dependencies, network connectivity, and mirrors."""
    if proxy:
        from vestigare.providers.http import set_proxy
        set_proxy(proxy)

    click.echo("==================================================")
    click.echo("         Vestigare System Diagnostics            ")
    click.echo("==================================================")

    # 1. Python environment & dependencies
    click.echo("\n[1/4] Checking Python Dependencies...")
    for pkg in ["requests", "urllib3", "click", "bs4", "pdfminer"]:
        try:
            __import__(pkg)
            click.echo(f"  [OK]   {pkg:<15} : Installed")
        except ImportError:
            click.echo(f"  [FAIL] {pkg:<15} : NOT installed (optional or recommended)")

    try:
        __import__("playwright")
        click.echo("  [OK]   playwright      : Installed")
    except ImportError:
        click.echo("  [INFO] playwright      : NOT installed (Google Scholar stealth mode disabled)")

    # 2. Open Access APIs
    click.echo("\n[2/4] Testing Open Access APIs...")
    from vestigare.providers.http import http_get
    from vestigare.config import load_config

    email = load_config().get("email")
    apis = [
        ("arXiv API", "https://export.arxiv.org/api/query?search_query=all:electron"),
        ("OpenAlex API", "https://api.openalex.org/works/10.1038/s41586-020-2649-2"),
        ("Crossref API", "https://api.crossref.org/works/10.1038/s41586-020-2649-2"),
    ]
    if email:
        apis.insert(
            2,
            (
                "Unpaywall API",
                (
                    "https://api.unpaywall.org/v2/10.1038/s41586-020-2649-2"
                    f"?email={urllib.parse.quote(str(email), safe='')}"
                ),
            ),
        )
    else:
        click.echo("  [INFO] Unpaywall API   : skipped (requires a contact email)")

    for name, url in apis:
        try:
            r = http_get(url, timeout=10)
            if r.status_code == 200:
                click.echo(f"  [OK]   {name:<15} : Reachable (HTTP 200)")
            else:
                click.echo(f"  [INFO] {name:<15} : Returned HTTP {r.status_code}")
        except requests.RequestException as e:
            # A probe failure is the diagnostic's finding; show it and continue.
            click.echo(f"  [FAIL] {name:<15} : Connection error ({e})")

    # 3. SciHub Mirrors
    click.echo("\n[3/4] Testing SciHub Mirrors...")
    dm = DomainManager()
    domains = dm.list_domains()
    if domains:
        click.echo(f"  Available mirrors in DB: {len(domains)}")
        for d in domains[:3]:
            click.echo(f"    - {d['url']}")
    else:
        click.echo("  ! No cached mirrors. Run 'vestigare update-domains'")

    # 4. Configuration & Environment
    click.echo("\n[4/4] Checking Environment Variables...")
    click.echo(f"  ANNAS_KEY         : {'Set' if os.environ.get('ANNAS_KEY') else 'Not Set'}")
    try:
        ads.get_ads_token()
        ads_token_status = "Set"
    except RuntimeError:
        ads_token_status = "Not Set"
    click.echo(f"  ADS_API_TOKEN/ADS_TOKEN : {ads_token_status}")
    # The proxy URL can carry user:password credentials; report presence only.
    click.echo(f"  HTTP_PROXY        : {'Set' if os.environ.get('HTTP_PROXY') else 'Not Set'}")

    click.echo("\nDiagnostics complete.\n")

@cli.command()
@click.option("--proxy", default=None, help="Proxy URL (e.g., socks5://127.0.0.1:9050)")
@click.option("--min-priority", default=0.0, type=float, help="Filter minimum priority")
@click.pass_context
def update_domains(ctx, proxy, min_priority):
    """Crawl and update live working SciHub mirrors in local database."""
    if proxy:
        from vestigare.providers.http import set_proxy
        set_proxy(proxy)

    click.echo("Updating SciHub domains...")
    dm = DomainManager()
    dm.update_domains()

    domains = dm.list_domains(min_priority=min_priority)
    click.echo(f"Updated. {len(domains)} domains available.")
    for d in domains[:10]:
        click.echo(f"  {d['url']} (priority: {d['priority']:.2f})")
    if len(domains) > 10:
        click.echo(f"  ... and {len(domains) - 10} more")
