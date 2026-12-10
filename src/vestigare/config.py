import logging
import os
import json
from pathlib import Path
from typing import Dict, Any

logger = logging.getLogger(__name__)


def _default_dotenv_path() -> Path:
    """Prefer the working directory's .env so retained research roots keep working."""
    local = Path.cwd() / ".env"
    return local if local.is_file() else Path(__file__).resolve().parents[2] / ".env"


DEFAULT_DOTENV_PATH = _default_dotenv_path()

CONFIG_DIR = Path.home() / ".vestigare"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "email": None,
    "oa_only": True,
    "shadow_only": False,
    "output_dir": str(Path.home() / "Downloads"),
    "use_doi_as_filename": False,
    "name_template": "{year}_{author}_{title}.pdf",
    "scihub_url": None,
    "annas_url": None,
    "annas_key": None,
    "ads_key": None,
    "proxy": None,
    "timeout": 120,
}


def _str_bool(val: Any) -> bool:
    return str(val).lower() in ("1", "true", "yes", "on")


ENV_MAP = {
    "ANNAS_KEY": "annas_key",
    "HTTP_PROXY": "proxy",
    "HTTPS_PROXY": "proxy",
    "OA_ONLY": ("oa_only", _str_bool),
    "SHADOW_ONLY": ("shadow_only", _str_bool),
    "USE_DOI_AS_FILENAME": ("use_doi_as_filename", _str_bool),
    "PAPERS_DIR": "output_dir",
    "DOMAINS_DIR": "domains_dir",
}


def load_config() -> Dict[str, Any]:
    """Loads configuration from environment variables and user configuration file."""
    config = DEFAULT_CONFIG.copy()

    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                user_conf = json.load(f)
                config.update(user_conf)
        except (OSError, ValueError, TypeError) as e:
            # Reading/parsing this file is the guarded boundary; a malformed or
            # unreadable config falls back with a visible warning.
            logger.warning("Failed to parse config.json, using default configuration: %s", e)

    for env_var, mapping in ENV_MAP.items():
        val = os.environ.get(env_var)
        if val:
            if isinstance(mapping, tuple):
                key, conv = mapping
                config[key] = conv(val)
            else:
                config[mapping] = val

    return config


def save_config(config: Dict[str, Any]):
    """Saves user configuration to ~/.vestigare/config.json"""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
