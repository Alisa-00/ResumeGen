"""
tests/test_matrix.py
Edge-value matrix for every Qt-free public call (no pytest / PySide6 needed).

Run:  uv run python tests/test_matrix.py            # matrix + failures
      uv run python tests/test_matrix.py --quiet    # failures only

Each call is exercised in five categories:

  happy  typical valid input
  zero   0, 0.0, "", [], {} (empty values and an empty library)
  null   None / JSON null
  min    the smallest values: 1-char strings, ids 0/-1 and below int64, year 1, UI minimums
  max    the largest values: 100k-char strings, ids at and past int64, 1000s of rows,
         UI maximums and values past them

Expectation rule: valid input gives the right result. Invalid input is either
handled in a defined way or rejected with a clean, contextual error (ValueError,
which includes json.JSONDecodeError, RuntimeError, LookupError, or
sqlite3.IntegrityError for a constraint). It must never cause:
  - an unrelated crash (TypeError, AttributeError, KeyError, OverflowError, ...);
  - a silent no-op that reports success;
  - a partial write.
Two relaxations, both labelled in the case text:
  - ids past int64 (only code can produce them) may raise OverflowError;
  - None/wrong-typed arguments only code can pass ("code-only input") may raise
    TypeError/AttributeError.
None coming from data (documents, files, DB rows) must still be handled.
A FAIL is a finding; see docs/test-matrix-findings.md.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ats  # noqa: E402
from ats import simparse  # noqa: E402
from ats.rules._pdf import lines as _lines  # noqa: E402
from db.database import Database  # noqa: E402
from db.migrations.m1_resume_doc import MigrationBlocked  # noqa: E402
from perf import trace  # noqa: E402
from resume import doc as rd  # noqa: E402
from resume.render import render_full, render_main, view_model  # noqa: E402
from resume.sample import sample_main  # noqa: E402
from resume.sections import REGISTRY, diff, reset  # noqa: E402
from resume.sections import contact as s_contact  # noqa: E402
from resume.sections import experience as s_experience  # noqa: E402
from resume.sections import languages as s_languages  # noqa: E402
from sync import engine as sync_engine  # noqa: E402
from sync.config import SyncConfig  # noqa: E402
from templates.templates import format_date  # noqa: E402
from tests.legacy_fixture import insert_legacy_apps, make_legacy_db  # noqa: E402
from tools.perf_fixtures import build_fixture  # noqa: E402
from version import (  # noqa: E402
    APP_VERSION,
    decode_version,
    encode_version,
    is_compatible,
    version_str,
)
from pdf.read import MAX_PAGES, PdfReadError, read_pdf  # noqa: E402
from pdf.typst_engine import LAYOUT_DEFAULTS, layout_view, render_pdf, style_view  # noqa: E402
from templates.files import MAX_FILE_BYTES, MAX_FILES, check_offline, validate_files  # noqa: E402

CATEGORIES = ("happy", "zero", "null", "min", "max")
LONG = "x" * 100_000
LONG_WORDS = "word " * 20_000
INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)
PAST_MAX = 2**63          # one past SQLite's largest integer
PAST_MIN = -(2**63) - 1
CLEAN = (ValueError, RuntimeError, LookupError, sqlite3.IntegrityError)
# Ids past int64 can only come from code (real ids come from SQLite):
# OverflowError is a specific, acceptable error there.
PAST_INT64_OK = CLEAN + (OverflowError,)
MIN_DOC = '{"doc_version": 1}'  # the smallest document the database accepts
# A wrong-typed argument that only code can pass (not data from the DB, a
# document or a file): Python's TypeError / AttributeError are acceptable.
CODE_ONLY = CLEAN + (TypeError, AttributeError)
RENDER_BUDGET_S = 10.0

_tmp = Path(tempfile.mkdtemp(prefix="resumegen-matrix-"))
_n = 0


# ── harness ──────────────────────────────────────────────────────────────


@dataclass
class Result:
    call: str
    category: str
    what: str
    ok: bool
    detail: str = ""
    na: bool = False


class NotApplicable(Exception):
    """The category has no meaning for this call (e.g. no arguments)."""


RESULTS: list[Result] = []
CASES: list[tuple[str, str, str, Callable[[], None]]] = []


def case(call: str, category: str, what: str):
    assert category in CATEGORIES, category

    def register(fn: Callable[[], None]) -> Callable[[], None]:
        CASES.append((call, category, what, fn))
        return fn

    return register


def add(call: str, category: str, what: str, fn: Callable[[], None]) -> None:
    CASES.append((call, category, what, fn))


def na(call: str, category: str, reason: str) -> None:
    def run():
        raise NotApplicable(reason)
    CASES.append((call, category, reason, run))


def rejects(fn: Callable[[], object], types: tuple = CLEAN) -> None:
    """``fn`` must fail with a clean error (not accept, not crash otherwise)."""
    try:
        result = fn()
    except types:
        return
    except Exception as e:  # noqa: BLE001 - the wrong exception type is the finding
        raise AssertionError(
            f"crashed with {type(e).__name__}: {str(e)[:160]} "
            f"(expected a clean {'/'.join(t.__name__ for t in types)})"
        ) from None
    raise AssertionError(f"accepted (returned {result!r:.80}); expected a clean rejection")


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def quietly(fn: Callable[[], object]) -> object:
    """Run fn with stdout/stderr captured (migration / Typst chatter)."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn()


def path(name: str) -> Path:
    global _n
    _n += 1
    return _tmp / f"{_n}-{name}"


def empty_db() -> Database:
    db = Database(path("empty.db"))
    quietly(db.connect)
    return db


def fixture_db(size: str = "typical") -> tuple[Database, int]:
    fx = quietly(lambda: build_fixture(path(f"{size}.db"), size))
    db = Database(fx.db_path)
    quietly(db.connect)
    return db, fx.profile_id


def new_app(db: Database, profile_id: int | None, **kw) -> int:
    doc = rd.build(db, profile_id, [])
    return db.create_application(
        profile_id=profile_id, status_id=1, position_name=kw.get("position", "Dev"),
        company_name=kw.get("company", "Acme"), resume_doc=rd.dumps(doc),
    )


def count(db: Database, table: str) -> int:
    return db.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def timed(fn: Callable[[], object], budget: float = RENDER_BUDGET_S) -> object:
    start = time.perf_counter()
    out = fn()
    took = time.perf_counter() - start
    check(took < budget, f"took {took:.1f}s (budget {budget}s)")
    return out


def is_pdf(data: object) -> None:
    check(isinstance(data, bytes) and data.startswith(b"%PDF"), "not a PDF")


# ── Database: lifecycle and helpers ──────────────────────────────────────


@case("Database.connect", "happy", "new file: schema created, version stamped")
def _():
    db = empty_db()
    check(db.data_version() == APP_VERSION, f"version {db.data_version()}")


@case("Database.connect", "zero", "zero-byte existing file is initialised")
def _():
    p = path("zero.db")
    p.write_bytes(b"")
    db = Database(p)
    quietly(db.connect)
    check(db.data_version() == APP_VERSION, "not stamped")


@case("Database.connect", "null", "Database(None) is rejected (code-only input)")
def _():
    rejects(lambda: quietly(Database(None).connect), CODE_ONLY)


@case("Database.connect", "min", "connect twice keeps one working connection")
def _():
    db = empty_db()
    quietly(db.connect)
    check(db.get_settings() is not None, "no settings")


@case("Database.connect", "max", "a non-SQLite file is rejected cleanly")
def _():
    p = path("garbage.db")
    p.write_bytes(os.urandom(64 * 1024))
    rejects(lambda: quietly(Database(p).connect), CLEAN + (sqlite3.DatabaseError,))


@case("Database.close", "happy", "close, then any query raises RuntimeError")
def _():
    db = empty_db()
    db.close()
    rejects(db.get_settings, (RuntimeError,))


@case("Database.close", "zero", "close on a never-connected Database is a no-op")
def _():
    Database(path("never.db")).close()


@case("Database.reopen", "happy", "reopen keeps data")
def _():
    db = empty_db()
    db.add_keyword("Python")
    quietly(db.reopen)
    check([k["name"] for k in db.get_keywords()] == ["Python"], "data lost")


@case("Database.transaction", "happy", "nested blocks commit once at the end")
def _():
    db = empty_db()
    with db.transaction():
        db.add_keyword("a")
        with db.transaction():
            db.add_keyword("b")
    check(count(db, "keyword") == 2, "not committed")


@case("Database.transaction", "zero", "an empty block is fine")
def _():
    db = empty_db()
    with db.transaction():
        pass
    db.add_keyword("after")
    check(count(db, "keyword") == 1, "autocommit broken after empty tx")


@case("Database.transaction", "null", "an error in a nested block rolls everything back")
def _():
    db = empty_db()
    try:
        with db.transaction():
            db.add_keyword("a")
            with db.transaction():
                db.add_keyword("b")
                raise KeyError("boom")
    except KeyError:
        pass
    check(count(db, "keyword") == 0, "partial commit")
    db.add_keyword("c")
    check(count(db, "keyword") == 1, "autocommit not restored")


@case("Database.execute", "happy", "returns lastrowid")
def _():
    db = empty_db()
    rid = db.execute("INSERT INTO keyword (name) VALUES (?)", ("x",))
    check(rid == db.fetch_one("SELECT id FROM keyword")["id"], "wrong id")


@case("Database.execute", "zero", "empty SQL is accepted as a no-op")
def _():
    empty_db().execute("")


@case("Database.execute", "null", "None SQL is rejected")
def _():
    rejects(lambda: empty_db().execute(None), CLEAN + (TypeError,))


@case("Database.fetch_one", "zero", "no row gives None; fetch_all gives []")
def _():
    db = empty_db()
    check(db.fetch_one("SELECT * FROM keyword") is None, "not None")
    check(db.fetch_all("SELECT * FROM keyword") == [], "not []")


# ── Database: lookups by id ──────────────────────────────────────────────


def _lookup_setup() -> tuple[Database, dict[str, int]]:
    db, profile_id = fixture_db()
    app_id = new_app(db, profile_id)
    ref_id = db.add_application_referral(app_id, "Jo")
    exp_id = db.get_work_experiences()[0]["id"]
    bullet_id = db.get_bullet_points(exp_id)[0]["id"]
    ids = {
        "get_contact_websites": db.get_contact()["id"],
        "get_bullet_points": exp_id,
        "get_bullet_point_keywords": bullet_id,
        "get_project_keywords": db.get_projects()[0]["id"],
        "get_profile_keywords": profile_id,
        "get_profile_settings": profile_id,
        "get_application": app_id,
        "get_application_referrals": app_id,
        "get_referral": ref_id,
    }
    return db, ids


_LOOKUP = None


def _lookups() -> tuple[Database, dict[str, int]]:
    global _LOOKUP
    if _LOOKUP is None:
        _LOOKUP = _lookup_setup()
    return _LOOKUP


def _empty_result(value: object) -> bool:
    return value is None or value == []


def _lookup_cases(name: str) -> None:
    call = f"Database.{name}"

    def happy():
        db, ids = _lookups()
        getattr(db, name)(ids[name])  # must not raise; most return data

    def missing(key):
        def run():
            db, _ = _lookups()
            check(_empty_result(getattr(db, name)(key)), "returned data for a missing id")
        return run

    def past_int64(key):
        def run():
            db, _ = _lookups()
            try:
                out = getattr(db, name)(key)
            except PAST_INT64_OK:
                return
            except Exception as e:  # noqa: BLE001
                raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None
            check(_empty_result(out), "returned data")
        return run

    add(call, "happy", "existing id", happy)
    add(call, "zero", "id 0 -> empty", missing(0))
    add(call, "null", "id None -> empty", missing(None))
    add(call, "min", "id -1 / int64 min -> empty", lambda: (missing(-1)(), missing(INT64_MIN)()))
    add(call, "min", "id below int64 -> empty or clean error", past_int64(PAST_MIN))
    add(call, "max", "id int64 max -> empty", missing(INT64_MAX))
    add(call, "max", "id past int64 -> empty or clean error", past_int64(PAST_MAX))


for _name in ("get_contact_websites", "get_bullet_points", "get_bullet_point_keywords",
              "get_project_keywords", "get_profile_keywords", "get_profile_settings",
              "get_application", "get_application_referrals", "get_referral"):
    _lookup_cases(_name)


# ── Database: list getters on an empty and a large library ────────────────

_LIST_GETTERS = ("get_contact", "get_templates", "get_settings", "get_keywords",
                 "get_work_experiences", "get_education", "get_languages", "get_projects",
                 "get_profiles", "get_applications", "get_statuses")

for _name in _LIST_GETTERS:
    add(f"Database.{_name}", "zero", "empty library",
        lambda n=_name: getattr(empty_db(), n)())
    add(f"Database.{_name}", "happy", "typical library",
        lambda n=_name: getattr(fixture_db()[0], n)())


@case("Database.get_settings", "zero", "fresh DB: the settings row is created")
def _():
    s = empty_db().get_settings()
    check(s and s["id"] == 1 and s["date_format"] == "YYYY", f"{s}")


@case("Database.get_work_experiences", "max", "2000 experiences, ongoing first then newest")
def _():
    db = empty_db()
    with db.transaction():
        for i in range(2000):
            db.upsert_work_experience(f"Org{i}", "P", "", "", "", i == 7,
                                      f"{1000 + i:04d}-01-01", None)
    rows = timed(db.get_work_experiences, 5)
    check(rows[0]["organization_name"] == "Org7", "ongoing not first")
    check(rows[1]["organization_name"] == "Org1999", "not newest-first")


# ── Database: deletes ────────────────────────────────────────────────────


def _delete_cases(name: str, table: str, make: Callable[[Database], int]) -> None:
    call = f"Database.{name}"

    def happy():
        db = empty_db()
        keep, target = make(db), make(db)
        getattr(db, name)(target)
        check(count(db, table) == 1, "did not delete exactly one row")
        check(db.fetch_one(f"SELECT id FROM {table} WHERE id=?", (keep,)), "deleted the wrong row")

    def no_op(key):
        def run():
            db = empty_db()
            make(db)
            before = count(db, table)
            try:
                getattr(db, name)(key)
            except PAST_INT64_OK if abs(key or 0) > INT64_MAX else CLEAN:
                pass
            except Exception as e:  # noqa: BLE001
                raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None
            check(count(db, table) == before, "deleted rows for a missing id")
        return run

    add(call, "happy", "deletes only the target", happy)
    add(call, "zero", "id 0 is a no-op", no_op(0))
    add(call, "null", "id None is a no-op", no_op(None))
    add(call, "min", "id -1 / below int64 is a no-op", lambda: (no_op(-1)(), no_op(PAST_MIN)()))
    add(call, "max", "id int64 max / past it is a no-op",
        lambda: (no_op(INT64_MAX)(), no_op(PAST_MAX)()))


def _mk_exp(db: Database) -> int:
    return db.upsert_work_experience("Org", "Pos", "", "", "", False, "2020-01-01", None)


def _mk_app(db: Database) -> int:
    return db.create_application(None, 1, "P", "C", rd.dumps(rd.build(db, None)))


_counter = iter(range(10**9))
_delete_cases("delete_keyword", "keyword", lambda db: db.add_keyword(f"k{next(_counter)}"))
_delete_cases("delete_work_experience", "work_experience", _mk_exp)
_delete_cases("delete_bullet_point", "bullet_point",
              lambda db: db.upsert_bullet_point(_mk_exp(db), "b"))
_delete_cases("delete_education", "education",
              lambda db: db.upsert_education("D", "S", "", "", "", "", False, "", None))
_delete_cases("delete_language", "language",
              lambda db: db.upsert_language(f"L{next(_counter)}", "C1"))
_delete_cases("delete_project", "project",
              lambda db: db.upsert_project("P", "", "", None, False, ""))
_delete_cases("delete_template", "resume_template",
              lambda db: db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5))
_delete_cases("delete_profile", "profile",
              lambda db: db.upsert_profile(f"P{next(_counter)}"))
_delete_cases("delete_application", "job_application", _mk_app)
_delete_cases("delete_application_referral", "application_referral",
              lambda db: db.add_application_referral(_mk_app(db), "R"))


