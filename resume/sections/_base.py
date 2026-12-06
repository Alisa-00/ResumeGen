"""
resume/sections/_base.py
Shared types and helpers for the section-kind registry (Qt-free).

A *section kind* (contact, experience, ...) knows how to snapshot its library
rows into a document's ``origin``, build the default ``main`` section, and turn
a ``main`` section into the slice of the Typst view model that
the built-in template (templates/typst/default/) reads.

An *item type* (an experience header, one bullet, a website, ...) is one node
that can be reset to its origin copy or promoted ("saved to library"). Item
types are found by ``(kind, origin_id)``; a bullet within its parent experience.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from templates.templates import format_date

if TYPE_CHECKING:
    from db.database import Database

# (item type, node, parent node or None)
ItemRef = tuple["ItemType", dict, "dict | None"]


def new_uid() -> str:
    """Stable identity of a main node (widget binding, reset)."""
    return uuid.uuid4().hex


def s(value) -> str:
    """None-safe str() for view-model strings."""
    return "" if value is None else str(value)


def main_value(value):
    """Library value as stored in a main node: NULL becomes ''. Containers
    (a style's layout / files) are copied, never shared with origin."""
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    return "" if value is None else value


def dates(item: dict, fmt: str) -> dict:
    """Formatted start/end/ongoing for an entry's date range."""
    return {
        "start": format_date(item.get("start_date"), fmt),
        "end": format_date(item.get("end_date"), fmt),
        "ongoing": bool(item.get("is_ongoing")),
    }


def same(a, b) -> bool:
    """Field equality where NULL and '' are the same value."""
    return main_value(a) == main_value(b)


def by_origin_id(nodes: list[dict] | None, origin_id) -> dict | None:
    """The node with this origin_id (None for a null id or no match)."""
    if origin_id is None:
        return None
    return next((n for n in nodes or [] if n.get("origin_id") == origin_id), None)


def pick(row: dict, fields: tuple[str, ...]) -> dict:
    return {f: row.get(f) for f in fields}


def main_fields(row: dict, fields: tuple[str, ...]) -> dict:
    return {f: main_value(row.get(f)) for f in fields}


@dataclass(frozen=True)
class ItemType:
    """One resettable / promotable node type.

    origin_fields(origin, node, parent) -> the origin copy of the node's own
        fields (node shape), or None when the origin has no such row.
    set_origin(origin, node, parent, fields) -> update (or add) that origin row.
    library_fields(db, node, parent) -> the live library row in node shape,
        or None when it was deleted.
    write_library(db, node, parent, exists) -> write the node's fields to the
        library (UPDATE, or INSERT when ``exists`` is False); returns the row id.
    """

    name: str
    fields: tuple[str, ...]
    label: Callable[[dict], str]
    origin_fields: Callable[[dict, dict, dict | None], dict | None]
    set_origin: Callable[[dict, dict, dict | None, dict], None]
    library_fields: Callable[[Database, dict, dict | None], dict | None]
    write_library: Callable[[Database, dict, dict | None, bool], int] | None = None
    id_field: str | None = "origin_id"  # None: a singleton with no library id (style)
    can_recreate: bool = True

    @property
    def can_promote(self) -> bool:
        return self.write_library is not None

    def origin_id(self, node: dict):
        return node.get(self.id_field) if self.id_field else None

    def has_origin(self, node: dict) -> bool:
        """True when the node is tied to an origin row (reset / promote apply)."""
        return self.id_field is None or node.get(self.id_field) is not None

    def own_fields(self, node: dict) -> dict:
        return {f: node.get(f) for f in self.fields}


@dataclass(frozen=True)
class SectionKind:
    """One resume section kind. See the module docstring."""

    kind: str
    label: str
    snapshot: Callable[[Database, int | None], dict]  # -> {origin key: value}
    initial: Callable[[dict, dict], dict]  # (origin, ctx) -> main section
    to_view: Callable[[dict, dict], dict]  # (main section, style) -> view slice
    items: Callable[[dict], Iterator[ItemRef]]  # (main section) -> its nodes
    item_uids: bool = True  # main item nodes carry a uid (keywords do not)


def list_item_type(
    name: str,
    origin_key: str,
    select_sql: str,
    fields: tuple[str, ...],
    label: Callable[[dict], str],
    write_library: Callable[[Database, dict, dict | None, bool], int],
) -> ItemType:
    """Item type for a flat list in origin[origin_key] backed by one table.

    ``select_sql`` reads one library row by id (``... WHERE id=?``).
    """

    def origin_fields(origin: dict, node: dict, parent: dict | None) -> dict | None:
        row = by_origin_id(origin.get(origin_key), node.get("origin_id"))
        return pick(row, fields) if row else None

    def set_origin(origin: dict, node: dict, parent: dict | None, values: dict) -> None:
        rows = origin.setdefault(origin_key, [])
        row = by_origin_id(rows, node.get("origin_id"))
        if row:
            row.update(values)
        else:
            rows.append({"origin_id": node.get("origin_id"), **values})

    def library_fields(db: Database, node: dict, parent: dict | None) -> dict | None:
        row = db.fetch_one(select_sql, (node.get("origin_id"),))
        return pick(row, fields) if row else None

    return ItemType(
        name=name,
        fields=fields,
        label=label,
        origin_fields=origin_fields,
        set_origin=set_origin,
        library_fields=library_fields,
        write_library=write_library,
    )


# ── item operations (reset / diff) ──────────────────────────────────────


def diff(item_type: ItemType, node: dict, origin: dict, parent: dict | None = None) -> bool:
    """True when the node was modified in this resume (differs from origin)."""
    if not item_type.has_origin(node):
        return False
    base = item_type.origin_fields(origin, node, parent)
    if base is None:
        return False
    return any(not same(node.get(f), base.get(f)) for f in item_type.fields)


def reset(item_type: ItemType, node: dict, origin: dict, parent: dict | None = None) -> dict:
    """Restore the node's own fields from origin, in place. Returns the node."""
    base = item_type.origin_fields(origin, node, parent)
    if base is not None:
        node.update({f: main_value(base.get(f)) for f in item_type.fields})
    return node


def ensure_uids(nodes: list[dict], children: str | None = None) -> None:
    """Give every node (and its ``children`` list) a uid if it lacks one."""
    for node in nodes:
        node.setdefault("uid", new_uid())
        if children:
            ensure_uids(node.get(children) or [])
