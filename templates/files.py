"""
templates/files.py
A template's Typst source files: validation, the offline guard, the built-in
files, and materializing a file set on disk for the compiler (Qt-free).

A template's ``files`` is ``{relative path: source}`` with ENTRY required, or
None for the built-in template (templates/typst/default/). Typst compiles from
a path (pdf/typst_engine.py), so a custom file set is written once to a
per-user cache directory named after its content hash. Only template source
goes there, never resume data (that reaches Typst through sys.inputs).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ENTRY = "main.typ"
MAX_FILES = 20
MAX_FILE_BYTES = 256 * 1024
ALLOWED_SUFFIXES = (".typ", ".json", ".yaml", ".yml", ".csv", ".txt")
CACHE_KEEP = 20  # most recently used file sets kept on disk
BUILTIN_DIR = Path(__file__).resolve().parent / "typst" / "default"

_NAME = re.compile(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*\.[a-z]+$")
_PACKAGE = re.compile(r'"@[a-z0-9_-]+/')
_STALE_TMP_S = 3600
OFFLINE_MESSAGE = (
    "Typst packages are downloaded from the internet. Templates must be "
    "self-contained: copy the code you need into a template file."
)


class OfflineError(ValueError):
    """A template imports a Typst package (which would be downloaded)."""

    def __init__(self, file: str, line: int):
        super().__init__(f"{file}:{line}: {OFFLINE_MESSAGE}")
        self.file = file
        self.line = line


# ── validation ───────────────────────────────────────────────────────────


def validate_name(name: object) -> None:
    """Raise ValueError unless ``name`` is a safe relative template file path."""
    if not isinstance(name, str) or not _NAME.match(name):
        raise ValueError(
            f"invalid template file name {name!r}: use letters, digits, '-', '_' and "
            "'/' folders, ending in an extension (e.g. parts/header.typ)"
        )
    if not name.endswith(ALLOWED_SUFFIXES):
        raise ValueError(f"template file {name!r} must end in one of "
                         f"{', '.join(ALLOWED_SUFFIXES)}")


def validate_files(files: object) -> None:
    """Raise ValueError (naming the offending file) unless ``files`` is a valid
    template file set: a dict of str -> str with ENTRY, safe names, at most
    MAX_FILES files of at most MAX_FILE_BYTES (UTF-8) each."""
    if not isinstance(files, dict):
        raise ValueError(f"template files must be an object, not {type(files).__name__}")
    if ENTRY not in files:
        raise ValueError(f"a template needs a {ENTRY} file")
    if len(files) > MAX_FILES:
        raise ValueError(f"a template has at most {MAX_FILES} files ({len(files)} given)")
    for name, source in files.items():
        validate_name(name)
        if not isinstance(source, str):
            raise ValueError(f"template file {name!r} must be text, not "
                             f"{type(source).__name__}")
        try:
            size = len(source.encode("utf-8"))
        except UnicodeEncodeError as e:
            raise ValueError(f"template file {name!r} is not valid text: {e}") from None
        if size > MAX_FILE_BYTES:
            raise ValueError(f"template file {name!r} is {size // 1024} KiB "
                             f"(at most {MAX_FILE_BYTES // 1024} KiB)")


def check_offline(files: dict | None) -> None:
    """Raise OfflineError when a file imports a Typst package ("@ns/...").

    A static guard against accidents, not a sandbox: templates are the user's
    own content. Commented-out lines are ignored.
    """
    for name, source in (files or {}).items():
        if not isinstance(source, str):
            continue
        for number, line in enumerate(source.splitlines(), start=1):
            if _PACKAGE.search(line) and not line.lstrip().startswith("//"):
                raise OfflineError(name, number)


def ordered_names(files: dict) -> list[str]:
    """ENTRY first, then the other file names sorted."""
    return sorted(files, key=lambda n: (n != ENTRY, n))


# ── built-in files ───────────────────────────────────────────────────────


def builtin_files() -> dict[str, str]:
    """The built-in template's files (for "Customize source")."""
    return {
        path.relative_to(BUILTIN_DIR).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(BUILTIN_DIR.rglob("*"))
        if path.is_file() and path.suffix in ALLOWED_SUFFIXES
    }


# ── cache ────────────────────────────────────────────────────────────────


def _cache_root() -> Path:
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "resumegen"
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "resumegen"


def cache_dir() -> Path:
    """Where materialized template file sets live (created, mode 0700)."""
    path = _cache_root() / "templates"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def package_dir() -> Path:
    """An empty per-user directory given to Typst as its package path and
    package cache, so a stray package lookup never reads a system cache."""
    path = _cache_root() / "packages"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def files_hash(files: dict) -> str:
    canonical = json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def materialize(files: dict) -> Path:
    """A directory holding ``files`` (validated), shared by identical sets.

    Written to a temporary sibling first and moved into place atomically, so a
    half-written directory is never compiled. Using a directory touches it;
    creating one prunes the cache to the CACHE_KEEP most recently used.
    """
    validate_files(files)
    root = cache_dir()
    target = root / files_hash(files)
    if target.is_dir():
        os.utime(target)
        return target
    tmp = Path(tempfile.mkdtemp(prefix=".tmp-", dir=root))
    try:
        for name, source in files.items():
            path = tmp / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.write_text(source, encoding="utf-8")
        os.chmod(tmp, 0o700)
        try:
            os.replace(tmp, target)
        except OSError:
            if not target.is_dir():  # not just a concurrent writer winning the race
                raise
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    _prune(root, keep=target)
    return target


def _prune(root: Path, keep: Path) -> None:
    now = time.time()
    dirs = []
    for path in root.iterdir():
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if path.name.startswith(".tmp-"):
            if now - mtime > _STALE_TMP_S:
                shutil.rmtree(path, ignore_errors=True)
        elif path.is_dir() and path != keep:
            dirs.append((mtime, path))
    dirs.sort(reverse=True)
    for _, path in dirs[CACHE_KEEP - 1:]:
        shutil.rmtree(path, ignore_errors=True)
