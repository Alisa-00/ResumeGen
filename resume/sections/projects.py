"""
resume/sections/projects.py
Projects section: name, link, dates and description.

origin["projects"] = [{"origin_id", <FIELDS>, "keyword_ids"}]
main section       = {"kind": "projects", "enabled", "items": [{"uid", "origin_id", <FIELDS>}]}
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from resume.sections._base import (
    ItemRef,
    SectionKind,
    dates,
    list_item_type,
    main_fields,
    new_uid,
    pick,
    s,
)

if TYPE_CHECKING:
    from db.database import Database

FIELDS = ("name", "link", "start_date", "end_date", "is_ongoing", "text")


def snapshot(db: Database, profile_id: int | None) -> dict:
    return {
        "projects": [
            {"origin_id": p["id"], **pick(p, FIELDS),
             "keyword_ids": db.get_project_keywords(p["id"])}
            for p in db.get_projects()
        ]
    }


def node_from_origin(row: dict) -> dict:
    return {"uid": new_uid(), "origin_id": row.get("origin_id"), **main_fields(row, FIELDS)}


def initial(origin: dict, ctx: dict) -> dict:
    return {
        "kind": "projects",
        "enabled": True,
        "items": [node_from_origin(p) for p in origin.get("projects") or []],
    }


def to_view(section: dict, style: dict) -> dict:
    fmt = style.get("date_format") or "YYYY"
    return {
        "projects": [
            {
                "name": s(p.get("name")),
                "link": s(p.get("link")),
                "text": s(p.get("text")),
                **dates(p, fmt),
            }
            for p in section.get("items") or []
        ]
    }


def items(section: dict) -> Iterator[ItemRef]:
    for node in section.get("items") or []:
        yield PROJECT, node, None


def _write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    return db.upsert_project(
        node.get("name") or "",
        node.get("link") or "",
        node.get("start_date") or None,
        node.get("end_date") or None,
        bool(node.get("is_ongoing")),
        node.get("text") or "",
        id=node["origin_id"] if exists else None,
    )


PROJECT = list_item_type(
    "project", "projects", "SELECT * FROM project WHERE id=?", FIELDS,
    lambda node: f"Project: {node.get('name') or ''}", _write,
)

KIND = SectionKind(
    kind="projects",
    label="Projects",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
)
