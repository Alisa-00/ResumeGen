"""
tests/legacy_fixture.py
Pre-1.0 (schema 0.1) applications for the resume-doc parity and migration tests.

Builds the legacy shape with raw SQL (frozen 0.1 DDL) so it keeps working after
the override columns are gone from db/database.py:

    fx = build_fixture(path, "typical")     # library data (tools/perf_fixtures.py)
    make_legacy_db(fx.db_path)               # job_application -> 0.1 shape
    app_ids = insert_legacy_apps(fx.db_path, fx.profile_id)

The next ``Database.connect()`` on that file runs the 1.0 migration.
Library row ids are deterministic for a given fixture size (AUTOINCREMENT from 1).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

LEGACY_USER_VERSION = 1  # encode_version((0, 1))

LEGACY_JOB_APPLICATION_DDL = """
CREATE TABLE job_application (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id           INTEGER REFERENCES profile(id),
    status_id            INTEGER NOT NULL REFERENCES job_application_status(id),
    position_name        TEXT    NOT NULL,
    company_name         TEXT    NOT NULL,
    date_created         TEXT    NOT NULL,
    date_applied         TEXT,
    date_last_updated    TEXT,
    extra_keywords       TEXT    NOT NULL DEFAULT '[]',
    section_order        TEXT,
    sections_enabled     TEXT,
    resume_pdf_path      TEXT,
    keyword_list         TEXT,
    selected_summary_id  INTEGER,
    summary_text_override TEXT,
    contact_override     TEXT,
    websites_override    TEXT,
    experience_overrides TEXT,
    included_experiences TEXT,
    included_education   TEXT,
    included_projects    TEXT,
    included_languages TEXT,
    job_posting_url      TEXT,
    job_posting_description TEXT,
    included_bullets     TEXT,
    education_overrides  TEXT
)
"""

LEGACY_BULLET_OVERRIDE_DDL = """
CREATE TABLE IF NOT EXISTS application_bullet_override (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES job_application(id) ON DELETE CASCADE,
    bullet_point_id INTEGER NOT NULL REFERENCES bullet_point(id)   ON DELETE CASCADE,
    text           TEXT NOT NULL,
    UNIQUE(application_id, bullet_point_id)
)
"""

# Every legacy override kind, against the "typical" fixture's library ids:
# experiences 1-3 (bullets 1-4, 5-8, 9-12), education 1, languages 1-3
# (English, Portuguese, German), projects 1-2, keywords 1-12, websites 1-2.
FULL_APP = {
    "company_name": "Initech",
    "position_name": "Staff Engineer",
    "extra_keywords": json.dumps([3]),
    "keyword_list": json.dumps([5, 2, 9, 99]),  # 99 does not exist: dropped
    # "languages" missing: appended (enabled); "custom" is not a section
    "section_order": json.dumps(
        ["contact", "experience", "summary", "projects", "education", "keywords", "custom"]
    ),
    "sections_enabled": json.dumps(
        {"contact": 1, "experience": 1, "summary": 1, "projects": 0,
         "education": 1, "keywords": 1, "custom": 0}
    ),
    "selected_summary_id": 1,
    "summary_text_override": "Tailored summary for Initech.",
    "contact_override": json.dumps(
        {"name": "Alex Example", "email": "alex+jobs@example.com",
         "phone": "+1 555 0199", "location": "Remote"}
    ),
    "websites_override": json.dumps(
        [{"id": 2, "contact_id": 1, "label": "Portfolio", "url": "https://example.com/cv"}]
    ),
    "experience_overrides": json.dumps(
        {"2": {"organization_description": "",
               "organization_website": "https://contoso.example.com"},
         "1": {"organization_description": "Custom description"}}
    ),
    "included_experiences": json.dumps([2, 1]),
    "included_bullets": json.dumps({"2": [7, 5], "3": [9]}),  # exp 1: not in map -> all
    "included_education": json.dumps([1]),
    "education_overrides": json.dumps({"1": {"degree": "MEng", "field": ""}}),
    "included_projects": json.dumps([2]),
    "included_languages": json.dumps(
        [{"id": 3, "name": "German", "proficiency_level": "C1"},
         {"id": 1, "name": "English", "proficiency_level": ""},  # blank: library value
         {"id": 99, "name": "Klingon", "proficiency_level": "A1"}]  # gone: dropped
    ),
}
FULL_APP_BULLET_OVERRIDES = {5: "Rewrote bullet five for this job.", 3: "Tailored bullet three."}

# Profile deleted (profile_id NULL), partial contact override, extra keywords only.
NOPROFILE_APP = {
    "company_name": "Globex",
    "position_name": "Backend Engineer",
    "profile_id": None,
    "extra_keywords": json.dumps([7, 4]),
    "contact_override": json.dumps({"email": "x@y.z"}),  # other fields become blank
    "included_languages": json.dumps([]),  # empty list: all languages
}

# Created in step 1 and never edited in step 2: no override columns set.
PLAIN_APP = {
    "company_name": "Hooli",
    "position_name": "Platform Engineer",
    "extra_keywords": json.dumps([2]),  # already a profile keyword: deduplicated
}

LEGACY_APPS = {"full": FULL_APP, "noprofile": NOPROFILE_APP, "plain": PLAIN_APP}


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def make_legacy_db(db_path: Path) -> None:
    """Reshape an application-free fixture DB into the 0.1 schema."""
    conn = _connect(db_path)
    try:
        if conn.execute("SELECT COUNT(*) FROM job_application").fetchone()[0]:
            raise RuntimeError("make_legacy_db expects a DB without applications")
        conn.execute("DROP TABLE job_application")
        conn.execute(LEGACY_JOB_APPLICATION_DDL)
        conn.execute(LEGACY_BULLET_OVERRIDE_DDL)
        conn.execute(f"PRAGMA user_version = {LEGACY_USER_VERSION}")
        conn.commit()
    finally:
        conn.close()


def insert_legacy_apps(db_path: Path, profile_id: int) -> dict[str, int]:
    """Insert LEGACY_APPS into a 0.1-shaped DB. Returns {name: application id}."""
    conn = _connect(db_path)
    ids: dict[str, int] = {}
    try:
        status_id = conn.execute(
            "SELECT id FROM job_application_status WHERE status='interview'"
        ).fetchone()[0]
        for name, cols in LEGACY_APPS.items():
            row = {"profile_id": profile_id, "status_id": status_id,
                   "date_created": "2026-01-02", "date_applied": "2026-01-03",
                   "date_last_updated": "2026-01-04",
                   "job_posting_url": f"https://{name}.example/job", **cols}
            names = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            cur = conn.execute(
                f"INSERT INTO job_application ({names}) VALUES ({marks})",
                tuple(row.values()),
            )
            ids[name] = cur.lastrowid
        for bullet_id, text in FULL_APP_BULLET_OVERRIDES.items():
            conn.execute(
                "INSERT INTO application_bullet_override "
                "(application_id, bullet_point_id, text) VALUES (?,?,?)",
                (ids["full"], bullet_id, text),
            )
        conn.commit()
    finally:
        conn.close()
    return ids