@case("Database.delete_contact_websites", "happy", "removes only that contact's websites")
def _():
    db = empty_db()
    cid = db.upsert_contact("A", "", "", "")
    db.add_contact_website(cid, "GH", "https://g")
    db.delete_contact_websites(cid)
    check(db.get_contact_websites(cid) == [], "not deleted")


@case("Database.delete_contact_websites", "null", "None is a no-op")
def _():
    db = empty_db()
    cid = db.upsert_contact("A", "", "", "")
    db.add_contact_website(cid, "GH", "https://g")
    db.delete_contact_websites(None)
    check(len(db.get_contact_websites(cid)) == 1, "deleted")


@case("Database.delete_profile", "happy", "applications keep working with profile_id NULL")
def _():
    db, profile_id = fixture_db()
    app_id = new_app(db, profile_id)
    db.delete_profile(profile_id)
    app = db.get_application(app_id)
    check(app["profile_id"] is None, "profile_id not nulled")
    rd.load(app["resume_doc"])


# ── Database: writes (round trip, required fields, stale ids, sizes) ─────


def _roundtrip(row: dict | None, expected: dict) -> None:
    check(row is not None, "row missing")
    bad = {k: (row.get(k), v) for k, v in expected.items() if row.get(k) != v}
    check(not bad, f"stored != given: {str(bad)[:200]}")


def _write_cases(call: str, insert: Callable[[Database, dict], int],
                 update: Callable[[Database, int, dict], object] | None,
                 read: Callable[[Database, int], dict | None],
                 fields: dict[str, object], required: tuple[str, ...],
                 update_call: str | None = None) -> None:
    """Round trip with typical / empty / 1-char / 100k-char values; required
    fields as None are rejected; updating a missing id must not report success.
    Update cases are filed under ``update_call`` when it is a separate method."""
    text = {k: v for k, v in fields.items() if isinstance(v, str)}
    variants = {
        "happy": ("typical values", fields),
        "zero": ("empty strings", {**fields, **{k: "" for k in text}}),
        "min": ("1-char strings", {**fields, **{k: "a" for k in text}}),
        "max": ("100k-char strings", {**fields, **{k: LONG + k for k in text}}),
    }

    def inserted(values: dict) -> Callable[[], None]:
        def run():
            db = empty_db()
            _roundtrip(read(db, insert(db, values)), values)
        return run

    def updated(values: dict) -> Callable[[], None]:
        def run():
            db = empty_db()
            rid = insert(db, fields)
            update(db, rid, values)
            _roundtrip(read(db, rid), values)
        return run

    upd = update_call or call
    for category, (label, values) in variants.items():
        add(call, category, f"insert round trip: {label}", inserted(values))
        if update is not None:
            add(upd, category, f"update round trip: {label}", updated(values))
    for field in required:
        add(call, "null", f"insert {field}=None rejected",
            lambda f=field: rejects(lambda: insert(empty_db(), {**fields, f: None})))
        if update is not None:
            def upd_null(f=field):
                db = empty_db()
                rid = insert(db, fields)
                rejects(lambda: update(db, rid, {**fields, f: None}))
            add(upd, "null", f"update {field}=None rejected", upd_null)
    if update is not None:
        def stale():
            db = empty_db()
            rejects(lambda: update(db, 987654, fields), CLEAN)
        add(upd, "min", "update of a missing id is not reported as success", stale)


