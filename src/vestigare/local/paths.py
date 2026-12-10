"""Explicit reference-root confinement and bounded, non-following discovery."""

import os
from pathlib import Path

MAX_FILES = 20000
MAX_TEXT_BYTES = 32 * 1024 * 1024
_FORBIDDEN = {"blind_custody", "blind", "candidate", "rnaas", "__pycache__", "build"}


def _forbidden(path):
    return any(part.startswith(".") or part.lower() in _FORBIDDEN for part in path.parts)


class SourceRoots:
    """Confine all content reads, including metadata links, to selected roots."""

    def __init__(self, roots, base):
        self.base = Path(base).absolute()
        self.roots = []
        for value in roots:
            path = Path(value)
            path = path if path.is_absolute() else self.base / path
            if ".." in path.parts or _forbidden(path):
                raise ValueError(f"Unsafe reference root: {value}")
            if any(p.is_symlink() for p in (path, *path.parents)):
                raise ValueError(f"Symlink reference root is not allowed: {value}")
            path = path.resolve()
            if path == self.base or path == path.parent:
                raise ValueError("Select a specific reference root, not the entire workspace or filesystem")
            if not path.exists():
                raise FileNotFoundError(f"Reference root is missing: {path}")
            if path not in self.roots:
                self.roots.append(path)
        if not self.roots:
            raise ValueError("At least one explicit reference root is required")

    def checked(self, value):
        path = Path(value)
        path = path if path.is_absolute() else self.base / path
        if ".." in path.parts or _forbidden(path):
            raise ValueError(f"Unsafe reference path: {value}")
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError(f"Symlink reference path is not allowed: {value}")
        path = path.resolve()
        if not any(path == root or (root.is_dir() and path.is_relative_to(root)) for root in self.roots):
            raise ValueError(f"Reference path is outside selected roots: {value}")
        return path

    def discover(self):
        files = set()
        visited = 0
        for root in self.roots:
            if root.is_file():
                files.add(self.checked(root))
                continue
            for directory, dirs, names in os.walk(root, followlinks=False):
                # Directories count toward the bound too, so a tree of empty
                # directories cannot be walked without limit.
                visited += 1
                if visited > MAX_FILES:
                    raise ValueError("Reference discovery bound exceeded; select smaller roots")
                dirs[:] = sorted(name for name in dirs if not _forbidden(Path(name))
                                 and not (Path(directory) / name).is_symlink())
                for name in sorted(names):
                    visited += 1
                    if visited > MAX_FILES:
                        raise ValueError("Reference discovery bound exceeded; select smaller roots")
                    path = Path(directory) / name
                    if not _forbidden(Path(name)) and not path.is_symlink():
                        files.add(self.checked(path))
        return sorted(files)

    def recorded(self, value, *, directory=None):
        """Resolve documented relative metadata links, never an unbounded search."""
        path = Path(value)
        path = path if path.is_absolute() else (self.base if directory is None else directory) / path
        if _forbidden(Path(*(part for part in path.parts if part not in {".", ".."}))):
            raise ValueError(f"Unsafe recorded reference path: {value}")
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError(f"Symlink recorded reference path is not allowed: {value}")
        return self.checked(Path(os.path.abspath(path)))

    def text(self, value):
        path = self.checked(value)
        before = signature(path)
        if before[0] > MAX_TEXT_BYTES:
            raise ValueError(f"Reference text exceeds {MAX_TEXT_BYTES} bytes: {path}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES or before != signature(path):
            raise RuntimeError(f"Reference changed while reading: {path}")
        return raw.decode("utf-8"), before


def signature(path):
    """Stat-based stale-read detection, not document identity or a new digest."""
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino
