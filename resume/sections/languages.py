"""
resume/sections/languages.py
Languages section: language name and proficiency.

origin["languages"] = [{"origin_id", "name", "proficiency_level", "sort_order"}]
main section        = {"kind": "languages", "enabled",
                       "items": [{"uid", "origin_id", "name", "proficiency_level"}]}
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from resume.sections._base import (
    ItemRef,
    SectionKind,
    list_item_type,
    main_fields,
    new_uid,
    s,
)

if TYPE_CHECKING:
    from db.database import Database

FIELDS = ("name", "proficiency_level")


def snapshot(db: Database, profile_id: int | None) -> dict:
    return {
        "languages": [
            {"origin_id": l["id"], "name": l["name"],
             "proficiency_level": l["proficiency_level"], "sort_order": l.get("sort_order")}
            for l in db.get_languages()
        ]
    }


def node_from_origin(row: dict) -> dict:
    return {"uid": new_uid(), "origin_id": row.get("origin_id"), **main_fields(row, FIELDS)}


def initial(origin: dict, ctx: dict) -> dict:
    return {
        "kind": "languages",
        "enabled": True,
        "items": [node_from_origin(l) for l in origin.get("languages") or []],
    }


def to_view(section: dict, style: dict) -> dict:
    return {
        "languages": [
            {"name": s(l.get("name")), "level": s(l.get("proficiency_level"))}
            for l in section.get("items") or []
        ]
    }


def items(section: dict) -> Iterator[ItemRef]:
    for node in section.get("items") or []:
        yield LANGUAGE, node, None


def _write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    name, level = node.get("name") or "", node.get("proficiency_level") or ""
    if not exists:
        return db.upsert_language(name, level)
    row = db.fetch_one("SELECT sort_order FROM language WHERE id=?", (node["origin_id"],))
    return db.upsert_language(name, level, id=node["origin_id"], sort_order=row["sort_order"])


LANGUAGE = list_item_type(
    "language", "languages", "SELECT * FROM language WHERE id=?", FIELDS,
    lambda node: f"Language: {node.get('name') or ''}", _write,
)

KIND = SectionKind(
    kind="languages",
    label="Languages",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
)