_write_cases(
    "Database.upsert_contact",
    lambda db, v: db.upsert_contact(v["name"], v["email"], v["phone"], v["location"]),
    None,
    lambda db, rid: db.fetch_one("SELECT * FROM contact WHERE id=?", (rid,)),
    {"name": "Ana", "email": "a@x.io", "phone": "+1", "location": "Porto"},
    ("name",),
)
_write_cases(
    "Database.update_contact",
    lambda db, v: db.upsert_contact(v["name"], v["email"], v["phone"], v["location"]),
    lambda db, rid, v: db.update_contact(rid, v["name"], v["email"], v["phone"], v["location"]),
    lambda db, rid: db.fetch_one("SELECT * FROM contact WHERE id=?", (rid,)),
    {"name": "Ana", "email": "a@x.io", "phone": "+1", "location": "Porto"},
    ("name",),
)
_write_cases(
    "Database.add_contact_website",
    lambda db, v: db.add_contact_website(db.upsert_contact("A", "", "", ""), v["label"], v["url"]),
    lambda db, rid, v: db.update_contact_website(rid, v["label"], v["url"]),
    lambda db, rid: db.fetch_one("SELECT * FROM contact_website WHERE id=?", (rid,)),
    {"label": "GitHub", "url": "https://github.com/a"},
    ("label", "url"),
    update_call="Database.update_contact_website",
)
_write_cases(
    "Database.upsert_work_experience",
    lambda db, v: db.upsert_work_experience(
        v["organization_name"], v["position_name"], v["organization_description"],
        v["organization_website"], v["location"], v["is_ongoing"], v["start_date"],
        v["end_date"]),
    lambda db, rid, v: db.upsert_work_experience(
        v["organization_name"], v["position_name"], v["organization_description"],
        v["organization_website"], v["location"], v["is_ongoing"], v["start_date"],
        v["end_date"], id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM work_experience WHERE id=?", (rid,)),
    {"organization_name": "Acme", "position_name": "Dev", "organization_description": "d",
     "organization_website": "https://a", "location": "L", "is_ongoing": 0,
     "start_date": "2020-01-01", "end_date": "2021-01-01"},
    ("organization_name", "position_name"),
)
_write_cases(
    "Database.upsert_bullet_point",
    lambda db, v: db.upsert_bullet_point(_mk_exp(db), v["text"], v["sort_order"]),
    lambda db, rid, v: db.upsert_bullet_point(0, v["text"], v["sort_order"], id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM bullet_point WHERE id=?", (rid,)),
    {"text": "Did things", "sort_order": 3},
    ("text",),
)
_write_cases(
    "Database.update_bullet_text",
    lambda db, v: db.upsert_bullet_point(_mk_exp(db), v["text"]),
    lambda db, rid, v: db.update_bullet_text(rid, v["text"]),
    lambda db, rid: db.fetch_one("SELECT * FROM bullet_point WHERE id=?", (rid,)),
    {"text": "Did things"},
    ("text",),
)
_write_cases(
    "Database.upsert_education",
    lambda db, v: db.upsert_education(v["degree"], v["school"], v["school_url"], v["location"],
                                      v["field"], v["gpa"], False, v["start_date"], None),
    lambda db, rid, v: db.upsert_education(v["degree"], v["school"], v["school_url"],
                                           v["location"], v["field"], v["gpa"], False,
                                           v["start_date"], None, id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM education WHERE id=?", (rid,)),
    {"degree": "BSc", "school": "MIT", "school_url": "https://mit.edu", "location": "B",
     "field": "CS", "gpa": "4.0", "start_date": "2010-09-01"},
    ("degree", "school"),
)
_write_cases(
    "Database.upsert_language",
    lambda db, v: db.upsert_language(v["name"], v["proficiency_level"]),
    lambda db, rid, v: db.upsert_language(v["name"], v["proficiency_level"], id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM language WHERE id=?", (rid,)),
    {"name": "English", "proficiency_level": "Native"},
    ("name", "proficiency_level"),
)
_write_cases(
    "Database.upsert_project",
    lambda db, v: db.upsert_project(v["name"], v["link"], v["start_date"], None, False, v["text"]),
    lambda db, rid, v: db.upsert_project(v["name"], v["link"], v["start_date"], None, False,
                                         v["text"], id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM project WHERE id=?", (rid,)),
    {"name": "Tool", "link": "https://t", "start_date": "2022-01", "text": "Built it"},
    ("name",),
)
_write_cases(
    "Database.upsert_profile",
    lambda db, v: db.upsert_profile(v["name"], v["summary"]),
    lambda db, rid, v: db.upsert_profile(v["name"], v["summary"], id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM profile WHERE id=?", (rid,)),
    {"name": "Backend", "summary": "I build services."},
    ("name",),
)
_write_cases(
    "Database.update_profile_summary",
    lambda db, v: db.upsert_profile("P", v["summary"]),
    lambda db, rid, v: db.update_profile_summary(rid, v["summary"]),
    lambda db, rid: db.fetch_one("SELECT * FROM profile WHERE id=?", (rid,)),
    {"summary": "I build services."},
    (),
)
na("Database.update_profile_summary", "null", "summary is nullable; None stores NULL")
_write_cases(
    "Database.upsert_template",
    lambda db, v: db.upsert_template(v["name"], v["font_family"], v["font_size"], 8, 8, 8, 8, 2, 5),
    lambda db, rid, v: db.upsert_template(v["name"], v["font_family"], v["font_size"],
                                          8, 8, 8, 8, 2, 5, id=rid),
    lambda db, rid: db.fetch_one("SELECT * FROM resume_template WHERE id=?", (rid,)),
    {"name": "Classic", "font_family": "Arial", "font_size": 11.0},
    ("name", "font_family", "font_size"),
)
_write_cases(
    "Database.add_application_referral",
    lambda db, v: db.add_application_referral(_mk_app(db), v["name"], v["email"], v["phone"],
                                              v["linkedin_url"], v["description"]),
    lambda db, rid, v: db.update_application_referral(rid, v["name"], v["email"], v["phone"],
                                                      v["linkedin_url"], v["description"]),
    lambda db, rid: db.get_referral(rid),
    {"name": "Jo", "email": "jo@x.io", "phone": "1", "linkedin_url": "https://l",
     "description": "met at a meetup"},
    ("name",),
    update_call="Database.update_application_referral",
)


@case("Database.upsert_bullet_point", "max", "sort_order int64 max ok; past it rejected cleanly")
def _():
    db = empty_db()
    exp = _mk_exp(db)
    db.upsert_bullet_point(exp, "t", INT64_MAX)
    rejects(lambda: db.upsert_bullet_point(exp, "t", PAST_MAX), PAST_INT64_OK)


@case("Database.upsert_bullet_point", "null", "work_experience_id None / missing rejected")
def _():
    db = empty_db()
    rejects(lambda: db.upsert_bullet_point(None, "t"))
    rejects(lambda: db.upsert_bullet_point(424242, "t"))


@case("Database.upsert_work_experience", "max", "dates year 9999 and year 1 stored as given")
def _():
    db = empty_db()
    rid = db.upsert_work_experience("O", "P", "", "", "", True, "0001-01-01", "9999-12-31")
    row = db.fetch_one("SELECT * FROM work_experience WHERE id=?", (rid,))
    check((row["start_date"], row["end_date"], row["is_ongoing"]) ==
          ("0001-01-01", "9999-12-31", 1), f"{row}")


@case("Database.upsert_work_experience", "null", "is_ongoing None rejected (code-only input)")
def _():
    db = empty_db()
    rejects(lambda: db.upsert_work_experience("O", "P", "", "", "", None, "", None), CODE_ONLY)


@case("Database.upsert_template", "min", "font size 0 / negative margins rejected")
def _():
    db = empty_db()
    rejects(lambda: db.upsert_template("T", "Arial", 0, 8, 8, 8, 8, 2, 5))
    rejects(lambda: db.upsert_template("T", "Arial", 11, -1, 8, 8, 8, 2, 5))


@case("Database.upsert_template", "max", "min bullets > max bullets rejected")
def _():
    rejects(lambda: empty_db().upsert_template("T", "Arial", 11, 8, 8, 8, 8, 9, 1))


@case("Database.upsert_language", "happy", "same name updates in place, returns its id")
def _():
    db = empty_db()
    first = db.upsert_language("English", "B2")
    db.upsert_language("German", "A1")
    check(db.upsert_language("English", "C1") == first, "wrong id")
    check(count(db, "language") == 2, "duplicate row")


@case("Database.upsert_language", "min", "rename onto an existing name rejected cleanly")
def _():
    db = empty_db()
    db.upsert_language("English", "B2")
    other = db.upsert_language("German", "A1")
    rejects(lambda: db.upsert_language("English", "A1", id=other))


@case("Database.upsert_profile", "min", "duplicate name rejected cleanly")
def _():
    db = empty_db()
    db.upsert_profile("Backend")
    rejects(lambda: db.upsert_profile("Backend"))


@case("Database.set_language_order", "happy", "ids define the order")
def _():
    db = empty_db()
    a, b = db.upsert_language("A", "x"), db.upsert_language("B", "x")
    db.set_language_order([b, a])
    check([l["name"] for l in db.get_languages()] == ["B", "A"], "order")


@case("Database.set_language_order", "zero", "[] changes nothing")
def _():
    db = empty_db()
    db.upsert_language("A", "x")
    db.set_language_order([])
    check(count(db, "language") == 1, "changed")


@case("Database.set_language_order", "null", "None rejected (code-only input), order unchanged")
def _():
    db = empty_db()
    db.upsert_language("A", "x")
    rejects(lambda: db.set_language_order(None), CODE_ONLY)
    check(db.get_languages()[0]["sort_order"] == 0, "order changed")


@case("Database.set_language_order", "min", "unknown ids ignored")
def _():
    db = empty_db()
    a = db.upsert_language("A", "x")
    db.set_language_order([-1, a])
    check(db.get_languages()[0]["sort_order"] == 1, "position not applied")


@case("Database.set_language_order", "max", "1000 languages reordered")
def _():
    db = empty_db()
    with db.transaction():
        ids = [db.upsert_language(f"L{i:04d}", "x") for i in range(1000)]
    db.set_language_order(list(reversed(ids)))
    check(db.get_languages()[0]["name"] == "L0999", "not reversed")


# keywords ------------------------------------------------------------------


@case("Database.add_keyword", "happy", "returns the new id")
def _():
    db = empty_db()
    kid = db.add_keyword("Python")
    check(db.fetch_one("SELECT name FROM keyword WHERE id=?", (kid,))["name"] == "Python", "id")


@case("Database.add_keyword", "min", "an existing name returns that keyword's id")
def _():
    db = empty_db()
    python = db.add_keyword("Python")
    db.add_keyword("Rust")
    got = db.add_keyword("Python")
    check(got == python, f"returned {got} (Python is {python})")


@case("Database.add_keyword", "zero", "empty name rejected")
def _():
    rejects(lambda: empty_db().add_keyword(""))


@case("Database.add_keyword", "null", "None rejected")
def _():
    rejects(lambda: empty_db().add_keyword(None))


@case("Database.add_keyword", "max", "100k-char name stored")
def _():
    db = empty_db()
    kid = db.add_keyword(LONG)
    check(db.fetch_one("SELECT name FROM keyword WHERE id=?", (kid,))["name"] == LONG, "lost")


def _link_cases(call: str, owner: Callable[[Database], int],
                setter: Callable[[Database, int, list], None],
                getter: Callable[[Database, int], list[int]]) -> None:
    def setup():
        db = empty_db()
        k1, k2 = db.add_keyword("a"), db.add_keyword("b")
        oid = owner(db)
        setter(db, oid, [k1, k2])
        return db, oid, [k1, k2]

    def happy():
        db, oid, ks = setup()
        check(sorted(getter(db, oid)) == sorted(ks), "not linked")

    def zero():
        db, oid, _ = setup()
        setter(db, oid, [])
        check(getter(db, oid) == [], "not cleared")

    def keeps_links_on_failure(bad):
        """A call that fails must leave the links as they were; one that
        succeeds must link exactly the known ids."""
        def run():
            db, oid, ks = setup()
            try:
                setter(db, oid, bad)
            except Exception:  # noqa: BLE001 - only the state afterwards matters here
                got = sorted(getter(db, oid))
                check(got == sorted(ks), f"partial write: links now {got} (were {sorted(ks)})")
                return
            got = sorted(getter(db, oid))
            check(got == sorted(k for k in bad or [] if k in ks), f"links now {got}")
        return run

    def null():
        keeps_links_on_failure(None)()
        db, oid, _ = setup()
        rejects(lambda: setter(db, oid, None), CODE_ONLY)

    def duplicates_and_many():
        db = empty_db()
        with db.transaction():
            ks = [db.add_keyword(f"k{i}") for i in range(500)]
        oid = owner(db)
        setter(db, oid, ks + ks[:10])
        check(len(getter(db, oid)) == 500, "duplicates or rows lost")

    add(call, "happy", "links set", happy)
    add(call, "zero", "[] clears", zero)
    add(call, "null", "None: clean error and links kept", null)
    add(call, "min", "unknown keyword id: links kept (no partial write)",
        keeps_links_on_failure([-1]))
    add(call, "max", "500 ids with duplicates", duplicates_and_many)


_link_cases("Database.set_bullet_point_keywords",
            lambda db: db.upsert_bullet_point(_mk_exp(db), "b"),
            lambda db, oid, ks: db.set_bullet_point_keywords(oid, ks),
            lambda db, oid: db.get_bullet_point_keywords(oid))
_link_cases("Database.set_project_keywords",
            lambda db: db.upsert_project("P", "", "", None, False, ""),
            lambda db, oid, ks: db.set_project_keywords(oid, ks),
            lambda db, oid: db.get_project_keywords(oid))
_link_cases("Database.set_profile_keywords",
            lambda db: db.upsert_profile(f"P{next(_counter)}"),
            lambda db, oid, ks: db.set_profile_keywords(oid, ks),
            lambda db, oid: [k["id"] for k in db.get_profile_keywords(oid)])


# settings --------------------------------------------------------------------

_ORDER = json.dumps(["contact", "summary", "experience"])
_ENABLED = json.dumps({"contact": 1, "summary": 0})


@case("Database.save_settings", "happy", "round trip; new resumes use the layout")
def _():
    db = empty_db()
    db.save_settings(_ORDER, _ENABLED, None, "/tmp/out", "{company}", "MMM YYYY")
    s = db.get_settings()
    check((s["section_order"], s["date_format"]) == (_ORDER, "MMM YYYY"), f"{s}")
    kinds = [x["kind"] for x in rd.build(db, None)["main"]["sections"]]
    check(kinds[:3] == ["contact", "summary", "experience"], f"{kinds}")


@case("Database.save_settings", "zero", "empty layout strings rejected (not JSON); nothing saved")
def _():
    db = empty_db()
    before = db.get_settings()
    rejects(lambda: db.save_settings("", "", None, "", "", ""))
    check(db.get_settings() == before, "partially saved")
    rd.build(db, None)


@case("Database.save_settings", "null", "None for required fields rejected")
def _():
    rejects(lambda: empty_db().save_settings(None, None, None))


@case("Database.save_settings", "min", "invalid JSON layout rejected (it would break build())")
def _():
    db = empty_db()
    rejects(lambda: db.save_settings("not json", "{", None))


@case("Database.save_settings", "max", "JSON null layout: new resumes still build")
def _():
    db = empty_db()
    try:
        db.save_settings("null", "null", None)
    except CLEAN:
        return
    rd.build(db, None)


@case("Database.save_settings", "max", "default_template_id of a missing template rejected")
def _():
    rejects(lambda: empty_db().save_settings(_ORDER, _ENABLED, 999))


@case("Database.save_profile_settings", "happy", "round trip")
def _():
    db = empty_db()
    pid = db.upsert_profile("P")
    db.save_profile_settings(pid, _ORDER, _ENABLED)
    check(db.get_profile_settings(pid)["section_order"] == _ORDER, "lost")


@case("Database.save_profile_settings", "null", "profile_id None rejected")
def _():
    db = empty_db()
    db.upsert_profile("P")
    rejects(lambda: db.save_profile_settings(None, _ORDER, _ENABLED))


@case("Database.save_profile_settings", "zero", "None layout -> app settings used")
def _():
    db = empty_db()
    pid = db.upsert_profile("P")
    db.save_profile_settings(pid, None, None)
    rd.build(db, pid)


@case("Database.save_profile_settings", "min", "missing profile rejected")
def _():
    rejects(lambda: empty_db().save_profile_settings(4242, _ORDER, _ENABLED))


# applications ------------------------------------------------------------------


@case("Database.create_application", "happy", "row + doc + referrals")
def _():
    db, pid = fixture_db()
    doc = rd.dumps(rd.build(db, pid))
    aid = db.create_application(pid, 1, "Dev", "Acme", doc, "2026-01-01", "https://j", "desc",
                                [{"name": "Jo"}])
    app = db.get_application(aid)
    check(app["resume_doc"] == doc and app["date_created"], f"{app}")
    check(len(db.get_application_referrals(aid)) == 1, "referral lost")


@case("Database.create_application", "zero", "empty resume_doc rejected (it cannot be opened)")
def _():
    rejects(lambda: empty_db().create_application(None, 1, "Dev", "Acme", ""))


@case("Database.create_application", "null", "resume_doc None rejected")
def _():
    rejects(lambda: empty_db().create_application(None, 1, "Dev", "Acme", None))


@case("Database.create_application", "null", "status_id None / company None rejected")
def _():
    db = empty_db()
    doc = rd.dumps(rd.build(db, None))
    rejects(lambda: db.create_application(None, None, "Dev", "Acme", doc))
    rejects(lambda: db.create_application(None, 1, "Dev", None, doc))


@case("Database.create_application", "min", "status 0 / missing profile rejected")
def _():
    db = empty_db()
    doc = rd.dumps(rd.build(db, None))
    rejects(lambda: db.create_application(None, 0, "Dev", "Acme", doc))
    rejects(lambda: db.create_application(4242, 1, "Dev", "Acme", doc))


@case("Database.create_application", "min", "invalid JSON resume_doc rejected")
def _():
    rejects(lambda: empty_db().create_application(None, 1, "Dev", "Acme", "{not json"))


@case("Database.create_application", "max", "100k-char names, 5 MB document")
def _():
    db = empty_db()
    doc = rd.build(db, None)
    doc["main"]["sections"][1]["data"]["text"] = "y" * 5_000_000
    text = rd.dumps(doc)
    aid = db.create_application(None, 1, LONG, LONG, text)
    check(db.get_application(aid)["resume_doc"] == text, "doc truncated")


@case("Database.save_resume_doc", "happy", "saves + bumps date_last_updated")
def _():
    db = empty_db()
    aid = _mk_app(db)
    db.execute("UPDATE job_application SET date_last_updated='2000-01-01' WHERE id=?", (aid,))
    db.save_resume_doc(aid, '{"doc_version": 1}')
    app = db.get_application(aid)
    check(app["resume_doc"] == '{"doc_version": 1}' and app["date_last_updated"] != "2000-01-01",
          f"{app['date_last_updated']}")


@case("Database.save_resume_doc", "min", "missing application is not reported as success")
def _():
    rejects(lambda: empty_db().save_resume_doc(4242, MIN_DOC))


@case("Database.save_resume_doc", "null", "None document rejected")
def _():
    db = empty_db()
    aid = _mk_app(db)
    rejects(lambda: db.save_resume_doc(aid, None))


@case("Database.save_resume_doc", "zero", "empty document rejected")
def _():
    db = empty_db()
    aid = _mk_app(db)
    rejects(lambda: db.save_resume_doc(aid, ""))


@case("Database.update_application_job_fields", "happy", "job fields only; doc untouched")
def _():
    db = empty_db()
    aid = _mk_app(db)
    before = db.get_application(aid)["resume_doc"]
    db.update_application_job_fields(aid, "NewCo", "Lead", None)
    app = db.get_application(aid)
    check((app["company_name"], app["position_name"], app["job_posting_url"]) ==
          ("NewCo", "Lead", None) and app["resume_doc"] == before, f"{app}")


@case("Database.update_application_job_fields", "null", "company None rejected")
def _():
    db = empty_db()
    aid = _mk_app(db)
    rejects(lambda: db.update_application_job_fields(aid, None, "Lead", None))


@case("Database.update_application_job_fields", "min", "missing application not reported as success")
def _():
    rejects(lambda: empty_db().update_application_job_fields(4242, "A", "B", None))


@case("Database.set_resume_pdf_path", "happy", "stored")
def _():
    db = empty_db()
    aid = _mk_app(db)
    db.set_resume_pdf_path(aid, "/x/y.pdf")
    check(db.get_application(aid)["resume_pdf_path"] == "/x/y.pdf", "lost")


@case("Database.set_resume_pdf_path", "max", "100k-char path stored")
def _():
    db = empty_db()
    aid = _mk_app(db)
    db.set_resume_pdf_path(aid, LONG)
    check(db.get_application(aid)["resume_pdf_path"] == LONG, "lost")


@case("Database.clone_application", "happy", "copy of the source document")
def _():
    db = empty_db()
    src = _mk_app(db)
    new = db.clone_application(src, "B", "P", None, "", 1)
    check(db.get_application(new)["resume_doc"] == db.get_application(src)["resume_doc"], "doc")


@case("Database.clone_application", "zero", "source id 0 rejected")
def _():
    rejects(lambda: empty_db().clone_application(0, "B", "P", None, "", 1))


@case("Database.clone_application", "null", "source id None rejected")
def _():
    rejects(lambda: empty_db().clone_application(None, "B", "P", None, "", 1))


@case("Database.clone_application", "max", "source id past int64 rejected cleanly")
def _():
    rejects(lambda: empty_db().clone_application(PAST_MAX, "B", "P", None, "", 1), PAST_INT64_OK)


@case("Database.add_application_referral", "min", "missing application rejected")
def _():
    rejects(lambda: empty_db().add_application_referral(4242, "Jo"))


# ── resume document: build / load / dumps ─────────────────────────────────


@case("doc.build", "happy", "typical library: every kind present, renders")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid, [])
    check({s["kind"] for s in doc["main"]["sections"]} == set(REGISTRY), "kinds")
    is_pdf(quietly(lambda: render_main(json.dumps(doc["main"]))))


@case("doc.build", "zero", "empty library: builds and renders")
def _():
    doc = rd.build(empty_db(), None, [])
    is_pdf(quietly(lambda: render_main(json.dumps(doc["main"]))))


@case("doc.build", "null", "profile None and extra_kw_ids None")
def _():
    db, _ = fixture_db()
    rd.build(db, None, None)


@case("doc.build", "min", "profile id 0 / -1 / missing behave like no profile")
def _():
    db, _ = fixture_db()
    for pid in (0, -1, 4242):
        doc = rd.build(db, pid, [])
        check(doc["origin"]["profile_keyword_ids"] == [], f"profile {pid}: keywords")


@case("doc.build", "min", "extra keyword ids unknown / 0 are dropped")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid, [0, -1, 4242])
    check(all(k in {i for i in rd.keyword_ids(doc)} for k in []), "")
    check(not ({0, -1, 4242} & set(rd.keyword_ids(doc))), "unknown ids kept")


@case("doc.build", "max", "large library (300 jobs x 30 bullets) builds and renders")
def _():
    db = empty_db()
    with db.transaction():
        for j in range(300):
            exp = db.upsert_work_experience(f"Org {j}", "Dev", "", "", "", False,
                                            f"{1700 + j}-01-01", None)
            for b in range(30):
                db.upsert_bullet_point(exp, f"Bullet {j}.{b} " + "w " * 20, b)
    doc = timed(lambda: rd.build(db, None, []), 10)
    is_pdf(timed(lambda: quietly(lambda: render_main(json.dumps(doc["main"]))), 30))


@case("doc.build", "max", "profile id past int64: like no profile or clean error")
def _():
    db, _ = fixture_db()
    try:
        rd.build(db, PAST_MAX, [])
    except PAST_INT64_OK:
        pass
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None


@case("doc.dumps", "happy", "round trip through load")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    check(rd.load(rd.dumps(doc)) == doc, "round trip changed the doc")


@case("doc.dumps", "max", "non-ASCII and 100k text kept verbatim")
def _():
    doc = rd.build(empty_db(), None)
    doc["main"]["sections"][1]["data"]["text"] = "Zoë 名前 שלום 👩‍💻 " + LONG
    check(rd.load(rd.dumps(doc))["main"]["sections"][1]["data"]["text"].endswith(LONG), "lost")


@case("doc.load", "happy", "a built doc")
def _():
    rd.load(rd.dumps(rd.build(empty_db(), None)))


@case("doc.load", "zero", "'' and '{}' rejected cleanly")
def _():
    rejects(lambda: rd.load(""))
    rejects(lambda: rd.load("{}"))


@case("doc.load", "null", "None and 'null' rejected cleanly")
def _():
    rejects(lambda: rd.load(None))
    rejects(lambda: rd.load("null"))


@case("doc.load", "null", "main / origin / sections null rejected cleanly")
def _():
    for text in ('{"doc_version": 1, "main": null}', '{"doc_version": 1, "origin": null}',
                 '{"doc_version": 1, "main": {"sections": null}}'):
        rejects(lambda t=text: rd.load(t))


@case("doc.load", "min", "doc_version 0 / -1 / true / '1' rejected; wrong shapes rejected cleanly")
def _():
    for text in ('{"doc_version": 0}', '{"doc_version": -1}', '{"doc_version": true}',
                 '{"doc_version": "1"}', "[]", "1", '"x"',
                 '{"doc_version": 1, "main": {"sections": [1]}}'):
        rejects(lambda t=text: rd.load(t))


@case("doc.load", "max", "doc_version past this app rejected; 5 MB doc loads")
def _():
    rejects(lambda: rd.load('{"doc_version": 99999999999999999999}'))
    doc = rd.build(empty_db(), None)
    doc["main"]["sections"][1]["data"]["text"] = "y" * 5_000_000
    timed(lambda: rd.load(rd.dumps(doc)), 5)


@case("doc.find_section", "zero", "main without sections -> None")
def _():
    check(rd.find_section({}, "contact") is None, "found")


@case("doc.keyword_ids", "zero", "doc without a keywords section -> []")
def _():
    check(rd.keyword_ids({"main": {"sections": []}}) == [], "not []")


@case("doc.set_keywords", "happy", "ids from the library are added")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    kws = db.get_keywords()
    rd.set_keywords(doc, [kws[0]["id"]], kws)
    check(rd.keyword_ids(doc) == [kws[0]["id"]], "not set")


@case("doc.set_keywords", "zero", "[] clears the section")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    rd.set_keywords(doc, [], db.get_keywords())
    check(rd.keyword_ids(doc) == [], "not cleared")


@case("doc.set_keywords", "null", "ids None rejected (code-only input)")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    rejects(lambda: rd.set_keywords(doc, None, db.get_keywords()), CODE_ONLY)


@case("doc.set_keywords", "min", "unknown id dropped")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    rd.set_keywords(doc, [4242], db.get_keywords())
    check(rd.keyword_ids(doc) == [], "unknown kept")


@case("doc.iter_items", "zero", "empty main yields nothing")
def _():
    check(list(rd.iter_items({})) == [], "items")


@case("doc.iter_items", "happy", "every node of the typical doc")
def _():
    db, pid = fixture_db()
    check(len(list(rd.iter_items(rd.build(db, pid)["main"]))) > 20, "too few")


# ── resume document: promote / refresh ──────────────────────────────────


def _bullet(doc: dict) -> tuple[dict, dict]:
    job = rd.find_section(doc["main"], "experience")["items"][0]
    return job["bullets"][0], job


@case("doc.promote_item", "happy", "bullet text saved to library + origin + stored doc")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    doc = rd.load(db.get_application(aid)["resume_doc"])
    bullet, job = _bullet(doc)
    bullet["text"] = "Promoted"
    rd.promote_item(db, aid, doc, s_experience.BULLET, bullet, job)
    check(db.fetch_one("SELECT text FROM bullet_point WHERE id=?",
                       (bullet["origin_id"],))["text"] == "Promoted", "library")
    check("Promoted" in db.get_application(aid)["resume_doc"], "stored doc")


@case("doc.promote_item", "zero", "empty text saved")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    doc = rd.load(db.get_application(aid)["resume_doc"])
    bullet, job = _bullet(doc)
    bullet["text"] = ""
    rd.promote_item(db, aid, doc, s_experience.BULLET, bullet, job)
    check(db.fetch_one("SELECT text FROM bullet_point WHERE id=?",
                       (bullet["origin_id"],))["text"] == "", "not saved")


@case("doc.promote_item", "null", "None fields are saved as '' (defined mapping)")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    doc = rd.load(db.get_application(aid)["resume_doc"])
    job = rd.find_section(doc["main"], "experience")["items"][0]
    job["organization_name"] = None
    rd.promote_item(db, aid, doc, s_experience.EXPERIENCE, job, None)
    row = db.fetch_one("SELECT organization_name FROM work_experience WHERE id=?",
                       (job["origin_id"],))
    check(row["organization_name"] == "", f"{row}")


@case("doc.promote_item", "min", "row deleted, no recreate: not reported as success")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    doc = rd.load(db.get_application(aid)["resume_doc"])
    bullet, job = _bullet(doc)
    db.delete_bullet_point(bullet["origin_id"])
    bullet["text"] = "Into the void"
    rejects(lambda: rd.promote_item(db, aid, doc, s_experience.BULLET, bullet, job))


@case("doc.promote_item", "min", "missing application: not reported as success")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, job = _bullet(doc)
    bullet["text"] = "No app"
    rejects(lambda: rd.promote_item(db, 4242, doc, s_experience.BULLET, bullet, job))


@case("doc.promote_item", "max", "100k-char text saved")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    doc = rd.load(db.get_application(aid)["resume_doc"])
    bullet, job = _bullet(doc)
    bullet["text"] = LONG
    rd.promote_item(db, aid, doc, s_experience.BULLET, bullet, job)
    check(db.fetch_one("SELECT text FROM bullet_point WHERE id=?",
                       (bullet["origin_id"],))["text"] == LONG, "lost")


@case("doc.promote_check", "happy", "ok / conflict / deleted")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, job = _bullet(doc)
    status = rd.promote_check(db, s_experience.BULLET, bullet, job, doc["origin"])
    check(status not in ("conflict", "deleted"), f"{status}")
    db.update_bullet_text(bullet["origin_id"], "changed elsewhere")
    check(rd.promote_check(db, s_experience.BULLET, bullet, job, doc["origin"]) == "conflict",
          "no conflict")
    db.delete_bullet_point(bullet["origin_id"])
    check(rd.promote_check(db, s_experience.BULLET, bullet, job, doc["origin"]) == "deleted",
          "not deleted")


@case("doc.promote_check", "null", "node without origin_id: clean answer")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    _, job = _bullet(doc)
    node = {"uid": "x", "origin_id": None, "text": "new"}
    try:
        rd.promote_check(db, s_experience.BULLET, node, job, doc["origin"])
    except CLEAN:
        pass


@case("doc.refresh", "happy", "library edits flow into origin")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, _ = _bullet(doc)
    db.update_bullet_text(bullet["origin_id"], "Library edit")
    plan = rd.refresh(db, doc)
    rd.apply_refresh(doc, plan)
    check(bullet["text"] == "Library edit", "not applied")


@case("doc.refresh", "zero", "library emptied: the resume keeps everything")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    before = json.dumps(doc["main"])
    for table in ("bullet_point", "work_experience", "education", "language", "project"):
        db.execute(f"DELETE FROM {table}")
    rd.apply_refresh(doc, rd.refresh(db, doc))
    check(json.dumps(doc["main"]) == before, "main changed")


@case("doc.refresh", "null", "doc with profile None and a minimal origin")
def _():
    db, _ = fixture_db()
    doc = rd.load('{"doc_version": 1}')
    rd.apply_refresh(doc, rd.refresh(db, doc))


@case("doc.refresh", "max", "1000 new library rows: refresh under 5 s")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    exp = db.get_work_experiences()[0]["id"]
    with db.transaction():
        for i in range(1000):
            db.upsert_bullet_point(exp, f"new {i}", 100 + i)
    plan = timed(lambda: rd.refresh(db, doc), 5)
    check(plan.added >= 1000, f"added {plan.added}")


@case("doc.apply_refresh", "min", "keep_mine with unknown indexes is ignored")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    rd.apply_refresh(doc, rd.refresh(db, doc), {-1, 999})


# ── section kinds ──────────────────────────────────────────────────────────


for _key, _kind in REGISTRY.items():
    add(f"sections.{_key}.snapshot", "zero", "empty library",
        lambda k=_kind: k.snapshot(empty_db(), None))
    add(f"sections.{_key}.snapshot", "happy", "typical library",
        lambda k=_kind: k.snapshot(*fixture_db()))
    add(f"sections.{_key}.initial", "zero", "empty origin and ctx",
        lambda k=_kind: k.initial({}, {}))
    add(f"sections.{_key}.to_view", "zero", "empty section",
        lambda k=_kind: k.to_view({}, {}))
    add(f"sections.{_key}.to_view", "null", "section with data/items None",
        lambda k=_kind, key=_key: k.to_view({"kind": key, "data": None, "items": None}, {}))


@case("sections.*.to_view", "null", "every field None renders as ''")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    for _, item_type, node, _ in rd.iter_items(doc["main"]):
        for field in item_type.fields:
            node[field] = None
    view = view_model(doc["main"])
    check(view["experiences"][0]["org"] == "" and view["contact"]["name"] == "", "not ''")
    is_pdf(quietly(lambda: render_main(json.dumps(doc["main"]))))


@case("sections.*.to_view", "min", "non-string date (corrupt doc) handled cleanly")
def _():
    section = {"kind": "experience", "items": [{"start_date": 2020, "end_date": None}]}
    try:
        REGISTRY["experience"].to_view(section, {})
    except CLEAN:
        pass
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None


@case("sections.reset", "happy", "restores own fields")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, job = _bullet(doc)
    original = bullet["text"]
    bullet["text"] = "edited"
    check(diff(s_experience.BULLET, bullet, doc["origin"], job), "no diff")
    reset(s_experience.BULLET, bullet, doc["origin"], job)
    check(bullet["text"] == original, "not reset")


@case("sections.reset", "null", "node without origin: unchanged, no diff")
def _():
    node = {"uid": "x", "origin_id": None, "name": "Esperanto", "proficiency_level": "A1"}
    check(not diff(s_languages.LANGUAGE, node, {}), "diff")
    check(reset(s_languages.LANGUAGE, node, {})["name"] == "Esperanto", "changed")


@case("sections.reset", "zero", "empty origin: unchanged")
def _():
    node = {"uid": "x", "origin_id": 1, "label": "GH", "url": "u"}
    reset(s_contact.WEBSITE, node, {}, {"websites": []})
    check(node["url"] == "u", "changed")


# ── rendering ──────────────────────────────────────────────────────────────


def _main_with_style(**style) -> dict:
    db, pid = fixture_db()
    main = rd.build(db, pid)["main"]
    main["style"].update(style)
    return main


@case("render.render_main", "happy", "typical resume")
def _():
    is_pdf(quietly(lambda: render_main(json.dumps(_main_with_style()))))


@case("render.render_main", "zero", "'{}' renders an empty page")
def _():
    is_pdf(quietly(lambda: render_main("{}")))


@case("render.render_main", "null", "'null' rejected (code-only input: the editor serializes main)")
def _():
    rejects(lambda: render_main("null"), CODE_ONLY)


@case("render.render_main", "min", "UI minimums: font 6, margins 0")
def _():
    main = _main_with_style(font_size=6, margin_top=0, margin_bottom=0, margin_left=0,
                            margin_right=0)
    is_pdf(quietly(lambda: render_main(json.dumps(main))))


@case("render.render_main", "max", "UI maximums: font 24, margins 60")
def _():
    main = _main_with_style(font_size=24, margin_top=60, margin_bottom=60, margin_left=60,
                            margin_right=60)
    is_pdf(quietly(lambda: render_main(json.dumps(main))))


@case("render.render_main", "max", "100k-char unbroken word and 20k words in a bullet")
def _():
    for text in (LONG, LONG_WORDS):
        main = _main_with_style()
        rd.find_section(main, "experience")["items"][0]["bullets"][0]["text"] = text
        is_pdf(timed(lambda m=main: quietly(lambda: render_main(json.dumps(m)))))


@case("render.render_main", "max", "Typst markup and odd URLs render literally")
def _():
    main = _main_with_style()
    data = rd.find_section(main, "contact")["data"]
    data["name"] = '#set page(width: 1mm) ] } " \\ <x> *b* $m$'
    data["websites"] = [{"uid": "w", "origin_id": None, "label": "x", "url": "not a url"}]
    is_pdf(quietly(lambda: render_main(json.dumps(main))))


@case("pdf.style_view", "happy", "template values pass through")
def _():
    v = quietly(lambda: style_view({"font_family": "Arial", "font_size": 10.5, "margin_top": 3}))
    check(v["font_size"] == 10.5 and v["margin_top"] == 3.0, f"{v}")


@case("pdf.style_view", "zero", "font size 0 -> default; margins 0 kept")
def _():
    v = quietly(lambda: style_view({"font_size": 0, "margin_left": 0}))
    check(v["font_size"] == 11.0 and v["margin_left"] == 0.0, f"{v}")


@case("pdf.style_view", "null", "None values -> the template defaults (font 11, margins 8)")
def _():
    v = quietly(lambda: style_view({"font_family": None, "font_size": None, "margin_top": None}))
    check(v["font_size"] == 11.0, f"font {v['font_size']}")
    check(v["margin_top"] == rd.STYLE_DEFAULTS["margin_top"], f"margin {v['margin_top']}")


@case("pdf.style_view", "min", "negative font size / margins rejected or clamped")
def _():
    v = quietly(lambda: style_view({"font_size": -1, "margin_left": -5}))
    check(v["font_size"] > 0 and v["margin_left"] >= 0, f"passed through: {v}")


@case("pdf.style_view", "max", "font 1000 / margins wider than A4 rejected or clamped")
def _():
    v = quietly(lambda: style_view({"font_size": 1000, "margin_left": 200, "margin_right": 200}))
    check(v["font_size"] <= 72 and v["margin_left"] + v["margin_right"] < 210,
          f"passed through: font {v['font_size']}, margins {v['margin_left']}+{v['margin_right']}")


@case("pdf.render_pdf", "happy", "a view model renders")
def _():
    is_pdf(quietly(lambda: render_pdf(view_model(_main_with_style()))))


@case("pdf.render_pdf", "zero", "{} rejected cleanly or renders")
def _():
    try:
        quietly(lambda: render_pdf({}))
    except CLEAN:
        pass
    except Exception as e:  # noqa: BLE001
        if type(e).__module__.split(".")[0] != "typst":
            raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None


# ── templates.format_date ────────────────────────────────────────────────


@case("templates.format_date", "happy", "ISO dates in every pattern")
def _():
    check(format_date("2023-05-01") == "2023", "YYYY")
    check(format_date("2023-05", "MMM YYYY") == "May 2023", "MMM YYYY")
    check(format_date("2023-05-01", "MM/YYYY") == "05/2023", "MM/YYYY")


@case("templates.format_date", "zero", "'' and masks -> ''; fmt '' -> ''")
def _():
    check(format_date("") == "" and format_date("____-__-__") == "", "mask")
    check(format_date("2023-05-01", "") == "", "empty fmt")


@case("templates.format_date", "null", "value None -> ''; fmt None rejected (code-only input)")
def _():
    check(format_date(None) == "", "value")
    rejects(lambda: format_date("2023-05-01", None), CODE_ONLY)


@case("templates.format_date", "min", "year 1 and invalid dates returned as typed")
def _():
    check(format_date("0001-01-01") in ("1", "0001"), format_date("0001-01-01"))
    check(format_date("2020-13-45") == "2020-13-45", "invalid date changed")


@case("templates.format_date", "max", "year 9999; year 10000 returned as typed; 100k text")
def _():
    check(format_date("9999-12-31") == "9999", "9999")
    check(format_date("10000-01-01") == "10000-01-01", "10000")
    check(format_date(LONG) == LONG, "long")


@case("templates.format_date", "min", "non-string value (corrupt doc) handled cleanly")
def _():
    try:
        out = format_date(2020)
    except CLEAN:
        return
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None
    check(out == "2020", f"{out!r}")


# ── version ────────────────────────────────────────────────────────────


@case("version.encode_version", "happy", "round trip")
def _():
    check(decode_version(encode_version((1, 2))) == (1, 2), "round trip")


@case("version.encode_version", "zero", "(0, 0) round trip")
def _():
    check(decode_version(encode_version((0, 0))) == (0, 0), "round trip")


@case("version.encode_version", "null", "None rejected (code-only input)")
def _():
    rejects(lambda: encode_version(None), CODE_ONLY)


@case("version.encode_version", "min", "negative parts rejected")
def _():
    rejects(lambda: encode_version((0, -1)))
    rejects(lambda: encode_version((-1, 0)))


@case("version.encode_version", "max", "minor 999 ok, 1000 rejected; major beyond int32 rejected")
def _():
    check(decode_version(encode_version((0, 999))) == (0, 999), "999")
    rejects(lambda: encode_version((0, 1000)))
    rejects(lambda: encode_version((2_200_000, 0)))


@case("version.decode_version", "null", "None rejected (code-only input)")
def _():
    rejects(lambda: decode_version(None), CODE_ONLY)


@case("version.decode_version", "min", "negative packed value rejected")
def _():
    rejects(lambda: decode_version(-1))


@case("version.is_compatible", "happy", "same major, newer minor only")
def _():
    check(is_compatible((1, 0), (1, 3)) and not is_compatible((1, 3), (1, 0))
          and not is_compatible((1, 0), (2, 0)), "rule")


@case("version.is_compatible", "zero", "(0,0) vs (0,0)")
def _():
    check(is_compatible((0, 0), (0, 0)), "not compatible")


@case("version.is_compatible", "null", "None rejected (code-only input)")
def _():
    rejects(lambda: is_compatible(None, (1, 0)), CODE_ONLY)


@case("version.version_str", "happy", "'1.0'")
def _():
    check(version_str((1, 0)) == "1.0", version_str((1, 0)))


# ── sync config / engine helpers ───────────────────────────────────────


def _config(text: str | None) -> SyncConfig:
    p = path("sync.json")
    if text is not None:
        p.write_text(text)
    return SyncConfig.load(p)


@case("SyncConfig.load", "happy", "saved values come back; file is 0600")
def _():
    p = path("sync.json")
    cfg = SyncConfig(sync_enabled=True, server_url="https://s", module_name="m",
                     identity_token="t", device_id="d")
    cfg.save(p)
    back = SyncConfig.load(p)
    check(back == cfg and back.is_ready(), f"{back}")
    check(oct(p.stat().st_mode & 0o777) == "0o600", oct(p.stat().st_mode & 0o777))


@case("SyncConfig.load", "zero", "missing / empty / '{}' file -> defaults with a device id")
def _():
    for text in (None, "", "{}"):
        cfg = _config(text)
        check(cfg.device_id and not cfg.is_ready(), f"{text!r}: {cfg}")


@case("SyncConfig.load", "null", "'null' / '[]' file -> defaults (documented: tolerates corrupt)")
def _():
    for text in ("null", "[]"):
        try:
            cfg = _config(text)
        except Exception as e:  # noqa: BLE001
            raise AssertionError(f"{text!r}: crashed with {type(e).__name__}: {e}") from None
        check(not cfg.is_ready(), f"{text!r}")


@case("SyncConfig.is_ready", "null", "null fields in the file -> not ready, no crash")
def _():
    cfg = _config('{"sync_enabled": true, "server_url": null, "module_name": null,'
                  ' "identity_token": null}')
    try:
        ready = cfg.is_ready()
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None
    check(not ready, "ready with null fields")


@case("SyncConfig.load", "min", "wrong-typed fields -> defaults, no crash later")
def _():
    cfg = _config('{"last_synced_seq": "abc", "sync_enabled": "no", "server_url": 5}')
    try:
        cfg.is_ready()
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"is_ready crashed with {type(e).__name__}: {e}") from None
    check(isinstance(cfg.last_synced_seq, int), f"last_synced_seq={cfg.last_synced_seq!r}")


@case("SyncConfig.load", "max", "1 MB token round trip")
def _():
    p = path("sync.json")
    SyncConfig(identity_token="t" * 1_000_000, device_id="d").save(p)
    check(len(SyncConfig.load(p).identity_token) == 1_000_000, "truncated")


@case("sync.read_data_version", "happy", "1.0 database")
def _():
    db = empty_db()
    check(sync_engine.read_data_version(db.db_path) == APP_VERSION, "version")


@case("sync.read_data_version", "zero", "zero-byte file -> (0, 0)")
def _():
    p = path("zero.db")
    p.write_bytes(b"")
    check(sync_engine.read_data_version(p) == (0, 0), "not (0,0)")


@case("sync.read_data_version", "null", "missing file: error, and no empty file left behind")
def _():
    p = path("missing.db")
    try:
        sync_engine.read_data_version(p)
    except Exception:  # noqa: BLE001 - any error is fine; the side effect is the finding
        pass
    check(not p.exists(), "created an empty database file as a side effect")


@case("sync.make_snapshot", "happy", "gzip payload + sha + chunks")
def _():
    db, _ = fixture_db()
    payload, sha, chunks = sync_engine.make_snapshot(db.db_path)
    check(payload and len(sha) == 64 and b"".join(chunks) == payload, "snapshot")


@case("sync.make_snapshot", "zero", "empty database")
def _():
    sync_engine.make_snapshot(empty_db().db_path)


# ── perf.trace ─────────────────────────────────────────────────────────


@case("perf.trace", "happy", "span/mark recorded when enabled")
def _():
    trace.enable(log_to_file=False)
    trace.reset()
    with trace.span("x", 1):
        trace.mark("y", 1, busy=True)
    check({r["ev"] for r in trace.records()} >= {"x", "y"}, f"{trace.records()}")


@case("perf.trace", "null", "token None / name '' work")
def _():
    with trace.span("", None):
        trace.mark("", None)


@case("perf.trace", "max", "token past int64 and 10k spans")
def _():
    trace.reset()
    for i in range(10_000):
        with trace.span("s", PAST_MAX):
            pass
    check(len(trace.records()) >= 10_000, "lost records")
    trace.reset()


# ── 1.0 migration ──────────────────────────────────────────────────────


def _legacy(apps: list[dict] | None = None) -> tuple[Path, int]:
    fx = quietly(lambda: build_fixture(path("legacy.db"), "typical"))
    make_legacy_db(fx.db_path)
    conn = sqlite3.connect(fx.db_path)
    for cols in apps or []:
        cols = {"status_id": 1, "position_name": "P", "company_name": "C",
                "date_created": "2025-01-01", **cols}
        conn.execute(f"INSERT INTO job_application ({', '.join(cols)}) VALUES "
                     f"({', '.join('?' * len(cols))})", tuple(cols.values()))
    conn.commit()
    conn.close()
    return fx.db_path, fx.profile_id


def _migrated(db_path: Path) -> Database:
    db = Database(db_path)
    quietly(db.connect)
    return db


@case("m1_resume_doc.migrate", "happy", "fixture apps converted and openable")
def _():
    db_path, pid = _legacy()
    insert_legacy_apps(db_path, pid)
    db = _migrated(db_path)
    for app in db.get_applications():
        rd.load(db.get_application(app["id"])["resume_doc"])


@case("m1_resume_doc.migrate", "zero", "no applications: converts nothing, version 1.0")
def _():
    db_path, _ = _legacy()
    db = _migrated(db_path)
    check(db.data_version() == APP_VERSION and count(db, "job_application") == 0, "state")


def _blocked(db_path: Path, app_columns: list[str]) -> str:
    """Connect must stop with MigrationBlocked naming every bad column, and
    leave the file exactly pre-1.0 (no conversion, no backup)."""
    try:
        _migrated(db_path)
    except MigrationBlocked as e:
        message = str(e)
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"unclear failure: {type(e).__name__}: {str(e)[:160]}") from None
    else:
        raise AssertionError("upgrade went ahead with unconvertible data")
    for column in app_columns:
        check(f"column {column}" in message and f"SET {column}=NULL" in message,
              f"{column} not named in the message")
    check("your data is unchanged" in message, "message doesn't say the data is unchanged")
    conn = sqlite3.connect(db_path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(job_application)")}
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    check("resume_doc" not in cols and version < 1000, "database was changed")
    check(not list(db_path.parent.glob(f"{db_path.name}.pre-1.0-*")), "backup made anyway")
    return message


_LEGACY_JSON = ("section_order", "sections_enabled", "contact_override", "websites_override",
                "experience_overrides", "included_experiences", "included_education",
                "included_projects", "included_languages", "included_bullets",
                "education_overrides", "keyword_list")


@case("m1_resume_doc.migrate", "null", "JSON 'null' in override columns: upgrade blocked, all named")
def _():
    db_path, _ = _legacy([{"profile_id": None, **{c: "null" for c in _LEGACY_JSON}}])
    _blocked(db_path, list(_LEGACY_JSON))


@case("m1_resume_doc.migrate", "min", "ids of deleted library rows are dropped")
def _():
    db_path, pid = _legacy([{"profile_id": pid if False else None,
                             "included_experiences": "[999, 1]",
                             "included_bullets": '{"999": [1]}',
                             "keyword_list": "[999]"}])
    db = _migrated(db_path)
    doc = rd.load(db.get_application(db.get_applications()[0]["id"])["resume_doc"])
    ids = [j["origin_id"] for j in rd.find_section(doc["main"], "experience")["items"]]
    check(ids == [1], f"{ids}")


@case("m1_resume_doc.migrate", "min", "one malformed application: blocked, named, fixable")
def _():
    db_path, _ = _legacy([{"profile_id": None, "included_bullets": "[1]"},
                          {"profile_id": None, "summary_text_override": "fine"}])
    message = _blocked(db_path, ["included_bullets"])
    check("job application 1 " in message and "application 2 " not in message, "wrong app")
    conn = sqlite3.connect(db_path)  # the suggested fix works
    conn.execute(message.split("To clear it: ")[1].split("\n")[0])
    conn.commit()
    conn.close()
    _migrated(db_path)


@case("m1_resume_doc.migrate", "max", "300 applications convert in under 30 s")
def _():
    db_path, pid = _legacy([{"profile_id": pid if False else None,
                             "summary_text_override": f"S{i}"} for i in range(300)])
    db = timed(lambda: _migrated(db_path), 30)
    check(count(db, "job_application") == 300, "lost rows")


# ── remaining cells ────────────────────────────────────────────────────────

# lifecycle / helpers -----------------------------------------------------------

na("Database.close", "null", "takes no arguments")
add("Database.close", "min", "close twice is a no-op", lambda: (lambda db: (db.close(), db.close()))(empty_db()))


@case("Database.close", "max", "close right after 10k writes keeps them")
def _():
    db = empty_db()
    with db.transaction():
        for i in range(10_000):
            db.add_keyword(f"k{i}")
    db.close()
    db2 = Database(db.db_path)
    quietly(db2.connect)
    check(count(db2, "keyword") == 10_000, "lost writes")


add("Database.reopen", "zero", "reopen an empty database", lambda: quietly(empty_db().reopen))
add("Database.reopen", "null", "reopen a never-connected Database connects it",
    lambda: (lambda db: (quietly(db.reopen), db.get_settings()))(Database(path("r.db"))))
add("Database.reopen", "min", "reopen twice", lambda: (lambda db: (quietly(db.reopen),
                                                                   quietly(db.reopen)))(empty_db()))


@case("Database.reopen", "max", "reopen a large library keeps everything")
def _():
    db, _ = fixture_db("large")
    before = len(db.get_work_experiences())
    quietly(db.reopen)
    check(len(db.get_work_experiences()) == before, "lost rows")


@case("Database.transaction", "min", "one statement")
def _():
    db = empty_db()
    with db.transaction():
        db.add_keyword("a")
    check(count(db, "keyword") == 1, "lost")


@case("Database.transaction", "max", "50 nested levels and 10k statements")
def _():
    db = empty_db()
    with contextlib.ExitStack() as stack:
        for _ in range(50):
            stack.enter_context(db.transaction())
        for i in range(10_000):
            db.add_keyword(f"k{i}")
    check(count(db, "keyword") == 10_000, "lost")


add("Database.execute", "min", "one parameter",
    lambda: empty_db().execute("INSERT INTO keyword (name) VALUES (?)", ("a",)))


@case("Database.execute", "max", "100k-char parameter")
def _():
    db = empty_db()
    db.execute("INSERT INTO keyword (name) VALUES (?)", (LONG,))
    check(db.fetch_one("SELECT name FROM keyword")["name"] == LONG, "lost")


add("Database.fetch_one", "happy", "row as dict",
    lambda: check(empty_db().fetch_one("SELECT 1 AS one") == {"one": 1}, "dict"))
add("Database.fetch_one", "null", "NULL value comes back as None",
    lambda: check(empty_db().fetch_one("SELECT ? AS v", (None,)) == {"v": None}, "None"))
add("Database.fetch_one", "min", "one column, one row",
    lambda: check(empty_db().fetch_one("SELECT 'a' AS v")["v"] == "a", "a"))
add("Database.fetch_one", "max", "100k-char value",
    lambda: check(empty_db().fetch_one("SELECT ? AS v", (LONG,))["v"] == LONG, "lost"))


# list getters: NULL optional columns / one minimal row / thousands of rows -------


def _seed_many(db: Database, sql: str, rows: list[tuple]) -> None:
    with db.transaction():
        for row in rows:
            db.execute(sql, row)


_GETTER_SEEDS: dict[str, dict[str, Callable[[Database], None] | str]] = {
    "get_contact": {
        "null": lambda db: db.execute("INSERT INTO contact (name) VALUES ('A')"),
        "min": lambda db: db.upsert_contact("a", "a", "a", "a"),
        "max": lambda db: db.upsert_contact(LONG, LONG, LONG, LONG),
    },
    "get_templates": {
        "null": "all columns are NOT NULL with defaults",
        "min": lambda db: db.upsert_template("a", "a", 6, 0, 0, 0, 0, 0, 0),
        "max": lambda db: _seed_many(db, "INSERT INTO resume_template (name) VALUES (?)",
                                     [(f"T{i}",) for i in range(2000)]),
    },
    "get_settings": {
        "null": lambda db: db.save_settings("[]", "{}", None, None),
        "min": lambda db: db.save_settings("[]", "{}", None, "a", "a", "a"),
        "max": lambda db: db.save_settings("[]", "{}", None, LONG, LONG, "YYYY"),
    },
    "get_keywords": {
        "null": "name is the only column and NOT NULL",
        "min": lambda db: db.add_keyword("a"),
        "max": lambda db: _seed_many(db, "INSERT INTO keyword (name) VALUES (?)",
                                     [(f"k{i}",) for i in range(5000)]),
    },
    "get_work_experiences": {
        "null": lambda db: db.execute(
            "INSERT INTO work_experience (organization_name, position_name) VALUES ('O','P')"),
        "min": lambda db: db.upsert_work_experience("a", "a", "", "", "", False, "", None),
    },
    "get_education": {
        "null": lambda db: db.execute("INSERT INTO education (degree, school) VALUES ('D','S')"),
        "min": lambda db: db.upsert_education("a", "a", "", "", "", "", False, "", None),
        "max": lambda db: _seed_many(
            db, "INSERT INTO education (degree, school, start_date) VALUES (?,?,?)",
            [("D", f"S{i}", f"{1000 + i}-01-01") for i in range(2000)]),
    },
    "get_languages": {
        "null": "every column is NOT NULL",
        "min": lambda db: db.upsert_language("a", "a"),
        "max": lambda db: _seed_many(
            db, "INSERT INTO language (name, proficiency_level, sort_order) VALUES (?,?,?)",
            [(f"L{i}", "x", i) for i in range(2000)]),
    },
    "get_projects": {
        "null": lambda db: db.execute("INSERT INTO project (name) VALUES ('P')"),
        "min": lambda db: db.upsert_project("a", "", "", None, False, ""),
        "max": lambda db: _seed_many(db, "INSERT INTO project (name, start_date) VALUES (?,?)",
                                     [(f"P{i}", f"{1000 + i}-01-01") for i in range(2000)]),
    },
    "get_profiles": {
        "null": lambda db: db.execute("INSERT INTO profile (name) VALUES ('P')"),
        "min": lambda db: db.upsert_profile("a"),
        "max": lambda db: _seed_many(db, "INSERT INTO profile (name, summary) VALUES (?,?)",
                                     [(f"P{i}", LONG[:1000]) for i in range(2000)]),
    },
    "get_applications": {
        "null": lambda db: db.execute(
            "INSERT INTO job_application (status_id, position_name, company_name, date_created)"
            " VALUES (1, 'P', 'C', '2026-01-01')"),
        "min": lambda db: db.create_application(None, 1, "a", "a", MIN_DOC),
        "max": lambda db: _seed_many(
            db, "INSERT INTO job_application (status_id, position_name, company_name,"
                " date_created, resume_doc) VALUES (1, ?, ?, '2026-01-01', ?)",
            [("P", f"C{i}", '{"doc_version": 1}') for i in range(2000)]),
    },
    "get_statuses": {c: "fixed seed table, no input" for c in ("null", "min", "max")},
}

for _getter, _seeds in _GETTER_SEEDS.items():
    for _cat, _seed in _seeds.items():
        if isinstance(_seed, str):
            na(f"Database.{_getter}", _cat, _seed)
            continue

        def _run(g=_getter, seed=_seed):
            db = empty_db()
            seed(db)
            out = timed(lambda: getattr(db, g)(), 5)
            check(out not in (None, []), "seeded row not returned")
        add(f"Database.{_getter}", _cat, "seeded rows are returned", _run)


add("Database.delete_contact_websites", "zero", "id 0 is a no-op",
    lambda: empty_db().delete_contact_websites(0))


def _dcw(key):
    def run():
        db = empty_db()
        cid = db.upsert_contact("A", "", "", "")
        db.add_contact_website(cid, "GH", "u")
        try:
            db.delete_contact_websites(key)
        except PAST_INT64_OK if abs(key or 0) > INT64_MAX else CLEAN:
            pass
        except Exception as e:  # noqa: BLE001
            raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None
        check(len(db.get_contact_websites(cid)) == 1, "deleted")
    return run


add("Database.delete_contact_websites", "min", "id -1 / below int64 is a no-op",
    lambda: (_dcw(-1)(), _dcw(PAST_MIN)()))
add("Database.delete_contact_websites", "max", "id int64 max / past it is a no-op",
    lambda: (_dcw(INT64_MAX)(), _dcw(PAST_MAX)()))


# settings / applications ----------------------------------------------------------


@case("Database.save_profile_settings", "max", "a 10k-entry layout round trips")
def _():
    db = empty_db()
    pid = db.upsert_profile("P")
    order = json.dumps([f"s{i}" for i in range(10_000)])
    db.save_profile_settings(pid, order, "{}")
    check(db.get_profile_settings(pid)["section_order"] == order, "lost")
    rd.build(db, pid)


@case("Database.save_resume_doc", "max", "5 MB document saved")
def _():
    db = empty_db()
    aid = _mk_app(db)
    doc = '{"doc_version": 1, "x": "' + "y" * 5_000_000 + '"}'
    db.save_resume_doc(aid, doc)
    check(db.get_application(aid)["resume_doc"] == doc, "truncated")


@case("Database.update_application_job_fields", "zero", "empty strings stored as given")
def _():
    db = empty_db()
    aid = _mk_app(db)
    db.update_application_job_fields(aid, "", "", "")
    app = db.get_application(aid)
    check((app["company_name"], app["position_name"]) == ("", ""), f"{app}")


@case("Database.update_application_job_fields", "max", "100k-char values stored")
def _():
    db = empty_db()
    aid = _mk_app(db)
    db.update_application_job_fields(aid, LONG, LONG, LONG)
    check(db.get_application(aid)["company_name"] == LONG, "lost")


add("Database.set_resume_pdf_path", "zero", "'' stored",
    lambda: (lambda db, aid: (db.set_resume_pdf_path(aid, ""),
                              check(db.get_application(aid)["resume_pdf_path"] == "", "lost")))(
        *(lambda db: (db, _mk_app(db)))(empty_db())))
add("Database.set_resume_pdf_path", "null", "None clears the path",
    lambda: (lambda db, aid: (db.set_resume_pdf_path(aid, None),
                              check(db.get_application(aid)["resume_pdf_path"] is None, "kept")))(
        *(lambda db: (db, _mk_app(db)))(empty_db())))
add("Database.set_resume_pdf_path", "min", "missing application not reported as success",
    lambda: rejects(lambda: empty_db().set_resume_pdf_path(4242, "/x.pdf")))


@case("Database.clone_application", "min", "1-char job fields; source with NULL doc")
def _():
    db = empty_db()
    src = db.create_application(None, 1, "P", "C", MIN_DOC)
    db.execute("UPDATE job_application SET resume_doc=NULL WHERE id=?", (src,))
    new = db.clone_application(src, "a", "a", None, "", 1)
    check(db.get_application(new)["company_name"] == "a", "fields")


# document helpers ----------------------------------------------------------------

add("doc.dumps", "zero", "{} -> '{}'", lambda: check(rd.dumps({}) == "{}", "dump"))
add("doc.dumps", "null", "None -> 'null' (which load rejects)",
    lambda: check(rd.dumps(None) == "null", "dump"))
add("doc.dumps", "min", "minimal document round trips",
    lambda: check(rd.load(rd.dumps({"doc_version": 1}))["doc_version"] == 1, "load"))


def _typical_doc() -> dict:
    db, pid = fixture_db()
    return rd.build(db, pid)


add("doc.find_section", "happy", "finds experience",
    lambda: check(rd.find_section(_typical_doc()["main"], "experience")["kind"] == "experience",
                  "not found"))
add("doc.find_section", "null", "kind None -> None",
    lambda: check(rd.find_section(_typical_doc()["main"], None) is None, "found"))
add("doc.find_section", "min", "unknown kind -> None",
    lambda: check(rd.find_section(_typical_doc()["main"], "x") is None, "found"))
add("doc.find_section", "max", "1000 sections: the first match",
    lambda: check(rd.find_section({"sections": [{"kind": "x"}] * 999 + [{"kind": "contact",
                                                                        "n": 1}]},
                                  "contact")["n"] == 1, "wrong"))
add("doc.keyword_ids", "happy", "typical doc", lambda: rd.keyword_ids(_typical_doc()))
add("doc.keyword_ids", "null", "keywords section with items None -> []",
    lambda: check(rd.keyword_ids({"main": {"sections": [{"kind": "keywords", "items": None}]}})
                  == [], "not []"))
add("doc.keyword_ids", "min", "one keyword",
    lambda: check(rd.keyword_ids({"main": {"sections": [{"kind": "keywords",
                                                          "items": [{"origin_id": 1}]}]}})
                  == [1], "not [1]"))


@case("doc.keyword_ids", "max", "5000 keywords in order")
def _():
    items = [{"origin_id": i, "name": str(i)} for i in range(5000)]
    check(rd.keyword_ids({"main": {"sections": [{"kind": "keywords", "items": items}]}})
          == list(range(5000)), "order")


@case("doc.set_keywords", "max", "5000 ids")
def _():
    db = empty_db()
    with db.transaction():
        ids = [db.add_keyword(f"k{i}") for i in range(5000)]
    doc = rd.build(db, None)
    rd.set_keywords(doc, ids, db.get_keywords())
    check(len(rd.keyword_ids(doc)) == 5000, "lost")


@case("doc.iter_items", "null", "sections None -> nothing or an error (code-only input)")
def _():
    try:
        out = list(rd.iter_items({"sections": None}))
    except CODE_ONLY:
        return
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None
    check(out == [], f"{out}")
add("doc.iter_items", "min", "one website node",
    lambda: check(len(list(rd.iter_items({"sections": [
        {"kind": "contact", "data": {"websites": [{"origin_id": 1}]}}]}))) == 2, "count"))


@case("doc.iter_items", "max", "9300 nodes (300 jobs x 30 bullets)")
def _():
    items = [{"origin_id": j, "bullets": [{"origin_id": b} for b in range(30)]}
             for j in range(300)]
    n = len(list(rd.iter_items({"sections": [{"kind": "experience", "items": items}]})))
    check(n == 300 * 31, f"{n}")


@case("doc.promote_check", "zero", "empty fields: still a clean answer")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, job = _bullet(doc)
    bullet["text"] = ""
    rd.promote_check(db, s_experience.BULLET, bullet, job, doc["origin"])


@case("doc.promote_check", "min", "origin_id -1 -> 'deleted'")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, job = _bullet(doc)
    bullet["origin_id"] = -1
    check(rd.promote_check(db, s_experience.BULLET, bullet, job, doc["origin"]) == "deleted",
          "not deleted")


@case("doc.promote_check", "max", "origin_id past int64: clean answer")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullet, job = _bullet(doc)
    bullet["origin_id"] = PAST_MAX
    try:
        rd.promote_check(db, s_experience.BULLET, bullet, job, doc["origin"])
    except PAST_INT64_OK:
        pass
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"crashed with {type(e).__name__}: {e}") from None


@case("doc.refresh", "min", "a single library change")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    lang = rd.find_section(doc["main"], "languages")["items"][0]
    db.upsert_language(lang["name"], "Z9", id=lang["origin_id"])
    plan = rd.refresh(db, doc)
    check(len(plan.silent) == 1 and not plan.conflicts, f"{len(plan.silent)} silent")


add("doc.apply_refresh", "happy", "plan applied",
    lambda: (lambda db, doc: rd.apply_refresh(doc, rd.refresh(db, doc)))(
        *(lambda d: (d[0], rd.build(*d)))(fixture_db())))
add("doc.apply_refresh", "zero", "empty plan changes nothing",
    lambda: (lambda doc: (rd.apply_refresh(doc, rd.RefreshPlan(origin=doc["origin"], added=0)),
                          ))(_typical_doc()))
add("doc.apply_refresh", "null", "keep_mine None",
    lambda: (lambda db, doc: rd.apply_refresh(doc, rd.refresh(db, doc), None))(
        *(lambda d: (d[0], rd.build(*d)))(fixture_db())))


@case("doc.apply_refresh", "max", "200 conflicts, keep all")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    bullets = [b for j in rd.find_section(doc["main"], "experience")["items"] for b in j["bullets"]]
    for b in bullets:
        b["text"] = "mine"
        db.update_bullet_text(b["origin_id"], "library")
    plan = rd.refresh(db, doc)
    rd.apply_refresh(doc, plan, set(range(len(plan.conflicts))))
    check(all(b["text"] == "mine" for b in bullets), "kept edits lost")


# section kinds: the remaining cells ------------------------------------------------


def _large_db() -> tuple[Database, int]:
    return fixture_db("large")


for _key, _kind in REGISTRY.items():
    add(f"sections.{_key}.snapshot", "null", "profile None",
        lambda k=_kind: k.snapshot(fixture_db()[0], None))
    add(f"sections.{_key}.snapshot", "min", "profile 0 / -1",
        lambda k=_kind: (lambda db: (k.snapshot(db, 0), k.snapshot(db, -1)))(fixture_db()[0]))
    add(f"sections.{_key}.snapshot", "max", "large library under 2 s",
        lambda k=_kind: (lambda d: timed(lambda: k.snapshot(*d), 2))(_large_db()))
    add(f"sections.{_key}.initial", "happy", "typical origin",
        lambda k=_kind: k.initial(_typical_doc()["origin"], {"profile_id": 1}))
    add(f"sections.{_key}.initial", "null", "origin values None",
        lambda k=_kind: k.initial({"contact": None, "summaries": None, "experience": None,
                                   "education": None, "languages": None, "projects": None,
                                   "keywords": None, "profile_keyword_ids": None},
                                  {"profile_id": None, "extra_kw_ids": None}))
    add(f"sections.{_key}.initial", "min", "ctx profile -1",
        lambda k=_kind: k.initial(_typical_doc()["origin"], {"profile_id": -1}))
    add(f"sections.{_key}.initial", "max", "large origin",
        lambda k=_kind: k.initial(rd.build(*_large_db())["origin"], {}))
    add(f"sections.{_key}.to_view", "happy", "typical section",
        lambda k=_kind, key=_key: k.to_view(rd.find_section(_typical_doc()["main"], key), {}))
    add(f"sections.{_key}.to_view", "min", "1-char values",
        lambda k=_kind, key=_key: _to_view_with(k, key, "a"))
    add(f"sections.{_key}.to_view", "max", "100k-char values",
        lambda k=_kind, key=_key: _to_view_with(k, key, LONG))


def _to_view_with(kind, key: str, value: str) -> None:
    doc = _typical_doc()
    section = rd.find_section(doc["main"], key)
    for _, item_type, node, _ in rd.iter_items({"sections": [section]}):
        for f in item_type.fields:
            if isinstance(node.get(f), str):
                node[f] = value
    kind.to_view(section, doc["main"]["style"])


add("sections.*.to_view", "happy", "typical doc", lambda: view_model(_typical_doc()["main"]))
add("sections.*.to_view", "zero", "every string field ''",
    lambda: [_to_view_with(REGISTRY[k], k, "") for k in REGISTRY])
add("sections.*.to_view", "max", "every string field 100k chars",
    lambda: [_to_view_with(REGISTRY[k], k, LONG) for k in REGISTRY])


@case("sections.reset", "min", "origin_id -1: unchanged")
def _():
    doc = _typical_doc()
    bullet, job = _bullet(doc)
    bullet["origin_id"], bullet["text"] = -1, "mine"
    check(reset(s_experience.BULLET, bullet, doc["origin"], job)["text"] == "mine", "changed")


@case("sections.reset", "max", "100k-char edit restored")
def _():
    doc = _typical_doc()
    bullet, job = _bullet(doc)
    original, bullet["text"] = bullet["text"], LONG
    check(reset(s_experience.BULLET, bullet, doc["origin"], job)["text"] == original, "kept")


# rendering / version / sync / trace: remaining cells ----------------------------------

add("pdf.render_pdf", "null", "None rejected cleanly",
    lambda: rejects(lambda: quietly(lambda: render_pdf(None)), CLEAN + (TypeError,)))
add("pdf.render_pdf", "min", "only a contact name",
    lambda: is_pdf(quietly(lambda: render_pdf(view_model({"sections": [
        {"kind": "contact", "enabled": True, "data": {"name": "a"}}]})))))


@case("pdf.render_pdf", "max", "1000 jobs x 10 bullets under the budget")
def _():
    items = [{"organization_name": f"O{j}", "position_name": "P",
              "bullets": [{"text": f"b{b}"} for b in range(10)]} for j in range(1000)]
    view = view_model({"sections": [{"kind": "experience", "enabled": True, "items": items}]})
    is_pdf(timed(lambda: quietly(lambda: render_pdf(view)), 30))


add("version.decode_version", "happy", "1000 -> (1, 0)",
    lambda: check(decode_version(1000) == (1, 0), "decode"))
add("version.decode_version", "zero", "0 -> (0, 0)", lambda: check(decode_version(0) == (0, 0), "0"))
add("version.decode_version", "max", "int32 max decodes",
    lambda: check(decode_version(2**31 - 1) == (2_147_483, 647), "decode"))
add("version.is_compatible", "min", "(0,0) vs (0,1): newer minor ok, older not",
    lambda: check(is_compatible((0, 0), (0, 1)) and not is_compatible((0, 1), (0, 0)), "rule"))
add("version.is_compatible", "max", "(999,999)",
    lambda: check(is_compatible((999, 999), (999, 999)), "rule"))
add("version.version_str", "zero", "'0.0'", lambda: check(version_str((0, 0)) == "0.0", "0.0"))
add("version.version_str", "null", "None rejected (code-only input)", lambda: rejects(lambda: version_str(None), CODE_ONLY))
add("version.version_str", "min", "negative rejected", lambda: rejects(lambda: version_str((-1, 0))))
add("version.version_str", "max", "(999, 999)",
    lambda: check(version_str((999, 999)) == "999.999", "str"))

add("SyncConfig.is_ready", "happy", "all fields set",
    lambda: check(SyncConfig(True, "https://s", "m", "t").is_ready(), "not ready"))
add("SyncConfig.is_ready", "zero", "blank fields -> not ready",
    lambda: check(not SyncConfig(True, " ", "", "").is_ready(), "ready"))
add("SyncConfig.is_ready", "min", "1-char fields -> ready",
    lambda: check(SyncConfig(True, "h", "m", "t").is_ready(), "not ready"))
add("SyncConfig.is_ready", "max", "100k-char fields -> ready",
    lambda: check(SyncConfig(True, LONG, LONG, LONG).is_ready(), "not ready"))


@case("sync.read_data_version", "min", "pre-1.0 file -> (0, 1)")
def _():
    db_path, _ = _legacy()
    check(sync_engine.read_data_version(db_path) == (0, 1), "version")


add("sync.read_data_version", "max", "large library",
    lambda: check(sync_engine.read_data_version(_large_db()[0].db_path) == APP_VERSION, "v"))
add("sync.make_snapshot", "null", "missing file: clean error",
    lambda: rejects(lambda: sync_engine.make_snapshot(path("missing.db")),
                    CLEAN + (FileNotFoundError, sqlite3.Error)))
add("sync.make_snapshot", "min", "minimal database",
    lambda: sync_engine.make_snapshot(empty_db().db_path))


@case("sync.make_snapshot", "max", "large library + 5 MB document")
def _():
    db, pid = _large_db()
    aid = new_app(db, pid)
    db.save_resume_doc(aid, '{"doc_version": 1, "x": "' + "y" * 5_000_000 + '"}')
    payload, _, chunks = timed(lambda: sync_engine.make_snapshot(db.db_path), 10)
    check(b"".join(chunks) == payload, "chunks")


@case("perf.trace", "zero", "disabled: nothing recorded")
def _():
    was = trace._enabled
    trace._enabled = False
    try:
        trace.reset()
        with trace.span("x"):
            trace.mark("y")
        check(trace.records() == [], f"{trace.records()}")
    finally:
        trace._enabled = was


add("perf.trace", "min", "token 0", lambda: trace.mark("m", 0))


# ── ATS checker ────────────────────────────────────────────────────────────


def _ats_input(main: dict | None, pages: tuple = (), **typst) -> ats.CheckInput:
    view = view_model(main if main is not None else {})
    return ats.CheckInput(main if main is not None else {}, view, ats.PdfFacts(pages),
                          ats.TypstFacts(**typst))


def _ats_report(inp: ats.CheckInput) -> ats.Report:
    report = ats.check(inp)
    check(not any(f.rule_id == ats.CHECKER_ERROR for f in report.findings),
          f"a rule crashed: {[f.message for f in report.findings if f.rule_id == 'checker-error']}")
    return report


@case("ats.check", "happy", "sample resume with its own text: passes")
def _():
    main = sample_main()
    text = "\n".join(["SKILLS EXPERIENCE EDUCATION PROJECTS LANGUAGES"]
                     + [e.text for e in ats.required_strings(view_model(main), main)])
    heads = ("EXPERIENCE", "EDUCATION", "SKILLS", "PROJECTS", "LANGUAGES")
    report = _ats_report(_ats_input(main, (text,), headings=heads))
    check(report.passed and not report.findings, f"{report.to_json()['findings'][:2]}")


@case("ats.check", "zero", "empty main, no pages: a report, contact fails")
def _():
    report = _ats_report(_ats_input({}))
    check(not report.passed, "an empty resume passed")


@case("ats.check", "null", "every main field None (damaged document): a report")
def _():
    main = sample_main()
    for section in main["sections"]:
        for node in [section.get("data") or {}, *(section.get("items") or [])]:
            for key in list(node):
                if key not in ("uid", "websites", "bullets"):
                    node[key] = None
    main["style"] = {k: None for k in main["style"]}
    _ats_report(_ats_input(main, ("x",)))
    damaged = {"sections": None, "style": None}  # doc.load rejects it; the checker copes
    _ats_report(ats.CheckInput(damaged, view_model({}), ats.PdfFacts(()), ats.TypstFacts()))


@case("ats.check", "min", "1-char strings and dates, 1-char page")
def _():
    main = sample_main()
    for section in main["sections"]:
        for node in [section.get("data") or {}, *(section.get("items") or [])]:
            for key, value in list(node.items()):
                if isinstance(value, str) and key != "uid":
                    node[key] = "1"
    _ats_report(_ats_input(main, ("a",)))


@case("ats.check", "max", "100k-char strings, 1000 bullets, 50 pages: under 5 s")
def _():
    main = sample_main()
    job = rd.find_section(main, "experience")["items"][0]
    job["bullets"] = [{"uid": f"b{i}", "origin_id": None, "text": f"Bullet {i} " + "w" * 50}
                      for i in range(1000)]
    rd.find_section(main, "contact")["data"]["name"] = LONG
    pages = tuple(LONG_WORDS for _ in range(50))
    report = timed(lambda: _ats_report(_ats_input(main, pages)), 5)
    check(not report.passed, "content missing from the text was not reported")


# ── ATS checker, extended (docs/plans/ats-checker-extended.md) ───────────

_SAMPLE_PDF: list[bytes] = []


def _sample_pdf() -> bytes:
    if not _SAMPLE_PDF:
        _SAMPLE_PDF.append(render_full(json.dumps(sample_main())).pdf)
    return _SAMPLE_PDF[0]


@case("pdf.read_pdf", "happy", "the sample's PDF: every page, run, font and link")
def _():
    doc = read_pdf(_sample_pdf())
    check(len(doc.pages) == 1 and doc.unsupported == () and doc.tagged, f"{doc.unsupported}")
    check(any(r.text == "ALEX EXAMPLE" for r in doc.runs), "name not read")


@case("pdf.read_pdf", "zero", "empty bytes: PdfReadError")
def _():
    rejects(lambda: read_pdf(b""), (PdfReadError,))


na("pdf.read_pdf", "null", "code-only input: bytes come from the renderer")


@case("pdf.read_pdf", "min", "a truncated header / 1 byte: PdfReadError")
def _():
    rejects(lambda: read_pdf(b"%"), (PdfReadError,))
    rejects(lambda: read_pdf(_sample_pdf()[:64]), (PdfReadError,))


@case("pdf.read_pdf", "max", "a 60-page PDF: capped at MAX_PAGES, flagged, under 5 s")
def _():
    main = sample_main()
    job = rd.find_section(main, "experience")["items"][0]
    job["bullets"] = [{"uid": f"b{i}", "origin_id": None, "text": f"Bullet {i} " + "w " * 40}
                      for i in range(3000)]
    pdf = render_full(json.dumps(main)).pdf
    doc = timed(lambda: read_pdf(pdf), 5)
    check(len(doc.pages) <= MAX_PAGES and any(u.startswith("pages") for u in doc.unsupported),
          f"{len(doc.pages)} pages, {doc.unsupported}")


@case("ats.simparse.parse", "happy", "the sample's text: name, email, 2 jobs")
def _():
    text = "\n".join(e.text for e in ats.required_strings(view_model(sample_main()),
                                                          sample_main()))
    parsed = simparse.parse("ALEX EXAMPLE\nalex@example.com\nEXPERIENCE\n"
                            "Engineer | Co Mar 2022 – Present\n• Did things\n"
                            "Dev | Lab Sep 2018 – Feb 2022\n" + text)
    check(parsed.name == "ALEX EXAMPLE" and parsed.email == "alex@example.com", f"{parsed}")
    check(len(parsed.jobs) >= 2, f"{parsed.jobs}")


@case("ats.simparse.parse", "zero", "empty text: an empty ParsedResume")
def _():
    parsed = simparse.parse("")
    check(parsed.name is None and parsed.jobs == () and parsed.skills == (), f"{parsed}")


na("ats.simparse.parse", "null", "code-only input: the text comes from the extractor")


@case("ats.simparse.parse", "min", "1-char text, a lone dash, a lone date")
def _():
    for text in ("a", "-", "2020", "– Present"):
        simparse.parse(text)


@case("ats.simparse.parse", "max", "100k-char lines, 5000 date lines: under 5 s")
def _():
    text = LONG + "\n" + "\n".join(f"Job {i} Mar 2020 – Present" for i in range(5000))
    parsed = timed(lambda: simparse.parse(text), 5)
    check(len(parsed.jobs) <= 5000, f"{len(parsed.jobs)} jobs")


@case("ats.check(settled)", "happy", "the sample, read back: no finding")
def _():
    rendered = render_full(json.dumps(sample_main()))
    doc = read_pdf(rendered.pdf)
    pages = tuple("\n".join("".join(r.text for r in line) for line in _lines(p.runs))
                  for p in doc.pages)
    inp = ats.CheckInput(rendered.main, rendered.view, ats.PdfFacts(pages), rendered.typst,
                         doc=doc)
    report = ats.check(inp, "settled")
    check(not any(f.rule_id == ats.CHECKER_ERROR for f in report.findings),
          f"{report.to_json()['findings'][:2]}")


@case("ats.check(settled)", "zero", "no doc, empty main: the PDF rules skip")
def _():
    report = ats.check(_ats_input({}), "settled")
    check(not any(f.rule_id == ats.CHECKER_ERROR for f in report.findings), "a rule crashed")


@case("ats.check(settled)", "null", "every main field None: a report, no crash")
def _():
    main = sample_main()
    for section in main["sections"]:
        for node in [section.get("data") or {}, *(section.get("items") or [])]:
            for key in list(node):
                if key not in ("uid", "websites", "bullets"):
                    node[key] = None
    report = ats.check(_ats_input(main, ("x",)), "settled")
    check(not any(f.rule_id == ats.CHECKER_ERROR for f in report.findings),
          f"{[f.message for f in report.findings if f.rule_id == ats.CHECKER_ERROR]}")


@case("ats.check(settled)", "min", "1-char strings, 1-char page")
def _():
    main = sample_main()
    for section in main["sections"]:
        for node in [section.get("data") or {}, *(section.get("items") or [])]:
            for key, value in list(node.items()):
                if isinstance(value, str) and key != "uid":
                    node[key] = "1"
    report = ats.check(_ats_input(main, ("a",)), "settled")
    check(not any(f.rule_id == ats.CHECKER_ERROR for f in report.findings), "a rule crashed")


@case("ats.check(settled)", "max", "1000 bullets, 50 pages of words: under 5 s")
def _():
    main = sample_main()
    job = rd.find_section(main, "experience")["items"][0]
    job["bullets"] = [{"uid": f"b{i}", "origin_id": None, "text": f"Bullet {i} " + "w" * 50}
                      for i in range(1000)]
    pages = tuple(LONG_WORDS for _ in range(50))
    report = timed(lambda: ats.check(_ats_input(main, pages), "settled"), 5)
    check(not any(f.rule_id == ats.CHECKER_ERROR for f in report.findings), "a rule crashed")


# ── templates (1.1): layout options, files, template style ───────────────

_LAYOUT = {"paper": "us-letter", "heading_labels": {"experience": "Work"}, "bullet": "–"}
_FILES = {"main.typ": "= Hi\n", "parts/a.typ": "#let a = 1\n"}


@case("pdf.layout_view", "happy", "valid options pass through, the rest default")
def _():
    v = layout_view({"paper": "us-letter", "accent": "#AA3300", "name_scale": 2,
                     "heading_labels": {"experience": "Work"}, "skills_style": "list"})
    check(v["paper"] == "us-letter" and v["accent"] == "#aa3300" and v["name_scale"] == 2,
          f"{v}")
    check(v["heading_labels"]["experience"] == "Work"
          and v["heading_labels"]["education"] == "Education", f"{v['heading_labels']}")
    check(set(v) == set(LAYOUT_DEFAULTS), "a key missing or added")


@case("pdf.layout_view", "zero", "{} / '' values / scale 0 -> defaults ('' labels kept)")
def _():
    check(layout_view({}) == LAYOUT_DEFAULTS, "empty layout is not the defaults")
    v = layout_view({"paper": "", "accent": "", "name_scale": 0, "contact_separator": "",
                     "heading_labels": {"experience": ""}})
    check(v["paper"] == "a4" and v["accent"] == "#1a5fb4", f"{v}")
    check(v["name_scale"] >= 1.0, f"name scale {v['name_scale']}")
    check(v["heading_labels"]["experience"] == "", "an empty label means no heading")


@case("pdf.layout_view", "null", "None layout / None values / wrong types -> defaults")
def _():
    check(layout_view(None) == LAYOUT_DEFAULTS, "None layout")
    check(layout_view(["paper"]) == LAYOUT_DEFAULTS, "a list layout")
    v = layout_view({k: None for k in LAYOUT_DEFAULTS})
    check(v == LAYOUT_DEFAULTS, f"None values leaked: {v}")
    v = layout_view({"heading_upper": "yes", "heading_labels": "Work", "accent": 5})
    check(v == LAYOUT_DEFAULTS, f"wrong types leaked: {v}")


@case("pdf.layout_view", "min", "scale below range clamped; unknown choice -> default")
def _():
    v = layout_view({"name_scale": -3, "bullet": "*", "paper": "a5", "accent": "#12345"})
    check(v["name_scale"] == 1.0, f"scale {v['name_scale']}")
    check(v["bullet"] == "•" and v["paper"] == "a4" and v["accent"] == "#1a5fb4", f"{v}")


@case("pdf.layout_view", "max", "100k labels / separator capped; scale clamped to 2.5")
def _():
    v = layout_view({"name_scale": 1e9, "contact_separator": LONG,
                     "heading_labels": {k: LONG for k in LAYOUT_DEFAULTS["heading_labels"]}})
    check(v["name_scale"] == 2.5, f"scale {v['name_scale']}")
    check(len(v["contact_separator"]) <= 3, "separator not capped")
    check(all(len(x) <= 40 for x in v["heading_labels"].values()), "labels not capped")


@case("templates.validate_files", "happy", "main.typ + a nested file accepted")
def _():
    validate_files(_FILES)


@case("templates.validate_files", "zero", "{} / '' name rejected; empty file text accepted")
def _():
    rejects(lambda: validate_files({}))
    rejects(lambda: validate_files({"main.typ": "", "": "x"}))
    validate_files({"main.typ": ""})


@case("templates.validate_files", "null", "None / None text / non-str name rejected")
def _():
    rejects(lambda: validate_files(None))
    rejects(lambda: validate_files({"main.typ": None}))
    rejects(lambda: validate_files({"main.typ": "", 1: "x"}))


@case("templates.validate_files", "min", "unsafe names rejected (.., /abs, \\, bad suffix)")
def _():
    for name in ("../x.typ", "/x.typ", "a\\b.typ", "x.exe", "a//b.typ", "x", ".typ"):
        rejects(lambda n=name: validate_files({"main.typ": "", n: ""}))


@case("templates.validate_files", "max", "21 files / a file past 256 KiB rejected")
def _():
    many = {"main.typ": "", **{f"f{i}.typ": "" for i in range(MAX_FILES)}}
    rejects(lambda: validate_files(many))
    rejects(lambda: validate_files({"main.typ": "x" * (MAX_FILE_BYTES + 1)}))
    validate_files({"main.typ": "x" * MAX_FILE_BYTES})


@case("templates.check_offline", "happy", "local imports and text mentioning @preview pass")
def _():
    check_offline({"main.typ": '#import "theme.typ": *\n// #import "@preview/x:0.1.0"\n'
                               "Email me @preview time\n"})


@case("templates.check_offline", "zero", "{} / empty source pass")
def _():
    check_offline({})
    check_offline({"main.typ": ""})


@case("templates.check_offline", "null", "None files / None text: no crash")
def _():
    for files in (None, {"main.typ": None}):
        try:
            check_offline(files)
        except CLEAN:
            pass


@case("templates.check_offline", "min", "the shortest package import is refused, with its line")
def _():
    try:
        check_offline({"main.typ": '\n#import "@a/b:0.1.0"'})
    except ValueError as e:
        check(getattr(e, "line", None) == 2 and getattr(e, "file", None) == "main.typ", f"{e}")
    else:
        raise AssertionError("package import accepted")


@case("templates.check_offline", "max", "a 256 KiB file with the import on its last line")
def _():
    text = "// filler\n" * (MAX_FILE_BYTES // 11) + '#include "@preview/big:1.0.0"'
    rejects(lambda: timed(lambda: check_offline({"main.typ": text}), 1))


@case("Database.get_template", "happy", "layout / files parsed")
def _():
    db = empty_db()
    rid = db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, layout=_LAYOUT, files=_FILES)
    row = db.get_template(rid)
    check(row["layout"] == _LAYOUT and row["files"] == _FILES, f"{row}")


@case("Database.get_template", "zero", "id 0 / NULL columns -> None row / None values")
def _():
    db = empty_db()
    check(db.get_template(0) is None, "id 0 found a row")
    rid = db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5)
    row = db.get_template(rid)
    check(row["layout"] is None and row["files"] is None, f"{row}")


@case("Database.get_template", "null", "id None -> None; damaged JSON -> ValueError naming it")
def _():
    db = empty_db()
    check(db.get_template(None) is None, "None id found a row")
    rid = db.upsert_template("Broken", "Arial", 11, 8, 8, 8, 8, 2, 5)
    db.execute("UPDATE resume_template SET files='[1,' WHERE id=?", (rid,))
    try:
        db.get_template(rid)
    except ValueError as e:
        check("Broken" in str(e), f"error does not name the template: {e}")
    else:
        raise AssertionError("damaged JSON accepted")


@case("Database.get_template", "min", "id -1 / below int64 -> None or a clean error")
def _():
    db = empty_db()
    check(db.get_template(-1) is None, "id -1 found a row")
    try:
        check(db.get_template(PAST_MIN) is None, "past int64 found a row")
    except PAST_INT64_OK:
        pass


@case("Database.get_template", "max", "a 20-file, 256 KiB-each source round-trips")
def _():
    db = empty_db()
    files = {"main.typ": "x" * MAX_FILE_BYTES,
             **{f"f{i}.typ": "y" * MAX_FILE_BYTES for i in range(MAX_FILES - 1)}}
    rid = db.upsert_template("Big", "Arial", 11, 8, 8, 8, 8, 2, 5, files=files)
    check(db.get_template(rid)["files"] == files, "files changed on the way")


@case("Database.upsert_template", "happy", "layout and files stored, then cleared with None")
def _():
    db = empty_db()
    rid = db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, layout=_LAYOUT, files=_FILES)
    db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, id=rid)
    raw = db.fetch_one("SELECT layout, files FROM resume_template WHERE id=?", (rid,))
    check(raw == {"layout": None, "files": None}, f"None did not store NULL: {raw}")


