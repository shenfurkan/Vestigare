"""Thin Click registration; the shared offline argparse dispatcher owns behavior."""

import click

from vestigare.local.cli import run_local


@click.command("local", add_help_option=False, context_settings={"ignore_unknown_options": True})
@click.argument("arguments", nargs=-1, type=click.UNPROCESSED)
def local_command(arguments):
    """Offline reference catalog/search/read; no network or uploads."""
    run_local(arguments)
