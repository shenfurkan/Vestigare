import logging
import os
import json
from pathlib import Path
from typing import Dict, Any

logger = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".vestigare"
CONFIG_FILE = CONFIG_DIR / "config.json"
CREDENTIALS_FILE = CONFIG_DIR / "credentials.json"

# Keys `vestigare login` asks for; the first three are the ones the providers need most.
CREDENTIAL_NAMES = (
    "SCIX_API_TOKEN",
    "SCIVERSE_API_TOKEN",
    "MINERU_API_TOKEN",
    "CORE_API_KEY",
    "SEMANTIC_SCHOLAR_API_KEY",
    "OPENALEX_API_KEY",
)


def stored_credentials() -> Dict[str, str]:
    """Keys saved by ``vestigare login``; an exported variable of the same name wins at each use."""
    try:
        data = json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{CREDENTIALS_FILE} must hold a JSON object")
    return {name: value for name, value in data.items() if isinstance(value, str) and value.strip()}


def load_stored_credentials() -> set:
    """Fill unset environment names from the stored keys; exported values win. Returns the filled names."""
    filled = set()
    for name, value in stored_credentials().items():
        if not os.environ.get(name):
            os.environ[name] = value
            filled.add(name)
    return filled


def save_credentials(values: Dict[str, str]) -> None:
    """Write the keys readable by their owner only, replacing the file atomically."""
    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    temporary = CREDENTIALS_FILE.with_suffix(".json.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(values, handle, indent=2)
    os.replace(temporary, CREDENTIALS_FILE)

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
