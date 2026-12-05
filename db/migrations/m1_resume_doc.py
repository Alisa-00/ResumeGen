"""
db/migrations/m1_resume_doc.py
One-time migration to schema 1.0: per-application override columns -> one
resume document (job_application.resume_doc).

Called from Database.connect() while the stamped user_version is below 1.0,
before the version is stamped. Steps:
  1. back up the DB file to <db>.pre-1.0-<timestamp> (never pruned);
  2. in one transaction: add resume_doc, convert every application, drop the
     override columns and the application_bullet_override table.

Each application's origin is snapshotted from the CURRENT library (the
creation-time data was never stored). Its main applies the legacy overrides
with exactly the rules of the pre-1.0 editor (StepPreview._populate_sections)
and generator (resume/generator.py:_assemble), frozen below. Do not "fix"
them: they define how existing resumes looked.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from resume import doc as resume_doc
from resume.sections import REGISTRY, contact, education, experience, projects
from resume.sections._base import main_value, new_uid

if TYPE_CHECKING:
    from db.database import Database

TARGET_VERSION = (1, 0)

LEGACY_COLUMNS = (
    "extra_keywords",
    "section_order",
    "sections_enabled",
    "keyword_list",
    "selected_summary_id",
    "summary_text_override",
    "contact_override",
    "websites_override",
    "experience_overrides",
    "included_experiences",
    "included_education",
    "included_projects",
    "included_languages",
    "included_bullets",
    "education_overrides",
)
EDUCATION_EDITABLE = ("degree", "school", "school_url", "location", "field",
                      "start_date", "end_date")


# ── entry point ──────────────────────────────────────────────────────────


def migrate(db: Database) -> Path | None:
    """Convert a pre-1.0 database in place. Returns the backup path, or None
    when there was nothing to convert (a new or already converted file)."""
    conn = db.conn
    columns = _columns(conn, "job_application")
    legacy = [c for c in LEGACY_COLUMNS if c in columns]
    has_override_table = _table_exists(conn, "application_bullet_override")
    if "resume_doc" in columns and not legacy and not has_override_table:
        return None
    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise RuntimeError(
            f"[MIGRATE] SQLite {sqlite3.sqlite_version} cannot drop columns; 3.35+ is required"
        )
    backup = backup_db(db.db_path)
    conn.execute("BEGIN")
    try:
        with db.transaction():
            if "resume_doc" not in columns:
                conn.execute("ALTER TABLE job_application ADD COLUMN resume_doc TEXT")
            _convert_applications(db, has_override_table)
            for column in legacy:
                conn.execute(f"ALTER TABLE job_application DROP COLUMN {column}")
            conn.execute("DROP TABLE IF EXISTS application_bullet_override")
    except sqlite3.DatabaseError as e:
        raise RuntimeError(f"[MIGRATE] resume_doc migration failed (backup: {backup}): {e}") from e
    print(f"[MIGRATE] converted applications to resume documents (backup: {backup.name})")
    return backup


def backup_db(db_path: Path) -> Path:
    """Consistent copy via the sqlite backup API (captures WAL content too)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = db_path.with_name(f"{db_path.name}.pre-1.0-{stamp}")
    n = 1
    while target.exists():
        n += 1
        target = db_path.with_name(f"{db_path.name}.pre-1.0-{stamp}-{n}")
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return target


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _convert_applications(db: Database, has_override_table: bool) -> None:
    overrides: dict[int, dict[int, str]] = {}
    if has_override_table:
        for row in db.fetch_all(
            "SELECT application_id, bullet_point_id, text FROM application_bullet_override"
        ):
            overrides.setdefault(row["application_id"], {})[row["bullet_point_id"]] = row["text"]
    for app in db.fetch_all("SELECT * FROM job_application"):
        if app.get("resume_doc"):
            continue
        try:
            doc = legacy_doc(db, app, overrides.get(app["id"], {}))
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            raise RuntimeError(f"[MIGRATE] cannot convert application {app['id']}: {e!r}") from e
        db.execute(
            "UPDATE job_application SET resume_doc=? WHERE id=?",
            (resume_doc.dumps(doc), app["id"]),
        )


# ── frozen legacy rules ──────────────────────────────────────────────────


def _json(app: dict, column: str):
    """A legacy JSON column, or None when unset (the editor's truthiness test)."""
    raw = app.get(column)
    return json.loads(raw) if raw else None


def _int_keys(mapping: dict | None) -> dict:
    return {int(k): v for k, v in (mapping or {}).items()}


def _shown(pool: list[dict], included: list | None) -> list[dict]:
    """Included ids in their saved order (unknown ids dropped), else all."""
    if included is None:
        return list(pool)
    by_id = {row["origin_id"]: row for row in pool}
    return [by_id[i] for i in included if i in by_id]


def legacy_doc(db: Database, app: dict, bullet_overrides: dict[int, str]) -> dict:
    """The 1.0 document equivalent to one pre-1.0 application row."""
    profile_id = app.get("profile_id")
    origin = resume_doc.build_origin(db, profile_id)
    order, enabled = _legacy_layout(db, app, profile_id)
    builders = {
        "contact": _contact,
        "summary": _summary,
        "experience": lambda o, a: _experience(o, a, bullet_overrides),
        "education": _education,
        "languages": _languages,
        "projects": _projects,
        "keywords": _keywords,
    }
    sections = [
        {**builders[key](origin, app), "kind": key, "enabled": enabled.get(key, True)}
        for key in order
    ]
    main = {"style": dict(origin["style"]), "sections": sections}
    return {"doc_version": resume_doc.DOC_VERSION, "origin": origin, "main": main}


