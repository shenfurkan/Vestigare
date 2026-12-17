import os

import click

from vestigare.cli.core import cli
from vestigare.config import CREDENTIAL_NAMES, CREDENTIALS_FILE, save_credentials, stored_credentials


@cli.command()
@click.option("--status", is_flag=True, help="Only show which keys are set and where from.")
@click.pass_context
def login(ctx, status):
    """Ask for API keys once and keep them, readable by you only, in ~/.vestigare."""
    stored = stored_credentials()
    if not status:
        values = dict(stored)
        for name in CREDENTIAL_NAMES:
            hint = "saved; Enter keeps it" if name in stored else "Enter skips"
            value = click.prompt(f"{name} ({hint})", default="", show_default=False, hide_input=True).strip()
            if value:
                values[name] = value
        save_credentials(values)
        click.echo(f"Saved to {CREDENTIALS_FILE}")
        stored = values
    # The command group copied saved keys into the environment; those are not exported ones.
    exported = {name for name in CREDENTIAL_NAMES if os.environ.get(name)} - ctx.obj["stored_credentials"]
    for name in CREDENTIAL_NAMES:
        source = "environment" if name in exported else "saved" if name in stored else "not set"
        click.echo(f"  {name:<26} {source}")
