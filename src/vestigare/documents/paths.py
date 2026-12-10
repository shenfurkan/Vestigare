import os
import re
from pathlib import Path
from pathvalidate import sanitize_filename as _sanitize_filename



def sanitize_filename(title: str, doi: str = None) -> str:
    if not title or title.upper() == 'UNKNOWN_TITLE':
        if doi:
            return doi.replace('/', '_')
        return 'unknown_paper'

    sanitized = _sanitize_filename(title, replacement_text='_')
    sanitized = re.sub(r'_+', '_', sanitized)
    sanitized = sanitized.strip('_')

    if len(sanitized) > 200:
        sanitized = sanitized[:200]

    if not sanitized:
        sanitized = doi.replace('/', '_') if doi else 'unknown_paper'

    return sanitized

def ensure_unique(filepath: str, *, reserve: bool = True) -> str:
    """Return a free path beside ``filepath`` (``name_1.ext``, ``name_2.ext``, ...).

    With ``reserve`` the path is created empty and exclusively (``O_EXCL``), so two
    concurrent batch workers can never both receive it and overwrite each other's
    file; the caller then writes into it. ``reserve=False`` only checks existence,
    for a directory the caller publishes by rename.
    """
    base, ext = os.path.splitext(filepath)
    counter = 0
    while True:
        candidate = filepath if counter == 0 else f"{base}_{counter}{ext}"
        counter += 1
        if not reserve:
            if not os.path.exists(candidate):
                return candidate
            continue
        try:
            os.close(os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
        except FileExistsError:
            continue
        return candidate

def ensure_dir(path: str) -> str:
    d = Path(path)
    d.mkdir(parents=True, exist_ok=True)
    return str(d)
