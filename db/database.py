"""
db/database.py
Synchronous SQLite interface via stdlib sqlite3.

A tailored resume is one JSON document per application
(job_application.resume_doc, see resume/doc.py); resume content never gets its
own columns. The pre-1.0 override columns are converted by
db/migrations/m1_resume_doc.py on connect().
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from templates.files import validate_files
from version import APP_VERSION, decode_version, encode_version

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS keyword (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT    NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS contact (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL,
    email    TEXT,
    phone    TEXT,
    location TEXT
);

CREATE TABLE IF NOT EXISTS contact_website (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_id INTEGER NOT NULL REFERENCES contact(id) ON DELETE CASCADE,
    label      TEXT    NOT NULL,
    url        TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS work_experience (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_name TEXT    NOT NULL,
    position_name     TEXT    NOT NULL,
    organization_description TEXT,
    organization_website TEXT,
    location          TEXT,
    is_ongoing        INTEGER NOT NULL DEFAULT 0 CHECK (is_ongoing IN (0,1)),
    start_date        TEXT,
    end_date          TEXT
);

CREATE TABLE IF NOT EXISTS bullet_point (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    work_experience_id INTEGER NOT NULL REFERENCES work_experience(id) ON DELETE CASCADE,
    text               TEXT    NOT NULL,
    sort_order         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bullet_point_keyword (
    bullet_point_id INTEGER NOT NULL REFERENCES bullet_point(id) ON DELETE CASCADE,
    keyword_id      INTEGER NOT NULL REFERENCES keyword(id)      ON DELETE CASCADE,
    PRIMARY KEY (bullet_point_id, keyword_id)
);

CREATE TABLE IF NOT EXISTS education (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    degree     TEXT    NOT NULL,
    school     TEXT    NOT NULL,
    school_url TEXT,
    location   TEXT,
    field      TEXT,
    gpa        TEXT,
    is_ongoing INTEGER NOT NULL DEFAULT 0 CHECK (is_ongoing IN (0,1)),
    start_date TEXT,
    end_date   TEXT
);

CREATE TABLE IF NOT EXISTS language (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL UNIQUE,
    proficiency_level TEXT    NOT NULL,
    sort_order        INTEGER NOT NULL DEFAULT 0  -- default order for new resumes
);

CREATE TABLE IF NOT EXISTS project (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    link       TEXT,
    start_date TEXT,
    end_date   TEXT,
    is_ongoing INTEGER NOT NULL DEFAULT 0 CHECK (is_ongoing IN (0,1)),
    text       TEXT
);

CREATE TABLE IF NOT EXISTS project_keyword (
    project_id INTEGER NOT NULL REFERENCES project(id)  ON DELETE CASCADE,
    keyword_id INTEGER NOT NULL REFERENCES keyword(id)  ON DELETE CASCADE,
    PRIMARY KEY (project_id, keyword_id)
);

CREATE TABLE IF NOT EXISTS profile (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE,
    summary TEXT
);

CREATE TABLE IF NOT EXISTS profile_keyword (
    profile_id INTEGER NOT NULL REFERENCES profile(id) ON DELETE CASCADE,
    keyword_id INTEGER NOT NULL REFERENCES keyword(id) ON DELETE CASCADE,
    PRIMARY KEY (profile_id, keyword_id)
);

CREATE TABLE IF NOT EXISTS resume_template (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    name                      TEXT    NOT NULL,
    font_family               TEXT    NOT NULL DEFAULT 'Arial',
    font_size                 REAL    NOT NULL DEFAULT 11.0,
    margin_top                REAL    NOT NULL DEFAULT 8.0,
    margin_bottom             REAL    NOT NULL DEFAULT 8.0,
    margin_left               REAL    NOT NULL DEFAULT 8.0,
    margin_right              REAL    NOT NULL DEFAULT 8.0,
    min_bullet_points_per_job INTEGER NOT NULL DEFAULT 2,
    max_bullet_points_per_job INTEGER NOT NULL DEFAULT 5,
    layout                    TEXT,  -- JSON object of layout options; NULL = defaults
    files                     TEXT   -- JSON {path: source}; NULL = the built-in template
);

CREATE TABLE IF NOT EXISTS app_settings (
    id                  INTEGER PRIMARY KEY DEFAULT 1,
    section_order       TEXT    NOT NULL DEFAULT
        '["contact","summary","experience","education","languages","projects","keywords","custom"]',
    sections_enabled    TEXT    NOT NULL DEFAULT
        '{"contact":1,"summary":1,"experience":1,"education":1,"languages":1,"projects":1,"keywords":1,"custom":0}',
    default_template_id INTEGER REFERENCES resume_template(id),
    pdf_output_folder   TEXT,
    pdf_filename_template TEXT  NOT NULL DEFAULT '{company}_{position}_{date}',
    date_format         TEXT    NOT NULL DEFAULT 'YYYY'
);

CREATE TABLE IF NOT EXISTS profile_settings (
    profile_id       INTEGER PRIMARY KEY REFERENCES profile(id) ON DELETE CASCADE,
    section_order    TEXT,
    sections_enabled TEXT
);

CREATE TABLE IF NOT EXISTS resume_config (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT    NOT NULL,
    profile_id   INTEGER REFERENCES profile(id),
    template_id  INTEGER REFERENCES resume_template(id),
    show_summary INTEGER NOT NULL DEFAULT 1 CHECK (show_summary IN (0,1)),
    date_format  TEXT    NOT NULL DEFAULT 'YYYY'
);

CREATE TABLE IF NOT EXISTS job_application_status (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL UNIQUE
);

INSERT OR IGNORE INTO job_application_status (status) VALUES
    ('to-apply'), ('applied'), ('phone-screen'), ('interview'),
    ('offer'), ('accepted'), ('ghosted'), ('rejected'), ('withdrawn');

CREATE TABLE IF NOT EXISTS job_application (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id           INTEGER REFERENCES profile(id),
    status_id            INTEGER NOT NULL REFERENCES job_application_status(id),
    position_name        TEXT    NOT NULL,
    company_name         TEXT    NOT NULL,
    date_created         TEXT    NOT NULL,
    date_applied         TEXT,
    date_last_updated    TEXT,
    resume_pdf_path      TEXT,
    job_posting_url      TEXT,
    job_posting_description TEXT,
    resume_doc           TEXT    -- JSON resume document, see resume/doc.py
);

CREATE TABLE IF NOT EXISTS application_referral (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES job_application(id) ON DELETE CASCADE,
    name           TEXT    NOT NULL,
    email          TEXT,
    phone          TEXT,
    linkedin_url   TEXT,
    description    TEXT,
    date_added     TEXT    NOT NULL
);
"""