@case("Database.upsert_template", "zero", "layout {} stored as {}; files {} rejected")
def _():
    db = empty_db()
    rid = db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, layout={})
    check(db.get_template(rid)["layout"] == {}, "empty layout lost")
    rejects(lambda: db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, files={}))


@case("Database.upsert_template", "null", "invalid files / non-dict layout rejected, no row")
def _():
    db = empty_db()
    rejects(lambda: db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5,
                                       files={"x.typ": ""}))
    rejects(lambda: db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, layout=[1]))
    check(count(db, "resume_template") == 0, "a rejected template was stored")


@case("rd.snapshot_style", "happy", "an explicit template's layout / files / ref")
def _():
    db = empty_db()
    rid = db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, layout=_LAYOUT, files=_FILES)
    st = rd.snapshot_style(db, None, rid)
    check(st["layout"] == _LAYOUT and st["files"] == _FILES and st["template_id"] == rid, f"{st}")


@case("rd.snapshot_style", "zero", "no templates -> STYLE_DEFAULTS + date format")
def _():
    st = rd.snapshot_style(empty_db(), None, 0)
    check(st == {**rd.STYLE_DEFAULTS, "date_format": "YYYY"}, f"{st}")


@case("rd.snapshot_style", "null", "template / profile None -> the precedence")
def _():
    db = empty_db()
    rid = db.upsert_template("T", "Arial", 12, 8, 8, 8, 8, 2, 5)
    s = db.get_settings()
    db.save_settings(s["section_order"], s["sections_enabled"], rid)
    st = rd.snapshot_style(db, None, None)
    check(st["template_id"] == rid and st["font_size"] == 12, f"{st}")


