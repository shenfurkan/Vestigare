import logging
import sys
import click
from vestigare import __version__
from vestigare.config import load_stored_credentials
from vestigare.local.click_cli import local_command



def _setup_logging(verbose: bool, quiet: bool):
    level = logging.WARNING
    if verbose:
        level = logging.DEBUG
    elif quiet:
        level = logging.ERROR
    else:
        level = logging.INFO

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s [%(levelname)-7s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    ))
    root = logging.getLogger("vestigare")
    root.setLevel(level)
    root.handlers.clear()
    root.addHandler(handler)
    root.propagate = False

@click.group(commands={"local": local_command}, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-V", "--version")
@click.option("-v", "--verbose", is_flag=True, help="Verbose debug logging")
@click.option("-q", "--quiet", is_flag=True, help="Suppress all output except errors")
@click.pass_context
def cli(ctx, verbose, quiet):
    _setup_logging(verbose, quiet)
    ctx.ensure_object(dict)
    ctx.obj["stored_credentials"] = load_stored_credentials()
    ctx.obj["verbose"] = verbose
    ctx.obj["quiet"] = quiet

def main():
    cli()
