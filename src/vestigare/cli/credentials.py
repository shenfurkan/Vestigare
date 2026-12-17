import asyncio
import os

import click
import requests

from vestigare.cli.core import cli
from vestigare.config import CREDENTIAL_NAMES, CREDENTIALS_FILE, save_credentials, stored_credentials

CHECK_TIMEOUT_SECONDS = 20


def _bearer_get(url, token, **params):
    return requests.get(url, params=params, headers={"Authorization": f"Bearer {token}"},
                        timeout=CHECK_TIMEOUT_SECONDS).status_code


def _check_scix(token):
    from vestigare.providers.ads import ADS_SEARCH_API
    return _bearer_get(ADS_SEARCH_API, token, q="bibcode:2021MNRAS.500.5088C", rows=1, fl="bibcode") == 200


def _check_mineru(token):
    from vestigare.conversion.api import MINERU_DEFAULT_API_URL
    # An unknown batch id is answered 200 for a valid key and 401 for an invalid one; no job starts.
    url = f"{MINERU_DEFAULT_API_URL}/v4/extract-results/batch/00000000-0000-0000-0000-000000000000"
    return _bearer_get(url, token) == 200


def _check_sciverse(token):
    from vestigare.providers.sciverse import call_sciverse
    try:
        asyncio.run(call_sciverse("list_catalog", token=token, timeout=CHECK_TIMEOUT_SECONDS))
    except Exception as error:  # the SDK raises its HTTP client's status error
        if getattr(getattr(error, "response", None), "status_code", None) in (401, 403):
            return False
        raise
    return True


PROVIDERS = {
    "SCIX_API_TOKEN": ("SciX/ADS", "https://scixplorer.org/user/settings/token", _check_scix),
    "SCIVERSE_API_TOKEN": ("Sciverse", "https://sciverse.space", _check_sciverse),
    "MINERU_API_TOKEN": ("MinerU", "https://mineru.net/apiManage/token", _check_mineru),
}


def _check(name, token):
    """True or False from the provider, or the error text when it cannot be reached."""
    label, _url, check = PROVIDERS[name]
    click.echo(f"  Checking with {label}...", nl=False)
    try:
        valid = check(token)
    except Exception as error:  # the provider call is the boundary; its failure is reported
        click.echo(" could not reach it.")
        return f"{type(error).__name__}: {error}"
    click.echo(" accepted." if valid else " rejected.")
    return valid


@cli.command()
@click.option("--status", is_flag=True, help="Only show which keys are set and where from.")
@click.pass_context
def login(ctx, status):
    """Save your API keys once, checking each with its provider."""
    exported = {name for name in CREDENTIAL_NAMES if os.environ.get(name)} - ctx.obj["stored_credentials"]
    stored = stored_credentials()
    if status:
        for name in CREDENTIAL_NAMES:
            source = "environment" if name in exported else "saved" if name in stored else "not set"
            click.echo(f"  {PROVIDERS[name][0]:<9} {name:<20} {source}")
        return
    for name in CREDENTIAL_NAMES:
        label, url, _check_function = PROVIDERS[name]
        click.echo(f"\n{label} ({name})")
        if name in exported:
            click.echo("  Set in your environment; that value is used.")
            continue
        if name in stored and _check(name, stored[name]) is True:
            click.echo("  The saved key works.")
            continue
        click.echo(f"  Get a key at {url}")
        while True:
            token = click.prompt("  Paste the key and press Enter (it stays hidden), or type skip",
                                 default="", show_default=False, hide_input=True).strip()
            if token.lower() == "skip":
                click.echo(f"  Skipped; {label} commands will not work until you run `vestigare login` again.")
                break
            if not token:
                click.echo("  Nothing was pasted. Paste the key, or type skip.")
                continue
            click.echo(f"  Received {len(token)} characters ending in ...{token[-4:]}.")
            result = _check(name, token)
            if result is False:
                click.echo("  That key was rejected. Paste it again.")
                continue
            if result is not True:
                click.echo(f"  Saved without a check ({result}).")
            stored[name] = token
            save_credentials(stored)
            click.echo("  Saved.")
            break
    if stored:
        click.echo(f"\nSaved keys are in {CREDENTIALS_FILE} (readable by you only).")
    else:
        click.echo("\nNo key saved.")
