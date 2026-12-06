"""
version.py
Single source of truth for the application / database schema version.

The version is (major, minor). It is stamped into every synced snapshot and
into the SQLite file itself (PRAGMA user_version) so that the version travels
with the data. See AGENTS.md / the sync module for how this gates syncing.
"""

from __future__ import annotations

# (major, minor) — bump minor for backward-compatible schema additions,
# bump major for changes that are NOT safe to share with older clients.
APP_VERSION: tuple[int, int] = (1, 0)

# user_version is a single signed 32-bit int in SQLite. We pack major/minor as
# major * 1000 + minor, which leaves plenty of headroom for both fields.
_MINOR_BASE = 1000
_MAX_PACKED = 2**31 - 1


def _check(version: tuple[int, int]) -> tuple[int, int]:
    major, minor = version
    if major < 0 or not 0 <= minor < _MINOR_BASE:
        raise ValueError(f"invalid version {version!r}: need major >= 0, 0 <= minor < {_MINOR_BASE}")
    return major, minor


def encode_version(version: tuple[int, int]) -> int:
    """Pack a (major, minor) tuple into a single int for PRAGMA user_version."""
    major, minor = _check(version)
    packed = major * _MINOR_BASE + minor
    if packed > _MAX_PACKED:
        raise ValueError(f"version {version!r} does not fit in PRAGMA user_version (32-bit)")
    return packed


def decode_version(packed: int) -> tuple[int, int]:
    """Unpack an int produced by encode_version back into (major, minor)."""
    if not 0 <= packed <= _MAX_PACKED:
        raise ValueError(f"invalid packed version {packed!r}")
    return divmod(packed, _MINOR_BASE)


def version_str(version: tuple[int, int]) -> str:
    """Human-readable 'major.minor' form, e.g. (0, 1) -> '0.1'."""
    major, minor = _check(version)
    return f"{major}.{minor}"


def is_compatible(local: tuple[int, int], remote: tuple[int, int]) -> bool:
    """
    True if a snapshot at ``remote`` may be adopted by a client at ``local``.

    Rule: same major, and remote minor must be >= local minor (never downgrade,
    never cross a major boundary).
    """
    return remote[0] == local[0] and remote[1] >= local[1]
