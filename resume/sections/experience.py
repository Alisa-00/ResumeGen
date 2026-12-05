"""
resume/sections/experience.py
Experience section: jobs, each with its own bullet points.

origin["experience"] = [{"origin_id", <FIELDS>, "bullets": [{"origin_id", "text",
                         "sort_order", "keyword_ids"}]}]   (all library rows)
main section         = {"kind": "experience", "enabled", "items": [{"uid", "origin_id",
                         <FIELDS>, "bullets": [{"uid", "origin_id", "text"}]}]}
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from resume.sections._base import (
    ItemRef,
    ItemType,
    SectionKind,
    by_origin_id,
    dates,
    main_fields,
    new_uid,
    pick,
    s,
)

if TYPE_CHECKING:
    from db.database import Database

FIELDS = (
    "organization_name",
    "position_name",
    "organization_description",
    "organization_website",
    "location",
    "is_ongoing",
    "start_date",
    "end_date",
)


# ── snapshot / initial / view ────────────────────────────────────────────


def snapshot(db: Database, profile_id: int | None) -> dict:
    jobs = []
    for job in db.get_work_experiences():
        bullets = [
            {
                "origin_id": b["id"],
                "text": b["text"],
                "sort_order": b["sort_order"],
                "keyword_ids": db.get_bullet_point_keywords(b["id"]),
            }
            for b in db.get_bullet_points(job["id"])
        ]
        jobs.append({"origin_id": job["id"], **pick(job, FIELDS), "bullets": bullets})
    return {"experience": jobs}


def bullet_node(bullet: dict) -> dict:
    return {"uid": new_uid(), "origin_id": bullet.get("origin_id"), "text": bullet.get("text") or ""}


def node_from_origin(job: dict) -> dict:
    """A main experience (all of its bullets) copied from an origin row."""
    return {
        "uid": new_uid(),
        "origin_id": job.get("origin_id"),
        **main_fields(job, FIELDS),
        "bullets": [bullet_node(b) for b in job.get("bullets") or []],
    }


def initial(origin: dict, ctx: dict) -> dict:
    return {
        "kind": "experience",
        "enabled": True,
        "items": [node_from_origin(j) for j in origin.get("experience") or []],
    }


def to_view(section: dict, style: dict) -> dict:
    fmt = style.get("date_format") or "YYYY"
    return {
        "experiences": [
            {
                "position": s(j.get("position_name")),
                "org": s(j.get("organization_name")),
                "org_url": s(j.get("organization_website")),
                "org_desc": s(j.get("organization_description")),
                "location": s(j.get("location")),
                "bullets": [s(b.get("text")) for b in j.get("bullets") or []],
                **dates(j, fmt),
            }
            for j in section.get("items") or []
        ]
    }


def items(section: dict) -> Iterator[ItemRef]:
    for job in section.get("items") or []:
        yield EXPERIENCE, job, None
        for bullet in job.get("bullets") or []:
            yield BULLET, bullet, job


def label(job: dict) -> str:
    return f"{job.get('position_name') or ''} — {job.get('organization_name') or ''}"


# ── item: experience header ──────────────────────────────────────────────


def _job_origin(origin: dict, node: dict, parent: dict | None) -> dict | None:
    job = by_origin_id(origin.get("experience"), node.get("origin_id"))
    return pick(job, FIELDS) if job else None


def _job_set_origin(origin: dict, node: dict, parent: dict | None, fields: dict) -> None:
    jobs = origin.setdefault("experience", [])
    job = by_origin_id(jobs, node.get("origin_id"))
    if job:
        job.update(fields)
    else:
        jobs.append({"origin_id": node.get("origin_id"), **fields, "bullets": []})


def _job_library(db: Database, node: dict, parent: dict | None) -> dict | None:
    row = db.fetch_one("SELECT * FROM work_experience WHERE id=?", (node.get("origin_id"),))
    return pick(row, FIELDS) if row else None


def _job_write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    return db.upsert_work_experience(
        node.get("organization_name") or "",
        node.get("position_name") or "",
        node.get("organization_description") or "",
        node.get("organization_website") or "",
        node.get("location") or "",
        bool(node.get("is_ongoing")),
        node.get("start_date") or None,
        node.get("end_date") or None,
        id=node["origin_id"] if exists else None,
    )


EXPERIENCE = ItemType(
    name="experience",
    fields=FIELDS,
    label=lambda node: f"Experience: {label(node)}",
    origin_fields=_job_origin,
    set_origin=_job_set_origin,
    library_fields=_job_library,
    write_library=_job_write,
)


# ── item: bullet (found within its parent experience) ────────────────────


def origin_job(origin: dict, parent: dict | None) -> dict | None:
    return by_origin_id(origin.get("experience"), (parent or {}).get("origin_id"))


def _bullet_origin(origin: dict, node: dict, parent: dict | None) -> dict | None:
    bullet = by_origin_id((origin_job(origin, parent) or {}).get("bullets"), node.get("origin_id"))
    return {"text": bullet.get("text")} if bullet else None


def _bullet_set_origin(origin: dict, node: dict, parent: dict | None, fields: dict) -> None:
    job = origin_job(origin, parent)
    if job is None:
        return
    bullets = job.setdefault("bullets", [])
    bullet = by_origin_id(bullets, node.get("origin_id"))
    if bullet:
        bullet.update(fields)
    else:
        bullets.append({"origin_id": node.get("origin_id"), **fields,
                        "sort_order": len(bullets), "keyword_ids": []})


def _bullet_library(db: Database, node: dict, parent: dict | None) -> dict | None:
    row = db.fetch_one("SELECT text FROM bullet_point WHERE id=?", (node.get("origin_id"),))
    return {"text": row["text"]} if row else None


def _bullet_write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    text = node.get("text") or ""
    if exists:
        db.update_bullet_text(node["origin_id"], text)
        return node["origin_id"]
    job_id = (parent or {}).get("origin_id")
    if job_id is None or not db.fetch_one("SELECT id FROM work_experience WHERE id=?", (job_id,)):
        raise ValueError("Save the experience to the library first.")
    row = db.fetch_one(
        "SELECT COALESCE(MAX(sort_order) + 1, 0) AS n FROM bullet_point WHERE work_experience_id=?",
        (job_id,),
    )
    return db.upsert_bullet_point(job_id, text, sort_order=row["n"])


BULLET = ItemType(
    name="bullet",
    fields=("text",),
    label=lambda node: f"Bullet: {(node.get('text') or '')[:60]}",
    origin_fields=_bullet_origin,
    set_origin=_bullet_set_origin,
    library_fields=_bullet_library,
    write_library=_bullet_write,
)

KIND = SectionKind(
    kind="experience",
    label="Experience",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
)
