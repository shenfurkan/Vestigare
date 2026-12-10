"""Vestigare: independent literature discovery, source acquisition and reading.

Provides a unified high-level Python API and CLI tool to discover, resolve,
and download academic PDFs across Open Access repositories, digital archives,
and publisher gateways, plus original LaTeX sources from arXiv.

Example:
    >>> import vestigare
    >>> pdf_path = vestigare.download("10.1038/s41586-020-2649-2", output_dir="./papers")
    >>> print(pdf_path)
"""

from typing import List

__version__: str = "0.1.0"

_EXPORT_MODULES = {
    "classify_target": "acquisition.download", "download": "acquisition.download",
    "download_latex_source": "acquisition.latex", "download_latex_artifact": "acquisition.latex",
    "PaperResolver": "acquisition.resolver", "PaperNotFoundError": "acquisition.resolver",
    "call_sciverse": "providers.sciverse", "create_sciverse_client": "providers.sciverse",
    "get_sciverse_token": "providers.sciverse", "search_literature": "discovery.search",
    "resume_literature": "discovery.search", "literature_providers": "requests.context",
}


def __getattr__(name):
    """Load the canonical public object only when that capability is requested."""
    from importlib import import_module

    if name not in _EXPORT_MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{_EXPORT_MODULES[name]}", __name__), name)
    globals()[name] = value
    return value

__all__: List[str] = [
    "download",
    "download_latex_source",
    "download_latex_artifact",
    "call_sciverse",
    "create_sciverse_client",
    "get_sciverse_token",
    "search_literature",
    "resume_literature",
    "literature_providers",
    "classify_target",
    "PaperResolver",
    "PaperNotFoundError",
    "__version__",
]