@case("rd.snapshot_style", "min", "id -1 / missing template -> the precedence")
def _():
    db = empty_db()
    st = rd.snapshot_style(db, None, -1)
    check("template_id" not in st, f"{st}")


@case("rd.snapshot_style", "max", "id past int64 / 5 MiB source: clean, copied")
def _():
    db = empty_db()
    files = {"main.typ": "x" * MAX_FILE_BYTES,
             **{f"f{i}.typ": "y" * MAX_FILE_BYTES for i in range(MAX_FILES - 1)}}
    rid = db.upsert_template("Big", "Arial", 11, 8, 8, 8, 8, 2, 5, files=files)
    st = rd.snapshot_style(db, None, rid)
    check(st["files"] == files, "files changed")
    try:
        rd.snapshot_style(db, None, PAST_MAX)
    except PAST_INT64_OK:
        pass


def _picked_doc() -> tuple[Database, dict, int]:
    db = empty_db()
    rid = db.upsert_template("T", "Arial", 11, 8, 8, 8, 8, 2, 5, layout=_LAYOUT, files=_FILES)
    return db, rd.build(db, None), rid


@case("rd.use_template", "happy", "origin and main take the template, date format kept")
def _():
    db, doc, rid = _picked_doc()
    doc["main"]["style"]["date_format"] = "MM/YYYY"
    rd.use_template(doc, db, rid)
    st = doc["main"]["style"]
    check(st["template_id"] == rid and st["files"] == _FILES and st["date_format"] == "MM/YYYY",
          f"{st}")
    check(doc["origin"]["style"]["layout"] == _LAYOUT, "origin not updated")


