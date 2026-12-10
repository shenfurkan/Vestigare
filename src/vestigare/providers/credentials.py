import os
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
import vestigare.providers.ads as ads



SEMANTIC_SCHOLAR_DEFAULT_DOTENV_PATH = ads.DEFAULT_DOTENV_PATH

def get_semantic_scholar_api_key(dotenv_path: Optional[Path] = None) -> Optional[str]:
    """Read the exported S2 API key, then the repository-root ``.env``."""
    token = os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or os.environ.get("S2_API_KEY")
    if not token:
        load_dotenv(
            dotenv_path=dotenv_path or SEMANTIC_SCHOLAR_DEFAULT_DOTENV_PATH,
            override=False,
        )
        token = os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or os.environ.get("S2_API_KEY")
    return token

def get_core_api_key(dotenv_path: Optional[Path] = None) -> Optional[str]:
    """Read the exported CORE key, then the repository-root ``.env``."""
    token = os.environ.get("CORE_API_KEY")
    if not token:
        load_dotenv(
            dotenv_path=dotenv_path or SEMANTIC_SCHOLAR_DEFAULT_DOTENV_PATH,
            override=False,
        )
        token = os.environ.get("CORE_API_KEY")
    return token