def _check_template(font_size, margins: tuple, min_bp, max_bp, layout, files) -> None:
    """Raise ValueError for template values that can't be stored."""
    if not font_size or font_size <= 0:
        raise ValueError(f"template font size must be positive, got {font_size!r}")
    if any(m is None or m < 0 for m in margins):
        raise ValueError(f"template margins must be 0 or more, got {margins!r}")
    if min_bp is None or max_bp is None or min_bp < 0 or min_bp > max_bp:
        raise ValueError(f"template bullet range is invalid: min {min_bp!r}, max {max_bp!r}")
    if layout is not None and not isinstance(layout, dict):
        raise ValueError(f"template layout must be a dict, got {type(layout).__name__}")
    if files is not None:
        validate_files(files)


def _require_json(value: str | None, expected: type, what: str) -> None:
    """Raise ValueError unless ``value`` is JSON text of type ``expected``."""
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{what} is not valid JSON: {e}") from None
    if not isinstance(parsed, expected):
        kind = "list" if expected is list else "object"
        raise ValueError(f"{what} must be a JSON {kind}, got {type(parsed).__name__}")


def _require_resume_doc(text: str | None) -> None:
    """A resume document must be a JSON object with an integer doc_version
    (the full shape is checked by resume.doc.load when it is opened)."""
    _require_json(text, dict, "resume document")
    version = json.loads(text).get("doc_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError(f"resume document has an invalid doc_version: {version!r}")


def _link_keywords(db: "Database", table: str, owner_column: str, owner_id: int,
                   keyword_ids: list[int]) -> None:
    """Replace one item's keyword links atomically. Duplicate ids are linked
    once; ids of keywords that no longer exist are skipped."""
    ids = list(dict.fromkeys(keyword_ids))
    with db.transaction():
        db.execute(f"DELETE FROM {table} WHERE {owner_column}=?", (owner_id,))
        for kw_id in ids:
            db.execute(
                f"INSERT INTO {table} ({owner_column}, keyword_id)"
                " SELECT ?, id FROM keyword WHERE id=?",
                (owner_id, kw_id),
            )


class Database:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None
        self._tx_depth = 0  # >0 while inside a transaction() block

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def connect(self) -> None:
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        # WAL mode allows the generator's worker-thread connection to read
        # concurrently without blocking or being blocked by the main connection
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()
        self._migrate()
        self._migrate_resume_doc()
        self._stamp_version()

    def reopen(self) -> None:
        """Close (checkpointing WAL) and reconnect. Used after a sync swaps the file."""
        self.close()
        self.connect()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def _stamp_version(self) -> None:
        """Bump the file's PRAGMA user_version up to APP_VERSION (never down).

        The version travels with the file, so a snapshot adopted from another
        machine keeps its own (possibly higher) version. Syncing reads this to
        gate which snapshots are compatible — see the sync module.
        """
        current = self._conn.execute("PRAGMA user_version").fetchone()[0]
        target = encode_version(APP_VERSION)
        if current < target:
            self._conn.execute(f"PRAGMA user_version = {target}")
            self._conn.commit()

    def _migrate_resume_doc(self) -> None:
        """Pre-1.0 file: convert override columns to resume documents (once)."""
        from db.migrations import m1_resume_doc

        current = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if current < encode_version(m1_resume_doc.TARGET_VERSION):
            m1_resume_doc.migrate(self)

    def data_version(self) -> tuple[int, int]:
        """The (major, minor) schema version stamped in the DB file."""
        packed = self.conn.execute("PRAGMA user_version").fetchone()[0]
        return decode_version(packed)

    def _migrate(self) -> None:
        """Add any columns that exist in the schema but not in the live DB."""
        # Create new tables that might not exist in older databases
        table_creations = [
            """
            CREATE TABLE IF NOT EXISTS language (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                name              TEXT    NOT NULL UNIQUE,
                proficiency_level TEXT    NOT NULL,
                sort_order        INTEGER NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS application_referral (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id INTEGER NOT NULL REFERENCES job_application(id) ON DELETE CASCADE,
                name           TEXT    NOT NULL,
                email          TEXT,
                phone          TEXT,
                linkedin_url   TEXT,
                description    TEXT,
                date_added     TEXT    NOT NULL
            )
            """,
        ]
        for sql in table_creations:
            try:
                self._conn.execute(sql)
                self._conn.commit()
            except sqlite3.Error as e:
                print(f"[MIGRATE] Warning creating table: {e}")

        # Column migrations
        migrations = [
            ("work_experience", "organization_description", "TEXT"),
            ("work_experience", "organization_website", "TEXT"),
            ("app_settings", "pdf_output_folder", "TEXT"),
            (
                "app_settings",
                "pdf_filename_template",
                "TEXT NOT NULL DEFAULT '{company}_{position}_{date}'",
            ),
            ("profile", "summary", "TEXT"),
            ("app_settings", "date_format", "TEXT NOT NULL DEFAULT 'YYYY'"),
            ("education", "school_url", "TEXT"),
            ("job_application", "job_posting_url", "TEXT"),
            ("job_application", "job_posting_description", "TEXT"),
            ("job_application", "date_created", "TEXT"),
            ("job_application", "date_last_updated", "TEXT"),
            ("language", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
            ("resume_template", "layout", "TEXT"),
            ("resume_template", "files", "TEXT"),
        ]
        for table, column, col_def in migrations:
            try:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")
                self._conn.commit()
                print(f"[MIGRATE] Added column {table}.{column}")
            except sqlite3.OperationalError as e:
                msg = str(e).lower()
                if "duplicate column name" in msg:
                    pass  # expected — column already exists
                else:
                    # unexpected schema error (corrupt DB, type mismatch, etc.)
                    raise RuntimeError(
                        f"[MIGRATE] Unexpected error adding {table}.{column}: {e}"
                    ) from e
            except sqlite3.DatabaseError as e:
                # covers corrupt file, disk full, locked DB, etc.
                raise RuntimeError(
                    f"[MIGRATE] Database error adding {table}.{column}: {e}"
                ) from e

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database not connected.")
        return self._conn

    def fetch_all(self, sql: str, params: tuple = ()) -> list[dict]:
        cur = self.conn.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def fetch_one(self, sql: str, params: tuple = ()) -> dict | None:
        cur = self.conn.execute(sql, params)
        row = cur.fetchone()
        return dict(row) if row else None

    def execute(self, sql: str, params: tuple = ()) -> int:
        cur = self.conn.execute(sql, params)
        if self._tx_depth == 0:
            self.conn.commit()  # suspended inside a transaction() block
        return cur.lastrowid

    def _update_one(self, sql: str, params: tuple) -> None:
        """Run an ``UPDATE … WHERE id=?`` whose last parameter is the row id.

        Raise LookupError when no row has that id (it was deleted), instead of
        reporting a save that wrote nothing.
        """
        cur = self.conn.execute(sql, params)
        if cur.rowcount == 0:
            table = sql.split()[1]
            raise LookupError(f"{table} {params[-1]!r} not found (deleted?); nothing was saved")
        if self._tx_depth == 0:
            self.conn.commit()

    @contextmanager
    def transaction(self):
        """Group several writes into one atomic unit.

        Inside the block the per-statement commits normally done by ``execute``
        are suspended, so an exception rolls the whole block back instead of
        leaving a partial write. Reads (``fetch_*``) still work as usual.
        """
        self._tx_depth += 1
        try:
            yield
        except BaseException:
            self._tx_depth = 0
            self.conn.rollback()
            raise
        else:
            self._tx_depth -= 1
            if self._tx_depth == 0:
                self.conn.commit()

    # ------------------------------------------------------------------
    # contact
    # ------------------------------------------------------------------

    def get_contact(self) -> dict | None:
        return self.fetch_one("SELECT * FROM contact LIMIT 1")

    def get_contact_websites(self, contact_id: int) -> list[dict]:
        return self.fetch_all(
            "SELECT * FROM contact_website WHERE contact_id=? ORDER BY id",
            (contact_id,),
        )

    def upsert_contact(self, name: str, email: str, phone: str, location: str) -> int:
        existing = self.get_contact()
        if existing:
            self.execute(
                "UPDATE contact SET name=?, email=?, phone=?, location=? WHERE id=?",
                (name, email, phone, location, existing["id"]),
            )
            return existing["id"]
        return self.execute(
            "INSERT INTO contact (name, email, phone, location) VALUES (?,?,?,?)",
            (name, email, phone, location),
        )

    def update_contact(
        self, contact_id: int, name: str, email: str, phone: str, location: str
    ) -> None:
        self._update_one(
            "UPDATE contact SET name=?, email=?, phone=?, location=? WHERE id=?",
            (name, email, phone, location, contact_id),
        )

    def update_contact_website(self, website_id: int, label: str, url: str) -> None:
        self._update_one(
            "UPDATE contact_website SET label=?, url=? WHERE id=?",
            (label, url, website_id),
        )

    def delete_contact_websites(self, contact_id: int) -> None:
        self.execute("DELETE FROM contact_website WHERE contact_id=?", (contact_id,))

    def delete_contact_website(self, website_id: int) -> None:
        self.execute("DELETE FROM contact_website WHERE id=?", (website_id,))

    def add_contact_website(self, contact_id: int, label: str, url: str) -> int:
        return self.execute(
            "INSERT INTO contact_website (contact_id, label, url) VALUES (?,?,?)",
            (contact_id, label, url),
        )

    # ------------------------------------------------------------------
    # templates
    # ------------------------------------------------------------------

    def get_templates(self) -> list[dict]:
        """Raw rows (``layout`` / ``files`` as stored JSON text), by name."""
        return self.fetch_all("SELECT * FROM resume_template ORDER BY name")

    def get_template(self, id: int | None) -> dict | None:
        """One template with ``layout`` / ``files`` parsed (None when NULL).

        Raises ValueError naming the template when either column holds
        damaged JSON.
        """
        if id is None:
            return None
        row = self.fetch_one("SELECT * FROM resume_template WHERE id=?", (id,))
        if row is None:
            return None
        for column, kind in (("layout", dict), ("files", dict)):
            raw = row.get(column)
            if raw is None:
                continue
            try:
                value = json.loads(raw)
            except (TypeError, ValueError) as e:
                raise ValueError(
                    f"template {row['name']!r}: damaged {column} JSON: {e}") from e
            if not isinstance(value, kind):
                raise ValueError(
                    f"template {row['name']!r}: {column} must be a JSON object, "
                    f"got {type(value).__name__}")
            row[column] = value
        return row

    def upsert_template(
        self,
        name: str,
        font_family: str,
        font_size: float,
        margin_top: float,
        margin_bottom: float,
        margin_left: float,
        margin_right: float,
        min_bp: int,
        max_bp: int,
        id: int | None = None,
        *,
        layout: dict | None = None,
        files: dict | None = None,
    ) -> int:
        """Insert or update a template. ``layout`` / ``files`` None store NULL
        (default layout options / the built-in template source)."""
        margins = (margin_top, margin_bottom, margin_left, margin_right)
        _check_template(font_size, margins, min_bp, max_bp, layout, files)
        values = (
            name, font_family, font_size, *margins, min_bp, max_bp,
            None if layout is None else json.dumps(layout, ensure_ascii=False),
            None if files is None else json.dumps(files, ensure_ascii=False),
        )
        if id:
            self._update_one(
                """UPDATE resume_template SET name=?, font_family=?, font_size=?,
                   margin_top=?, margin_bottom=?, margin_left=?, margin_right=?,
                   min_bullet_points_per_job=?, max_bullet_points_per_job=?,
                   layout=?, files=?
                   WHERE id=?""",
                (*values, id),
            )
            return id
        return self.execute(
            """INSERT INTO resume_template
               (name, font_family, font_size,
                margin_top, margin_bottom, margin_left, margin_right,
                min_bullet_points_per_job, max_bullet_points_per_job, layout, files)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            values,
        )

    def delete_template(self, id: int) -> None:
        """Delete a template. The settings default and profile configs that
        named it fall back to none; resume documents keep their snapshot."""
        with self.transaction():
            self.execute("UPDATE app_settings SET default_template_id=NULL "
                         "WHERE default_template_id=?", (id,))
            self.execute("UPDATE resume_config SET template_id=NULL WHERE template_id=?", (id,))
            self.execute("DELETE FROM resume_template WHERE id=?", (id,))

    # ------------------------------------------------------------------
    # settings
    # ------------------------------------------------------------------

    def get_settings(self) -> dict:
        row = self.fetch_one("SELECT * FROM app_settings WHERE id=1")
        if not row:
            self.execute("INSERT OR IGNORE INTO app_settings (id) VALUES (1)")
            row = self.fetch_one("SELECT * FROM app_settings WHERE id=1")
        return row

    def save_settings(
        self,
        section_order: str,
        sections_enabled: str,
        default_template_id: int | None,
        pdf_output_folder: str | None = None,
        pdf_filename_template: str = "{company}_{position}_{date}",
        date_format: str = "YYYY",
    ) -> None:
        _require_json(section_order, list, "section order")
        _require_json(sections_enabled, dict, "enabled sections")
        self.execute(
            """INSERT INTO app_settings
               (id, section_order, sections_enabled, default_template_id,
                pdf_output_folder, pdf_filename_template, date_format)
               VALUES (1,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 section_order=excluded.section_order,
                 sections_enabled=excluded.sections_enabled,
                 default_template_id=excluded.default_template_id,
                 pdf_output_folder=excluded.pdf_output_folder,
                 pdf_filename_template=excluded.pdf_filename_template,
                 date_format=excluded.date_format""",
            (
                section_order,
                sections_enabled,
                default_template_id,
                pdf_output_folder,
                pdf_filename_template,
                date_format,
            ),
        )

    def get_profile_settings(self, profile_id: int) -> dict | None:
        return self.fetch_one(
            "SELECT * FROM profile_settings WHERE profile_id=?", (profile_id,)
        )

    def save_profile_settings(
        self,
        profile_id: int,
        section_order: str | None,
        sections_enabled: str | None,
    ) -> None:
        if profile_id is None:
            raise ValueError("profile settings need a profile id")
        if section_order is not None:
            _require_json(section_order, list, "section order")
        if sections_enabled is not None:
            _require_json(sections_enabled, dict, "enabled sections")
        self.execute(
            """INSERT INTO profile_settings (profile_id, section_order, sections_enabled)
               VALUES (?, ?, ?)
               ON CONFLICT(profile_id) DO UPDATE SET
                 section_order=excluded.section_order,
                 sections_enabled=excluded.sections_enabled""",
            (profile_id, section_order, sections_enabled),
        )

    # ------------------------------------------------------------------
    # keywords
    # ------------------------------------------------------------------

    def get_keywords(self) -> list[dict]:
        return self.fetch_all("SELECT * FROM keyword ORDER BY name")

    def add_keyword(self, name: str) -> int:
        """The id of keyword ``name``, created if it doesn't exist yet."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"keyword name must be a non-blank string, got {name!r}")
        existing = self.fetch_one("SELECT id FROM keyword WHERE name=?", (name,))
        if existing:
            return existing["id"]
        return self.execute("INSERT INTO keyword (name) VALUES (?)", (name,))

    def delete_keyword(self, keyword_id: int) -> None:
        self.execute("DELETE FROM keyword WHERE id=?", (keyword_id,))

    # ------------------------------------------------------------------
    # work experience
    # ------------------------------------------------------------------

    def get_work_experiences(self) -> list[dict]:
        rows = self.fetch_all("SELECT * FROM work_experience")
        return sorted(
            rows,
            key=lambda r: (
                1 if r.get("is_ongoing") else 0,
                r.get("start_date") or "0000-00-00",
            ),
            reverse=True,
        )

    def upsert_work_experience(
        self,
        org: str,
        position: str,
        organization_description: str,
        organization_website: str,
        location: str,
        is_ongoing: bool,
        start_date: str,
        end_date: str | None,
        id: int | None = None,
    ) -> int:
        if id:
            self._update_one(
                """UPDATE work_experience SET organization_name=?, position_name=?,
                   organization_description=?, organization_website=?,
                   location=?, is_ongoing=?, start_date=?, end_date=? WHERE id=?""",
                (
                    org,
                    position,
                    organization_description,
                    organization_website,
                    location,
                    int(is_ongoing),
                    start_date,
                    end_date,
                    id,
                ),
            )
            return id
        return self.execute(
            """INSERT INTO work_experience
               (organization_name, position_name, organization_description,
                organization_website, location, is_ongoing, start_date, end_date)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                org,
                position,
                organization_description,
                organization_website,
                location,
                int(is_ongoing),
                start_date,
                end_date,
            ),
        )

    def delete_work_experience(self, id: int) -> None:
        self.execute("DELETE FROM work_experience WHERE id=?", (id,))

    def get_bullet_points(self, work_experience_id: int) -> list[dict]:
        return self.fetch_all(
            "SELECT * FROM bullet_point WHERE work_experience_id=? ORDER BY sort_order",
            (work_experience_id,),
        )

    def upsert_bullet_point(
        self,
        work_experience_id: int,
        text: str,
        sort_order: int = 0,
        id: int | None = None,
    ) -> int:
        if id:
            self._update_one(
                "UPDATE bullet_point SET text=?, sort_order=? WHERE id=?",
                (text, sort_order, id),
            )
            return id
        return self.execute(
            "INSERT INTO bullet_point (work_experience_id, text, sort_order) VALUES (?,?,?)",
            (work_experience_id, text, sort_order),
        )

    def update_bullet_text(self, bullet_point_id: int, text: str) -> None:
        """Change only the text (sort order and keyword links untouched)."""
        self._update_one("UPDATE bullet_point SET text=? WHERE id=?", (text, bullet_point_id))

    def delete_bullet_point(self, id: int) -> None:
        self.execute("DELETE FROM bullet_point WHERE id=?", (id,))

    def get_bullet_point_keywords(self, bullet_point_id: int) -> list[int]:
        rows = self.fetch_all(
            "SELECT keyword_id FROM bullet_point_keyword WHERE bullet_point_id=?",
            (bullet_point_id,),
        )
        return [r["keyword_id"] for r in rows]

    def set_bullet_point_keywords(
        self, bullet_point_id: int, keyword_ids: list[int]
    ) -> None:
        _link_keywords(self, "bullet_point_keyword", "bullet_point_id",
                       bullet_point_id, keyword_ids)

    # ------------------------------------------------------------------
    # education
    # ------------------------------------------------------------------

    def get_education(self) -> list[dict]:
        return self.fetch_all(
            "SELECT * FROM education ORDER BY is_ongoing DESC, start_date DESC"
        )

    def upsert_education(
        self,
        degree: str,
        school: str,
        school_url: str,
        location: str,
        field: str,
        gpa: str,
        is_ongoing: bool,
        start_date: str,
        end_date: str | None,
        id: int | None = None,
    ) -> int:
        if id:
            self._update_one(
                """UPDATE education SET degree=?, school=?, school_url=?, location=?, field=?,
                   gpa=?, is_ongoing=?, start_date=?, end_date=? WHERE id=?""",
                (
                    degree,
                    school,
                    school_url,
                    location,
                    field,
                    gpa,
                    int(is_ongoing),
                    start_date,
                    end_date,
                    id,
                ),
            )
            return id
        return self.execute(
            """INSERT INTO education
               (degree, school, school_url, location, field, gpa, is_ongoing, start_date, end_date)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                degree,
                school,
                school_url,
                location,
                field,
                gpa,
                int(is_ongoing),
                start_date,
                end_date,
            ),
        )

    def delete_education(self, id: int) -> None:
        self.execute("DELETE FROM education WHERE id=?", (id,))

    # ------------------------------------------------------------------
    # languages
    # ------------------------------------------------------------------

    def get_languages(self) -> list[dict]:
        return self.fetch_all("SELECT * FROM language ORDER BY sort_order, name")

    def upsert_language(
        self,
        name: str,
        proficiency_level: str,
        id: int | None = None,
        sort_order: int | None = None,
    ) -> int:
        """Insert or update a language; returns its id.

        Without ``id`` a language with the same name is updated in place.
        ``sort_order`` None keeps an existing language's position in the
        default order and appends a new one at the end.
        """
        if id is None:
            existing = self.fetch_one("SELECT id FROM language WHERE name=?", (name,))
            id = existing["id"] if existing else None
        if id:
            if sort_order is None:
                self._update_one(
                    "UPDATE language SET name=?, proficiency_level=? WHERE id=?",
                    (name, proficiency_level, id),
                )
            else:
                self._update_one(
                    "UPDATE language SET name=?, proficiency_level=?, sort_order=? WHERE id=?",
                    (name, proficiency_level, sort_order, id),
                )
            return id
        if sort_order is None:
            sort_order = self.fetch_one(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 AS next FROM language"
            )["next"]
        return self.execute(
            "INSERT INTO language (name, proficiency_level, sort_order) VALUES (?,?,?)",
            (name, proficiency_level, sort_order),
        )

    def set_language_order(self, ordered_ids: list[int]) -> None:
        """Make ``ordered_ids`` the default language order (0, 1, 2, ...)."""
        with self.transaction():
            for position, language_id in enumerate(ordered_ids):
                self.execute(
                    "UPDATE language SET sort_order=? WHERE id=?", (position, language_id)
                )

    def delete_language(self, id: int) -> None:
        self.execute("DELETE FROM language WHERE id=?", (id,))

    # ------------------------------------------------------------------
    # projects
    # ------------------------------------------------------------------

    def get_projects(self) -> list[dict]:
        return self.fetch_all(
            "SELECT * FROM project ORDER BY is_ongoing DESC, start_date DESC"
        )

    def upsert_project(
        self,
        name: str,
        link: str,
        start_date: str,
        end_date: str | None,
        is_ongoing: bool,
        text: str,
        id: int | None = None,
    ) -> int:
        if id:
            self._update_one(
                """UPDATE project SET name=?, link=?, start_date=?, end_date=?,
                   is_ongoing=?, text=? WHERE id=?""",
                (name, link, start_date, end_date, int(is_ongoing), text, id),
            )
            return id
        return self.execute(
            """INSERT INTO project (name, link, start_date, end_date, is_ongoing, text)
               VALUES (?,?,?,?,?,?)""",
            (name, link, start_date, end_date, int(is_ongoing), text),
        )

    def delete_project(self, id: int) -> None:
        self.execute("DELETE FROM project WHERE id=?", (id,))

    def get_project_keywords(self, project_id: int) -> list[int]:
        rows = self.fetch_all(
            "SELECT keyword_id FROM project_keyword WHERE project_id=?", (project_id,)
        )
        return [r["keyword_id"] for r in rows]

    def set_project_keywords(self, project_id: int, keyword_ids: list[int]) -> None:
        _link_keywords(self, "project_keyword", "project_id", project_id, keyword_ids)

    # ------------------------------------------------------------------
    # profiles
    # ------------------------------------------------------------------

    def get_profiles(self) -> list[dict]:
        return self.fetch_all("SELECT * FROM profile ORDER BY name")

    def upsert_profile(
        self, name: str, summary: str = "", id: int | None = None
    ) -> int:
        if id:
            self._update_one(
                "UPDATE profile SET name=?, summary=? WHERE id=?", (name, summary, id)
            )
            return id
        return self.execute(
            "INSERT INTO profile (name, summary) VALUES (?,?)", (name, summary)
        )

    def update_profile_summary(self, profile_id: int, summary: str) -> None:
        self._update_one("UPDATE profile SET summary=? WHERE id=?", (summary, profile_id))

    def delete_profile(self, id: int) -> None:
        self.execute(
            "UPDATE job_application SET profile_id=NULL WHERE profile_id=?", (id,)
        )
        self.execute(
            "UPDATE resume_config SET profile_id=NULL WHERE profile_id=?", (id,)
        )
        self.execute("DELETE FROM profile WHERE id=?", (id,))

    def get_profile_keywords(self, profile_id: int) -> list[dict]:
        return self.fetch_all(
            """SELECT k.id, k.name
               FROM profile_keyword pk
               JOIN keyword k ON k.id = pk.keyword_id
               WHERE pk.profile_id = ?
               ORDER BY k.name""",
            (profile_id,),
        )

    def set_profile_keywords(self, profile_id: int, keyword_ids: list[int]) -> None:
        _link_keywords(self, "profile_keyword", "profile_id", profile_id, keyword_ids)

    # ------------------------------------------------------------------
    # job applications
    # ------------------------------------------------------------------

    def get_applications(self) -> list[dict]:
        """Job-tracking rows for the list view (without resume_doc)."""
        return self.fetch_all(
            """SELECT ja.id, ja.profile_id, ja.status_id, ja.position_name,
                      ja.company_name, ja.date_created, ja.date_applied,
                      ja.date_last_updated, ja.resume_pdf_path, ja.job_posting_url,
                      ja.job_posting_description, jas.status, p.name AS profile_name
               FROM job_application ja
               JOIN job_application_status jas ON jas.id = ja.status_id
               LEFT JOIN profile p ON p.id = ja.profile_id
               ORDER BY ja.date_applied DESC"""
        )

    def get_application(self, id: int) -> dict | None:
        """One application, including its resume_doc."""
        return self.fetch_one(
            """SELECT ja.*, jas.status, p.name AS profile_name
               FROM job_application ja
               JOIN job_application_status jas ON jas.id = ja.status_id
               LEFT JOIN profile p ON p.id = ja.profile_id
               WHERE ja.id=?""",
            (id,),
        )

    def create_application(
        self,
        profile_id: int | None,
        status_id: int,
        position_name: str,
        company_name: str,
        resume_doc: str,
        date_applied: str | None = None,
        job_posting_url: str | None = None,
        job_posting_description: str | None = None,
        referrals: list[dict] | None = None,
    ) -> int:
        """Insert an application with its resume document and referrals, atomically."""
        _require_resume_doc(resume_doc)
        today = date.today().isoformat()
        with self.transaction():
            app_id = self.execute(
                """INSERT INTO job_application
                   (profile_id, status_id, position_name, company_name, date_created,
                    date_applied, date_last_updated, job_posting_url,
                    job_posting_description, resume_doc)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (profile_id, status_id, position_name, company_name, today,
                 date_applied, today, job_posting_url, job_posting_description, resume_doc),
            )
            self._add_referrals(app_id, referrals or [])
        return app_id

    def save_resume_doc(self, application_id: int, resume_doc: str) -> None:
        _require_resume_doc(resume_doc)
        self._update_one(
            "UPDATE job_application SET resume_doc=?, date_last_updated=? WHERE id=?",
            (resume_doc, date.today().isoformat(), application_id),
        )

    def update_application_job_fields(
        self,
        application_id: int,
        company_name: str,
        position_name: str,
        job_posting_url: str | None,
    ) -> None:
        """Edit the job details; the resume document is not touched."""
        self._update_one(
            """UPDATE job_application SET company_name=?, position_name=?,
               job_posting_url=?, date_last_updated=? WHERE id=?""",
            (company_name, position_name, job_posting_url, date.today().isoformat(),
             application_id),
        )

    def set_resume_pdf_path(self, application_id: int, path: str) -> None:
        self._update_one(
            "UPDATE job_application SET resume_pdf_path=? WHERE id=?", (path, application_id)
        )

    def clone_application(
        self,
        source_id: int,
        company_name: str,
        position_name: str,
        profile_id: int | None,
        job_posting_url: str,
        status_id: int,
        resume_doc: str | None = None,
        referrals: list[dict] | None = None,
    ) -> int:
        """Create a new application carrying over the source's resume document.

        The document (origin + main) is copied verbatim unless ``resume_doc``
        is given. Job-specific fields (company, position, URL, posting
        description, PDF path) and the source's referrals are not copied.
        """
        if self.get_application(source_id) is None:
            raise ValueError(f"[CLONE] Source application {source_id} not found")
        today = date.today().isoformat()
        with self.transaction():
            new_id = self.execute(
                """INSERT INTO job_application
                   (profile_id, status_id, position_name, company_name, date_created,
                    date_applied, date_last_updated, job_posting_url, resume_doc)
                   SELECT ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, resume_doc)
                   FROM job_application WHERE id=?""",
                (profile_id, status_id, position_name, company_name, today, today,
                 today, job_posting_url, resume_doc, source_id),
            )
            self._add_referrals(new_id, referrals or [])
        return new_id

    def delete_application(self, id: int) -> None:
        self.execute("DELETE FROM job_application WHERE id=?", (id,))

    def get_statuses(self) -> list[dict]:
        return self.fetch_all("SELECT * FROM job_application_status")

    # ------------------------------------------------------------------
    # application referrals
    # ------------------------------------------------------------------

    def get_application_referrals(self, application_id: int) -> list[dict]:
        return self.fetch_all(
            """SELECT id, name, email, phone, linkedin_url, description, date_added
               FROM application_referral
               WHERE application_id=?
               ORDER BY date_added DESC""",
            (application_id,),
        )

    def get_referral(self, referral_id: int) -> dict | None:
        return self.fetch_one(
            """SELECT id, application_id, name, email, phone, linkedin_url, description, date_added
               FROM application_referral
               WHERE id=?""",
            (referral_id,),
        )

    def add_application_referral(
        self,
        application_id: int,
        name: str,
        email: str | None = None,
        phone: str | None = None,
        linkedin_url: str | None = None,
        description: str | None = None,
        date_added: str | None = None,
    ) -> int:
        if date_added is None:
            date_added = date.today().isoformat()
        return self.execute(
            """INSERT INTO application_referral
               (application_id, name, email, phone, linkedin_url, description, date_added)
               VALUES (?,?,?,?,?,?,?)""",
            (application_id, name, email, phone, linkedin_url, description, date_added),
        )

    def _add_referrals(self, application_id: int, referrals: list[dict]) -> None:
        for ref in referrals:
            self.add_application_referral(
                application_id=application_id,
                name=ref["name"],
                email=ref.get("email"),
                phone=ref.get("phone"),
                linkedin_url=ref.get("linkedin_url"),
                description=ref.get("description"),
            )

    def update_application_referral(
        self,
        referral_id: int,
        name: str,
        email: str | None = None,
        phone: str | None = None,
        linkedin_url: str | None = None,
        description: str | None = None,
    ) -> None:
        self._update_one(
            """UPDATE application_referral
               SET name=?, email=?, phone=?, linkedin_url=?, description=?
               WHERE id=?""",
            (name, email, phone, linkedin_url, description, referral_id),
        )

    def delete_application_referral(self, referral_id: int) -> None:
        self.execute("DELETE FROM application_referral WHERE id=?", (referral_id,))
