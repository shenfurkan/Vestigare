"""Assemble the public command group from its leaf command modules."""

from vestigare.cli.core import cli
from vestigare.cli import acquisition, ads, credentials, diagnostics, paper, sciverse  # noqa: F401

__all__ = ["cli"]