@case("rd.use_template", "zero", "id 0 rejected, doc unchanged")
def _():
    db, doc, _rid = _picked_doc()
    before = json.dumps(doc)
    rejects(lambda: rd.use_template(doc, db, 0))
    check(json.dumps(doc) == before, "a failed pick changed the doc")


@case("rd.use_template", "null", "id None rejected; a 1.0 style without the new keys works")
def _():
    db, doc, rid = _picked_doc()
    rejects(lambda: rd.use_template(doc, db, None))
    for key in ("layout", "files", "template_id", "template_name", "date_format"):
        doc["main"]["style"].pop(key, None)
    rd.use_template(doc, db, rid)
    check(doc["main"]["style"]["files"] == _FILES, "pick failed on a bare style")


@case("rd.use_template", "min", "id -1 rejected")
def _():
    db, doc, _rid = _picked_doc()
    rejects(lambda: rd.use_template(doc, db, -1))


@case("rd.use_template", "max", "id past int64 rejected cleanly; 100k-char name kept")
def _():
    db, doc, _rid = _picked_doc()
    rejects(lambda: rd.use_template(doc, db, PAST_MAX), PAST_INT64_OK)
    rid = db.upsert_template(LONG, "Arial", 11, 8, 8, 8, 8, 2, 5)
    rd.use_template(doc, db, rid)
    check(doc["main"]["style"]["template_name"] == LONG, "name truncated")


