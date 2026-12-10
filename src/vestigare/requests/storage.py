"""Atomic, process-locked storage for resumable literature requests.

This is operational storage, not a scientific evidence or validation gate.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile


class LiteratureRequestBusy(RuntimeError):
    """Another process owns the same literature request."""


def read_json(path: Path) -> dict:
    """Read a record without replacing corrupt or incompatible operator data."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot read literature record: {path}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"Literature record must be a JSON object: {path}")
    return value


def write_json(path: Path, value: dict) -> None:
    """Publish a complete JSON record atomically; never persist credentials."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


@contextmanager
def request_lock(directory: Path):
    """Hold a nonblocking OS lock, released even if the owning process dies.

    Lock files are retained: deleting an open lock file would let another
    process lock a different inode and duplicate the same remote request.
    """
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".request.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            if stream.seek(0, os.SEEK_END) == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise LiteratureRequestBusy(f"Literature request is busy: {directory}") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise LiteratureRequestBusy(f"Literature request is busy: {directory}") from exc
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
