"""
db/migrations/m1_resume_doc.py
One-time migration to schema 1.0: per-application override columns -> one
resume document (job_application.resume_doc).

Called from Database.connect() while the stamped user_version is below 1.0,
before the version is stamped. Steps:
  0. check every application's legacy values; if any can't be converted, stop
     with MigrationBlocked listing them (no data is changed, no backup taken);
  1. back up the DB file to <db>.pre-1.0-<timestamp> (never pruned);
  2. in one transaction: add resume_doc, convert every application, drop the
     override columns and the application_bullet_override table. Any failure
     rolls the whole conversion back (MigrationBlocked again).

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

# What each legacy JSON column held when the pre-1.0 editor wrote it.
_INT_LIST = "a JSON list of ids"
_LEGACY_SHAPES: dict[str, str] = {
    "extra_keywords": _INT_LIST,
    "keyword_list": _INT_LIST,
    "included_experiences": _INT_LIST,
    "included_education": _INT_LIST,
    "included_projects": _INT_LIST,
    "section_order": "a JSON list of section names",
    "sections_enabled": "a JSON object of section flags",
    "contact_override": "a JSON object of contact fields",
    "websites_override": "a JSON list of website objects",
    "included_languages": "a JSON list of language objects",
    "included_bullets": "a JSON object mapping job ids to lists of bullet ids",
    "experience_overrides": "a JSON object mapping job ids to field objects",
    "education_overrides": "a JSON object mapping education ids to field objects",
}


class MigrationBlocked(RuntimeError):
    """The 1.0 upgrade can't convert this database. The message is meant for
    the user: what is wrong, that nothing was changed, and how to continue."""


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
    problems = legacy_problems(db, legacy)
    if problems:
        raise MigrationBlocked(blocked_message(db.db_path, problems))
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
    except _ConversionFailed as e:
        raise MigrationBlocked(blocked_message(db.db_path, [e.problem], backup)) from e.__cause__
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


# ── pre-flight check ─────────────────────────────────────────────────────


class _ConversionFailed(Exception):
    def __init__(self, problem: str):
        super().__init__(problem)
        self.problem = problem


def _app_label(app: dict) -> str:
    return (f"job application {app['id']} "
            f"({app.get('company_name') or '?'} \u2014 {app.get('position_name') or '?'})")


def _shape_ok(column: str, value: object) -> bool:
    def ids(v: object) -> bool:
        return isinstance(v, list) and all(isinstance(i, int) and not isinstance(i, bool)
                                           for i in v)

    def id_keys(v: object) -> bool:
        return isinstance(v, dict) and all(str(k).lstrip("-").isdigit() for k in v)

    def objects(v: object) -> bool:
        return isinstance(v, list) and all(isinstance(i, dict) for i in v)

    if _LEGACY_SHAPES[column] == _INT_LIST:
        return ids(value)
    return {
        "section_order": lambda v: isinstance(v, list) and all(isinstance(i, str) for i in v),
        "sections_enabled": lambda v: isinstance(v, dict),
        "contact_override": lambda v: isinstance(v, dict),
        "websites_override": objects,
        "included_languages": objects,
        "included_bullets": lambda v: id_keys(v) and all(ids(b) for b in v.values()),
        "experience_overrides": lambda v: id_keys(v) and all(isinstance(m, dict)
                                                             for m in v.values()),
        "education_overrides": lambda v: id_keys(v) and all(isinstance(m, dict)
                                                            for m in v.values()),
    }[column](value)


def _describe(raw: str) -> str:
    text = raw if len(raw) <= 60 else raw[:57] + "..."
    return "null" if raw.strip() == "null" else repr(text)


def legacy_problems(db: Database, legacy_columns: list[str]) -> list[str]:
    """Every legacy value the conversion can't read, one line each."""
    problems = []
    checked = [c for c in legacy_columns if c in _LEGACY_SHAPES]
    for app in db.fetch_all("SELECT * FROM job_application"):
        if app.get("resume_doc"):
            continue
        for column in checked:
            raw = app.get(column)
            if not raw:
                continue  # unset: the library default, as before 1.0
            try:
                value = json.loads(raw)
                ok = _shape_ok(column, value)
            except (TypeError, ValueError):
                ok = False
            if not ok:
                problems.append(
                    f"{_app_label(app)}: column {column} holds {_describe(str(raw))}; "
                    f"expected {_LEGACY_SHAPES[column]}.\n"
                    f"    To clear it: UPDATE job_application SET {column}=NULL "
                    f"WHERE id={app['id']};"
                )
        text = app.get("summary_text_override")
        if text is not None and not isinstance(text, str):
            problems.append(f"{_app_label(app)}: column summary_text_override holds "
                            f"{text!r}; expected text.")
    return problems


def blocked_message(db_path: Path, problems: list[str], backup: Path | None = None) -> str:
    listed = "\n".join(f"  - {p}" for p in problems)
    saved = f"\nA backup taken before the attempt: {backup}\n" if backup else ""
    return (
        "[MIGRATE] ResumeGen 1.0 can't upgrade this database.\n\n"
        f"Database: {db_path}\n\n"
        "Saved resume data in these applications can't be converted:\n"
        f"{listed}\n\n"
        "No application was converted: your data is unchanged and the database is "
        "still in the pre-1.0 format.\n"
        f"{saved}\n"
        "To continue, close ResumeGen and clear the listed values with an SQLite tool "
        "(for example: sqlite3 \"<database>\" \"UPDATE ...\"). Clearing a value makes "
        "that part of the resume use your library defaults, as for a new resume. "
        "Or delete those applications with the previous version of ResumeGen. "
        "Then start ResumeGen again."
    )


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
            raise _ConversionFailed(f"{_app_label(app)}: conversion failed: {e!r}") from e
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