# ── online ATS checks (docs/plans/ats-online.md), Qt-free parts ──────────

def _online_main(**contact) -> dict:
    main = sample_main()
    rd.find_section(main, "contact")["data"].update(contact)
    return main


@case("ats_online.anonymize", "happy", "sample: personal values replaced, job titles kept")
def _():
    import random
    from ats_online.anonymize import anonymize
    g = anonymize(sample_main(), rng=random.Random(1))
    out = json.dumps(g.main)
    assert "Alex" not in out and "alex@example.com" not in out and "Senior Software" in out


@case("ats_online.anonymize", "zero", "no sections, empty strings, empty keyword library")
def _():
    from ats_online.anonymize import anonymize
    assert anonymize({"sections": []}).main == {"sections": []}
    g = anonymize(_online_main(name="", email="", phone="", location=""), keyword_library=[])
    assert rd.find_section(g.main, "contact")["data"]["name"] == ""


@case("ats_online.anonymize", "null", "None sections / items / fields (damaged document)")
def _():
    from ats_online.anonymize import anonymize
    anonymize({"sections": None})
    main = _online_main(name=None, email=None, websites=None)
    rd.find_section(main, "experience")["items"] = None
    rd.find_section(main, "summary")["data"] = None
    g = anonymize(main)
    assert rd.find_section(g.main, "contact")["data"]["name"] is None