def _legacy_layout(db: Database, app: dict, profile_id: int | None
                   ) -> tuple[list[str], dict[str, bool]]:
    """App order/flags, else profile settings, else app settings; kinds missing
    from the order are appended enabled; "custom" and unknown keys dropped."""
    if app.get("section_order"):
        order = json.loads(app["section_order"])
        enabled = {k: bool(v) for k, v in json.loads(app.get("sections_enabled") or "{}").items()}
    else:
        order, enabled = resume_doc.section_layout(db, profile_id)
    kinds = [k for k in dict.fromkeys(order) if k in REGISTRY]
    for key in REGISTRY:
        if key not in kinds:
            kinds.append(key)
            enabled[key] = True
    return kinds, enabled


def _contact(origin: dict, app: dict) -> dict:
    base = origin.get("contact") or {}
    saved = _json(app, "contact_override")
    source = saved if saved is not None else base
    data = {
        "origin_id": base.get("origin_id"),
        **{f: str(source.get(f) or "").strip() for f in contact.FIELDS},
    }
    saved_sites = _json(app, "websites_override")
    if saved_sites is None:
        sites = [{**w, "url": str(w.get("url") or "").strip()} for w in base.get("websites") or []]
        data["websites"] = [contact.website_node(w) for w in sites]
    else:
        known = {w["origin_id"] for w in base.get("websites") or []}
        data["websites"] = [
            {"uid": new_uid(),
             "origin_id": w.get("id") if w.get("id") in known else None,
             "label": main_value(w.get("label", "")),
             "url": str(w.get("url", "") or "").strip()}
            for w in saved_sites
        ]
    return {"data": data}


def _summary(origin: dict, app: dict) -> dict:
    """Radio: the app's profile, else the first profile with a summary. A saved
    text replaces the radio's text, unless no profile has a summary at all
    (the pre-1.0 editor then showed an empty box and ignored it)."""
    section = REGISTRY["summary"].initial(origin, {"profile_id": app.get("profile_id")})
    saved = app.get("summary_text_override")
    if saved is not None and section["data"]["source_profile_id"] is not None:
        section["data"]["text"] = saved.strip()
    return {"data": section["data"]}


def _experience(origin: dict, app: dict, bullet_overrides: dict[int, str]) -> dict:
    shown = _shown(origin.get("experience") or [], _json(app, "included_experiences"))
    included_bullets = _int_keys(_json(app, "included_bullets"))
    meta = _int_keys(_json(app, "experience_overrides"))
    items = []
    for job in shown:
        node = experience.node_from_origin(job)
        job_meta = meta.get(job["origin_id"]) or {}
        for key in ("organization_description", "organization_website"):
            value = job_meta[key] if key in job_meta else (job.get(key) or "")
            node[key] = str(value or "").strip()
        bullets = job.get("bullets") or []
        ids = included_bullets.get(job["origin_id"])
        if ids is not None:
            rank = {bid: i for i, bid in enumerate(ids)}
            bullets = sorted((b for b in bullets if b["origin_id"] in rank),
                             key=lambda b: rank[b["origin_id"]])
        node["bullets"] = [
            {"uid": new_uid(), "origin_id": b["origin_id"],
             "text": bullet_overrides.get(b["origin_id"], b.get("text") or "")}
            for b in bullets
        ]
        items.append(node)
    return {"items": items}


def _education(origin: dict, app: dict) -> dict:
    """An override counts only where the trimmed value differs from the trimmed
    library value; then the trimmed override is used, else the library value."""
    shown = _shown(origin.get("education") or [], _json(app, "included_education"))
    saved = _int_keys(_json(app, "education_overrides"))
    items = []
    for row in shown:
        node = education.node_from_origin(row)
        override = saved.get(row["origin_id"]) or {}
        for key in EDUCATION_EDITABLE:
            current = str(override.get(key, row.get(key) or "") or "").strip()
            if current != str(row.get(key) or "").strip():
                node[key] = current
        items.append(node)
    return {"items": items}


def _languages(origin: dict, app: dict) -> dict:
    """Saved rows (in order) whose language still exists; an empty saved list
    means all languages. A blank proficiency renders the library value."""
    pool = origin.get("languages") or []
    by_id = {row["origin_id"]: row for row in pool}
    saved = _json(app, "included_languages")
    if saved:
        chosen = [(by_id[d["id"]], d.get("proficiency_level"))
                  for d in saved if d.get("id") and d["id"] in by_id]
    else:
        chosen = [(row, None) for row in pool]
    items = []
    for row, level in chosen:
        shown = str((level if level is not None else row.get("proficiency_level")) or "").strip()
        if not row.get("name"):
            continue
        items.append({"uid": new_uid(), "origin_id": row["origin_id"], "name": row["name"],
                      "proficiency_level": shown or main_value(row.get("proficiency_level"))})
    return {"items": items}


def _projects(origin: dict, app: dict) -> dict:
    """Project edits were never saved before 1.0: library values."""
    shown = _shown(origin.get("projects") or [], _json(app, "included_projects"))
    return {"items": [projects.node_from_origin(p) for p in shown]}


def _keywords(origin: dict, app: dict) -> dict:
    """keyword_list if saved; else profile keywords + extra_keywords."""
    ids = _json(app, "keyword_list")
    if ids is None:
        extra = _json(app, "extra_keywords") or []
        return {"items": REGISTRY["keywords"].initial(origin, {"extra_kw_ids": extra})["items"]}
    pool = {k["origin_id"]: k for k in origin.get("keywords") or []}
    return {"items": [{"origin_id": i, "name": pool[i]["name"]} for i in ids if i in pool]}
