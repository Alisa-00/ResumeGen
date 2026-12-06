"""
resume/sections/education.py
Education section: degrees and schools.

origin["education"] = [{"origin_id", <FIELDS>}]          (all library rows)
main section        = {"kind": "education", "enabled", "items": [{"uid", "origin_id", <FIELDS>}]}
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
    pick,
    s,
)

if TYPE_CHECKING:
    from db.database import Database

FIELDS = (
    "degree",
    "school",
    "school_url",
    "location",
    "field",
    "gpa",
    "is_ongoing",
    "start_date",
    "end_date",
)


def snapshot(db: Database, profile_id: int | None) -> dict:
    return {"education": [{"origin_id": e["id"], **pick(e, FIELDS)} for e in db.get_education()]}


def node_from_origin(row: dict) -> dict:
    return {"uid": new_uid(), "origin_id": row.get("origin_id"), **main_fields(row, FIELDS)}


def initial(origin: dict, ctx: dict) -> dict:
    return {
        "kind": "education",
        "enabled": True,
        "items": [node_from_origin(e) for e in origin.get("education") or []],
    }


def to_view(section: dict, style: dict) -> dict:
    return {
        "education": [
            {
                "degree": s(e.get("degree")),
                "field": s(e.get("field")),
                "school": s(e.get("school")),
                "school_url": s(e.get("school_url")),
            }
            for e in section.get("items") or []
        ]
    }


def items(section: dict) -> Iterator[ItemRef]:
    for node in section.get("items") or []:
        yield EDUCATION, node, None


def label(node: dict) -> str:
    return f"{node.get('degree') or ''} — {node.get('school') or ''}"


def _write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    return db.upsert_education(
        node.get("degree") or "",
        node.get("school") or "",
        node.get("school_url") or "",
        node.get("location") or "",
        node.get("field") or "",
        node.get("gpa") or "",
        bool(node.get("is_ongoing")),
        node.get("start_date") or None,
        node.get("end_date") or None,
        id=node["origin_id"] if exists else None,
    )


EDUCATION = list_item_type(
    "education", "education", "SELECT * FROM education WHERE id=?", FIELDS,
    lambda node: f"Education: {label(node)}", _write,
)

KIND = SectionKind(
    kind="education",
    label="Education",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
)
