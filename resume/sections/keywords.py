"""
resume/sections/keywords.py
Skills / keywords section: an ordered list of keyword names.

origin["keywords"]            = [{"origin_id", "name"}]   (every keyword, by name)
origin["profile_keyword_ids"] = [ids]                     (the profile's keywords)
main section                  = {"kind": "keywords", "enabled",
                                 "items": [{"origin_id", "name"}]}
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from resume.sections._base import ItemRef, ItemType, SectionKind, by_origin_id, pick, s

if TYPE_CHECKING:
    from db.database import Database


def snapshot(db: Database, profile_id: int | None) -> dict:
    profile_ids = [k["id"] for k in db.get_profile_keywords(profile_id)] if profile_id else []
    return {
        "keywords": [{"origin_id": k["id"], "name": k["name"]} for k in db.get_keywords()],
        "profile_keyword_ids": profile_ids,
    }


def nodes_for(origin: dict, ids: list[int]) -> list[dict]:
    """Keyword nodes for ``ids`` (unknown ids are dropped, order is kept)."""
    pool = origin.get("keywords") or []
    found = (by_origin_id(pool, i) for i in ids)
    return [{"origin_id": k["origin_id"], "name": k["name"]} for k in found if k]


def initial(origin: dict, ctx: dict) -> dict:
    """Profile keywords, then the step-1 extras, without duplicates.

    The profile ids go through a set first: that is the order the pre-1.0
    editor showed them in, and existing resumes were laid out with it.
    """
    profile_ids = list({i for i in origin.get("profile_keyword_ids") or []})
    ids = list(dict.fromkeys(profile_ids + list(ctx.get("extra_kw_ids") or [])))
    return {"kind": "keywords", "enabled": True, "items": nodes_for(origin, ids)}


def to_view(section: dict, style: dict) -> dict:
    return {"keywords": [s(k.get("name")) for k in section.get("items") or []]}


def items(section: dict) -> Iterator[ItemRef]:
    for node in section.get("items") or []:
        yield KEYWORD, node, None


def _origin(origin: dict, node: dict, parent: dict | None) -> dict | None:
    row = by_origin_id(origin.get("keywords"), node.get("origin_id"))
    return pick(row, ("name",)) if row else None


def _set_origin(origin: dict, node: dict, parent: dict | None, fields: dict) -> None:
    pool = origin.setdefault("keywords", [])
    row = by_origin_id(pool, node.get("origin_id"))
    if row:
        row.update(fields)
    else:
        pool.append({"origin_id": node.get("origin_id"), **fields})


def _library(db: Database, node: dict, parent: dict | None) -> dict | None:
    row = db.fetch_one("SELECT name FROM keyword WHERE id=?", (node.get("origin_id"),))
    return pick(row, ("name",)) if row else None


# Not editable in the resume, so never promoted; Refresh still follows renames.
KEYWORD = ItemType(
    name="keyword",
    fields=("name",),
    label=lambda node: f"Keyword: {node.get('name') or ''}",
    origin_fields=_origin,
    set_origin=_set_origin,
    library_fields=_library,
)

KIND = SectionKind(
    kind="keywords",
    label="Skills / Keywords",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
    item_uids=False,
)
