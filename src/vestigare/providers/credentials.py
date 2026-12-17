import os
from typing import Optional
from vestigare.config import load_stored_credentials


def get_semantic_scholar_api_key() -> Optional[str]:
    """Read the exported S2 API key, then the keys saved by ``vestigare login``."""
    token = os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or os.environ.get("S2_API_KEY")
    if not token:
        load_stored_credentials()
        token = os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or os.environ.get("S2_API_KEY")
    return token

def get_core_api_key() -> Optional[str]:
    """Read the exported CORE key, then the keys saved by ``vestigare login``."""
    token = os.environ.get("CORE_API_KEY")
    if not token:
        load_stored_credentials()
        token = os.environ.get("CORE_API_KEY")
    return token
