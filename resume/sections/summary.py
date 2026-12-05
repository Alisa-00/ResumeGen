"""
resume/sections/summary.py
Summary section: one paragraph, picked from a profile's summary and editable.

origin["summaries"] = [{"origin_id": profile id, "name", "summary"}]   (picker pool)
main section        = {"kind": "summary", "enabled",
                       "data": {"source_profile_id": id | None, "text": str}}
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from resume.sections._base import ItemRef, ItemType, SectionKind, by_origin_id, s

if TYPE_CHECKING:
    from db.database import Database


def snapshot(db: Database, profile_id: int | None) -> dict:
    return {
        "summaries": [
            {"origin_id": p["id"], "name": p["name"], "summary": p.get("summary")}
            for p in db.get_profiles()
        ]
    }


def pool(origin: dict) -> list[dict]:
    """Profiles that have a summary, in picker order."""
    return [p for p in origin.get("summaries") or [] if (p.get("summary") or "").strip()]


def initial(origin: dict, ctx: dict) -> dict:
    """The selected profile's summary, else the first profile that has one."""
    choices = pool(origin)
    chosen = by_origin_id(choices, ctx.get("profile_id")) or (choices[0] if choices else None)
    data = {
        "source_profile_id": chosen["origin_id"] if chosen else None,
        "text": (chosen["summary"] or "").strip() if chosen else "",
    }
    return {"kind": "summary", "enabled": True, "data": data}


def to_view(section: dict, style: dict) -> dict:
    return {"summary": s((section.get("data") or {}).get("text"))}


def items(section: dict) -> Iterator[ItemRef]:
    yield SUMMARY, section.setdefault("data", {}), None


def _origin(origin: dict, node: dict, parent: dict | None) -> dict | None:
    profile = by_origin_id(origin.get("summaries"), node.get("source_profile_id"))
    return {"text": (profile.get("summary") or "").strip()} if profile else None


def _set_origin(origin: dict, node: dict, parent: dict | None, fields: dict) -> None:
    profile = by_origin_id(origin.get("summaries"), node.get("source_profile_id"))
    if profile:
        profile["summary"] = fields.get("text")


def _library(db: Database, node: dict, parent: dict | None) -> dict | None:
    row = db.fetch_one("SELECT summary FROM profile WHERE id=?", (node.get("source_profile_id"),))
    return {"text": (row.get("summary") or "").strip()} if row else None


def _write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    if not exists:
        raise ValueError("The profile this summary came from was deleted.")
    db.update_profile_summary(node["source_profile_id"], node.get("text") or "")
    return node["source_profile_id"]


SUMMARY = ItemType(
    name="summary",
    fields=("text",),
    label=lambda node: "Summary",
    origin_fields=_origin,
    set_origin=_set_origin,
    library_fields=_library,
    write_library=_write,
    id_field="source_profile_id",
    can_recreate=False,
)

KIND = SectionKind(
    kind="summary",
    label="Summary",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
)