@case("ats_online.anonymize", "min", "1-char values, a 1-char email and phone")
def _():
    from ats_online.anonymize import anonymize
    g = anonymize(_online_main(name="A", email="a@b.c", phone="1", location="X"))
    assert len(rd.find_section(g.main, "contact")["data"]["email"]) == 5


@case("ats_online.anonymize", "max", "100k-char bullet, 1000 bullets: under the render budget")
def _():
    from ats_online.anonymize import anonymize
    main = sample_main()
    item = rd.find_section(main, "experience")["items"][0]
    item["bullets"] = [{"uid": str(i), "origin_id": None, "text": f"Shipped thing {i} at "
                        f"Example Corp in 2019."} for i in range(1000)]
    item["bullets"][0]["text"] = "Word Example Corp 2020 " * 4400
    g = timed(lambda: anonymize(main))
    assert "Example Corp" not in json.dumps(g.main)


def _needles():
    import random
    from ats_online import leak
    from ats_online.anonymize import anonymize
    g = anonymize(sample_main(), rng=random.Random(2))
    return leak, g, leak.needles(g)


@case("ats_online.leak.scan", "happy", "anonymized sample PDF clean; the real name is found")
def _():
    leak, g, found = _needles()  # noqa: F841
    pdf = render_full(json.dumps(g.main)).pdf
    assert leak.scan(found, pdf=pdf, text="") == []
    assert leak.scan(found, pdf=pdf, text="by Alex Example")


@case("ats_online.leak.scan", "zero", "no needles, empty PDF and text: no hits")
def _():
    from ats_online import leak
    assert leak.scan([], pdf=b"", text="") == []


na("ats_online.leak.scan", "null", "code-only input: the dialog passes bytes and str")


@case("ats_online.leak.scan", "min", "a needle under 3 chars is not searched; 1-byte PDF")
def _():
    from ats_online import leak
    from ats_online.anonymize import anonymize
    g = anonymize(_online_main(name="Al Bo"))
    found = leak.needles(g)
    assert not any(n.text in ("Al", "Bo") for n in found)
    assert leak.scan(found, pdf=b"%", text="Al and Bo") == []
    assert leak.scan(found, pdf=b"%", text="Al Bo"), "the full name is 5 chars: searched"


@case("ats_online.leak.scan", "max", "2 MB text and a 5 MB PDF-like blob: under the budget")
def _():
    leak, _g, found = _needles()
    timed(lambda: leak.scan(found, pdf=b"stream\n" + b"\x00A" * 2_500_000 + b"endstream",
                            text="lorem ipsum " * 170_000))


def _cfg_path() -> Path:
    return Path(tempfile.mkdtemp(prefix="resumegen-online-cfg-")) / "online.json"


_AFFINDA_ACCOUNT = {"enabled": True, "region": "api.eu1.affinda.com",
                    "api_key": "aff-secret-0123456789"}


@case("ats_online.OnlineConfig.load", "happy", "save then load gives the same settings")
def _():
    from ats_online.config import OnlineConfig
    path = _cfg_path()
    cfg = OnlineConfig(True, ["affinda"], {"affinda": dict(_AFFINDA_ACCOUNT)})
    cfg.save(path)
    assert OnlineConfig.load(path) == cfg and cfg.is_active()


@case("ats_online.OnlineConfig.load", "zero", "missing and empty files: defaults, not written")
def _():
    from ats_online.config import OnlineConfig
    path = _cfg_path()
    assert OnlineConfig.load(path) == OnlineConfig() and not path.exists()
    path.write_text("")
    assert OnlineConfig.load(path) == OnlineConfig()


@case("ats_online.OnlineConfig.load", "null", "JSON nulls everywhere: defaults")
def _():
    from ats_online.config import OnlineConfig
    path = _cfg_path()
    path.write_text('{"enabled": null, "accounts": {"affinda": null, "edenai": {"api_key": null}}, '
                    '"providers": [null], "last_selection": null}')
    cfg = OnlineConfig.load(path)
    assert not cfg.enabled and cfg.enabled_providers() == [] and cfg.last_selection == []


@case("ats_online.OnlineConfig.load", "min", "a 1-char API key")
def _():
    from ats_online.config import OnlineConfig
    path = _cfg_path()
    OnlineConfig(True, [], {"affinda": dict(_AFFINDA_ACCOUNT, api_key="k")}).save(path)
    assert OnlineConfig.load(path).provider("affinda").api_key == "k"


@case("ats_online.OnlineConfig.load", "max", "1000 old custom providers, 100k-char key: fast")
def _():
    from ats_online.config import OnlineConfig
    path = _cfg_path()
    old = [{"id": f"p{i}", "name": f"P{i}", "url": "https://ats.invalid/"} for i in range(1000)]
    path.write_text(json.dumps({"enabled": True, "providers": old, "accounts": {
        "affinda": dict(_AFFINDA_ACCOUNT, api_key="k" * 100_000)}}))
    cfg = timed(lambda: OnlineConfig.load(path), 5.0)
    assert [p.id for p in cfg.enabled_providers()] == ["affinda"]


def _affinda_body(**data) -> dict:
    return {"data": data}


@case("ats_online.affinda.read", "happy", "the sample as Affinda reads it")
def _():
    from ats.truth import truth_from
    from ats_online.providers import affinda
    from tools.fake_ats_server import affinda_parser_body
    main = sample_main()
    parsed = affinda.read(affinda_parser_body(truth_from(view_model(main), main)))
    assert parsed.name == "Alex Example" and len(parsed.jobs) == 2 and parsed.skills


@case("ats_online.affinda.read", "zero", "no data, empty data: ValueError (no finding)")
def _():
    from ats_online.providers import affinda
    for body in ({}, {"data": {}}, [], ""):
        rejects(lambda b=body: affinda.read(b), (ValueError,))


@case("ats_online.affinda.read", "null", "JSON null fields: read as missing")
def _():
    from ats_online.providers import affinda
    parsed = affinda.read(_affinda_body(name=None, emails=None, phoneNumbers=None,
                                        workExperience=None, skills=None, education=None,
                                        person=None, contact=None, x=1))
    assert parsed.name is None and parsed.jobs == () and parsed.skills == ()


@case("ats_online.affinda.read", "min", "one job with only a title, one 1-char skill")
def _():
    from ats_online.providers import affinda
    parsed = affinda.read(_affinda_body(workExperience=[{"jobTitle": "X"}],
                                        skills=[{"name": "C"}]))
    assert parsed.jobs[0].title == "X" and parsed.jobs[0].start is None
    assert parsed.skills == ("C",)


@case("ats_online.affinda.read", "max", "10k jobs, 10k skills, 100k-char texts: under 5 s")
def _():
    from ats_online.providers import affinda
    jobs = [{"jobTitle": "T" * 100_000, "organization": "O", "dateRange": {
        "start": {"date": "2020-01-01", "precision": "month"}}}] * 10_000
    body = _affinda_body(workExperience=jobs, skills=[{"name": f"S{i}"} for i in range(10_000)])
    parsed = timed(lambda: affinda.read(body), 5.0)
    assert len(parsed.jobs) == 10_000 and len(parsed.skills) == 10_000


def _eden_body(**extracted) -> dict:
    return {"status": "success", "error": None, "output": {"extracted_data": extracted}}


@case("ats_online.edenai.read", "happy", "the sample as Eden AI reads it")
def _():
    from ats.truth import truth_from
    from ats_online.providers import edenai
    from tools.fake_ats_server import edenai_parser_body
    main = sample_main()
    parsed = edenai.read(edenai_parser_body(truth_from(view_model(main), main)))
    assert parsed.name == "Alex Example" and len(parsed.jobs) == 2 and parsed.skills
    assert [j.ongoing for j in parsed.jobs] == [True, False]


@case("ats_online.edenai.read", "zero", "no output, a failed parse: ValueError (no finding)")
def _():
    from ats_online.providers import edenai
    for body in ({}, _eden_body(), {"status": "fail", "error": "x"}, {"detail": "no credit"},
                 [], ""):
        rejects(lambda b=body: edenai.read(b), (ValueError,))


@case("ats_online.edenai.read", "null", "JSON null fields: read as missing")
def _():
    from ats_online.providers import edenai
    parsed = edenai.read(_eden_body(personal_infos=None, work_experience=None, skills=None,
                                    education=None, x=1))
    assert parsed.name is None and parsed.jobs == () and parsed.skills == ()


@case("ats_online.edenai.read", "min", "one job with only a title, one 1-char skill")
def _():
    from ats_online.providers import edenai
    parsed = edenai.read(_eden_body(work_experience={"entries": [{"title": "X"}]},
                                    skills=[{"name": "C"}]))
    assert parsed.jobs[0].title == "X" and parsed.jobs[0].start is None
    assert not parsed.jobs[0].ongoing and parsed.skills == ("C",)


@case("ats_online.edenai.read", "max", "10k jobs, 10k skills, 100k-char texts: under 5 s")
def _():
    from ats_online.providers import edenai
    jobs = [{"title": "T" * 100_000, "company": "O", "start_date": "2020-01-01",
             "end_date": "Present"}] * 10_000
    body = _eden_body(work_experience={"entries": jobs},
                      skills=[{"name": f"S{i}"} for i in range(10_000)])
    parsed = timed(lambda: edenai.read(body), 5.0)
    assert len(parsed.jobs) == 10_000 and len(parsed.skills) == 10_000


@case("ats_online.deanonymize_text", "happy", "stand-in name mapped back, date as sent")
def _():
    import random
    from ats_online.deanonymize import deanonymize_text
    from ats_online.anonymize import anonymize
    g = anonymize(sample_main(), rng=random.Random(3))
    name = rd.find_section(g.main, "contact")["data"]["name"]
    start = rd.find_section(g.main, "experience")["items"][0]["start_date"][:7]
    assert deanonymize_text(f"{name} since {start}", g) == "Alex Example since 2022-03"


@case("ats_online.deanonymize_text", "zero", "empty text")
def _():
    from ats_online.deanonymize import deanonymize_text
    from ats_online.anonymize import anonymize
    assert deanonymize_text("", anonymize({"sections": []})) == ""


na("ats_online.deanonymize_text", "null", "code-only input: provider text is made a str")


@case("ats_online.deanonymize_text", "min", "1-char text and a lone year")
def _():
    from ats_online.deanonymize import deanonymize_text
    from ats_online.anonymize import anonymize
    g = anonymize(sample_main())
    assert deanonymize_text("a", g) == "a" and deanonymize_text("2001", g) == "2001"


@case("ats_online.deanonymize_text", "max", "100k-char text: under the budget")
def _():
    from ats_online.deanonymize import deanonymize_text
    from ats_online.anonymize import anonymize
    g = anonymize(sample_main())
    assert len(timed(lambda: deanonymize_text("Word 2019, " * 9100, g), 5.0)) > 90_000


# ── runner ───────────────────────────────────────────────────────────────


def run() -> list[Result]:
    for call, category, what, fn in CASES:
        try:
            fn()
            RESULTS.append(Result(call, category, what, True))
        except NotApplicable:
            RESULTS.append(Result(call, category, what, True, na=True))
        except AssertionError as e:
            RESULTS.append(Result(call, category, what, False, str(e)))
        except Exception as e:  # noqa: BLE001 - an unexpected crash is a finding too
            RESULTS.append(Result(call, category, what, False,
                                  f"crashed with {type(e).__name__}: {str(e)[:200]}"))
    return RESULTS


def print_matrix(results: list[Result]) -> None:
    calls: dict[str, dict[str, list[Result]]] = {}
    for r in results:
        calls.setdefault(r.call, {}).setdefault(r.category, []).append(r)
    width = max(len(c) for c in calls)
    print(f"{'call':{width}}  " + "  ".join(f"{c:5}" for c in CATEGORIES))
    for call, cats in calls.items():
        cells = []
        for c in CATEGORIES:
            rs = cats.get(c)
            if rs is None:
                cells.append("  -  ")
            elif all(r.na for r in rs):
                cells.append(" n/a ")
            else:
                cells.append(" ok  " if all(r.ok for r in rs) else " FAIL")
        print(f"{call:{width}}  " + "  ".join(cells))


def main() -> int:
    quiet = "--quiet" in sys.argv
    results = run()
    if not quiet:
        print_matrix(results)
    failed = [r for r in results if not r.ok]
    if failed:
        print("\nFailures:")
        for r in failed:
            print(f"FAIL [{r.category}] {r.call}: {r.what}\n     {r.detail}")
    calls = {r.call for r in results}
    covered = {(r.call, r.category) for r in results}
    nas = {(r.call, r.category) for r in results if r.na}
    print(f"\n{len(results) - len(failed)}/{len(results)} cases passed; {len(calls)} calls, "
          f"{len(covered)}/{len(calls) * len(CATEGORIES)} cells covered ({len(nas)} n/a)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
