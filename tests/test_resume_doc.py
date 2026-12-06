"""
tests/test_resume_doc.py
The resume document model: loader, reset, save to library, refresh, and the
1.0 migration (no pytest / PySide6 needed).

Run:  uv run python tests/test_resume_doc.py
"""

from __future__ import annotations

import copy
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.database import Database  # noqa: E402
from resume import doc as resume_doc  # noqa: E402
from resume.render import view_model  # noqa: E402
from resume.sections import (  # noqa: E402
    REGISTRY,
    contact,
    diff,
    education,
    experience,
    languages,
    projects,
    reset,
    summary,
)
from tests.legacy_fixture import insert_legacy_apps, make_legacy_db  # noqa: E402
from tools.perf_fixtures import build_fixture  # noqa: E402
from version import APP_VERSION, encode_version  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="resumegen-doc-"))
_count = 0


# ── helpers ──────────────────────────────────────────────────────────────


def _fixture_db() -> tuple[Database, int]:
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"doc-{_count}.db", "typical")
    db = Database(fx.db_path)
    db.connect()
    return db, fx.profile_id


def _new_app(db: Database, profile_id: int, company: str = "Acme") -> tuple[int, dict]:
    doc = resume_doc.build(db, profile_id, [])
    app_id = db.create_application(
        profile_id=profile_id, status_id=1, position_name="Dev", company_name=company,
        resume_doc=resume_doc.dumps(doc),
    )
    return app_id, doc


def _section(doc: dict, kind: str) -> dict:
    return resume_doc.find_section(doc["main"], kind)


def _stored(db: Database, app_id: int) -> dict:
    return json.loads(db.get_application(app_id)["resume_doc"])


# One editable node per item type: (item type, node, parent, field, new value).
def _item_cases(doc: dict) -> list[tuple]:
    contact_data = _section(doc, "contact")["data"]
    job = _section(doc, "experience")["items"][0]
    return [
        (contact.CONTACT, contact_data, None, "location", "Mars"),
        (contact.WEBSITE, contact_data["websites"][0], contact_data, "url", "https://new.example"),
        (summary.SUMMARY, _section(doc, "summary")["data"], None, "text", "New summary."),
        (experience.EXPERIENCE, job, None, "organization_description", "New description"),
        (experience.BULLET, job["bullets"][0], job, "text", "New bullet."),
        (education.EDUCATION, _section(doc, "education")["items"][0], None, "degree", "PhD"),
        (languages.LANGUAGE, _section(doc, "languages")["items"][0], None,
         "proficiency_level", "C2"),
        (projects.PROJECT, _section(doc, "projects")["items"][0], None, "text", "New text."),
    ]


# ── document / loader ────────────────────────────────────────────────────


def test_json_round_trip() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    again = resume_doc.load(resume_doc.dumps(doc))
    assert again == doc
    assert view_model(again["main"]) == view_model(doc["main"])
    assert [s["kind"] for s in doc["main"]["sections"]] == list(REGISTRY)


def test_loader_appends_missing_kind_disabled() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    doc["main"]["sections"] = [s for s in doc["main"]["sections"] if s["kind"] != "languages"]
    loaded = resume_doc.load(resume_doc.dumps(doc))
    added = _section(loaded, "languages")
    assert loaded["main"]["sections"][-1] is added
    assert added["enabled"] is False
    assert len(added["items"]) == 3, "appended with the library's items"
    assert view_model(loaded["main"])["sections_enabled"]["languages"] is False


def test_loader_keeps_unknown_kind_and_render_skips_it() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    doc["main"]["sections"].insert(1, {"kind": "awards", "enabled": True, "items": [{"x": 1}]})
    loaded = resume_doc.load(resume_doc.dumps(doc))
    assert _section(loaded, "awards") == {"kind": "awards", "enabled": True, "items": [{"x": 1}]}
    again = json.loads(resume_doc.dumps(loaded))
    assert any(s["kind"] == "awards" for s in again["main"]["sections"]), "must round-trip"
    view = view_model(loaded["main"])
    assert "awards" not in view["section_order"]


def test_loader_versions() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    for bad in (dict(doc, doc_version=resume_doc.DOC_VERSION + 1), dict(doc, doc_version=None)):
        try:
            resume_doc.load(json.dumps(bad))
        except ValueError:
            continue
        raise AssertionError(f"doc_version {bad['doc_version']!r} must be refused")
    old = copy.deepcopy(doc)
    old["doc_version"] = 0
    old["main"]["legacy_flag"] = True
    upgraders = resume_doc._UPGRADERS
    upgraders[0] = lambda d: {**d, "doc_version": 1, "upgraded": True}
    try:
        loaded = resume_doc.load(json.dumps(old))
    finally:
        del upgraders[0]
    assert loaded["upgraded"] is True and loaded["doc_version"] == 1


def test_build_without_profile_falls_back() -> None:
    db, profile_id = _fixture_db()
    other = db.upsert_profile("Other", "Other summary.")
    doc = resume_doc.build(db, None, [])
    origin = doc["origin"]
    assert origin["profile_keyword_ids"] == []
    assert {p["origin_id"] for p in origin["summaries"]} == {profile_id, other}
    assert origin["style"]["font_family"] == "Noto Sans", "default template"
    assert _section(doc, "keywords")["items"] == []
    db.execute("UPDATE app_settings SET default_template_id=NULL")
    style = resume_doc.build(db, None, [])["origin"]["style"]
    assert style == {**resume_doc.STYLE_DEFAULTS, "date_format": "MMM YYYY"}


# ── reset ────────────────────────────────────────────────────────────────


def test_reset_per_kind() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    for item_type, node, parent, field, value in _item_cases(doc):
        before = dict(node)
        assert not diff(item_type, node, doc["origin"], parent), item_type.name
        node[field] = value
        assert diff(item_type, node, doc["origin"], parent), item_type.name
        reset(item_type, node, doc["origin"], parent)
        assert node == before, f"{item_type.name}: {node} != {before}"
        assert not diff(item_type, node, doc["origin"], parent)


def test_reset_restores_only_own_fields() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    job = _section(doc, "experience")["items"][0]
    job["organization_description"] = "Mine"
    job["bullets"][0]["text"] = "Mine too"
    del job["bullets"][1]
    reset(experience.EXPERIENCE, job, doc["origin"])
    assert job["organization_description"] != "Mine"
    assert job["bullets"][0]["text"] == "Mine too", "children reset separately"
    assert len(job["bullets"]) == 3, "inclusion untouched"


# ── save to library ──────────────────────────────────────────────────────


def test_promote_per_kind() -> None:
    db, profile_id = _fixture_db()
    app_id, doc = _new_app(db, profile_id)
    other_id, _ = _new_app(db, profile_id, "Other")
    other_before = db.get_application(other_id)["resume_doc"]
    for item_type, node, parent, field, value in _item_cases(doc):
        node[field] = value
        assert resume_doc.promote_check(db, item_type, node, parent, doc["origin"]) == "ok"
        resume_doc.promote_item(db, app_id, doc, item_type, node, parent)
        live = item_type.library_fields(db, node, parent)
        assert live[field] == value, f"{item_type.name}: library not updated"
        assert not diff(item_type, node, doc["origin"], parent), "origin takes the node"
        stored = _stored(db, app_id)
        assert stored["origin"] == doc["origin"] and stored["main"] == doc["main"]
    assert db.get_application(other_id)["resume_doc"] == other_before, "other app touched"
    # a new application snapshots the promoted values
    fresh = resume_doc.build(db, profile_id, [])
    assert _section(fresh, "experience")["items"][0]["bullets"][0]["text"] == "New bullet."


def test_promote_keeps_sort_order_and_keywords() -> None:
    db, profile_id = _fixture_db()
    app_id, doc = _new_app(db, profile_id)
    job = _section(doc, "experience")["items"][0]
    bullet = job["bullets"][1]
    row = db.fetch_one("SELECT * FROM bullet_point WHERE id=?", (bullet["origin_id"],))
    kws = db.get_bullet_point_keywords(bullet["origin_id"])
    bullet["text"] = "Changed"
    resume_doc.promote_item(db, app_id, doc, experience.BULLET, bullet, job)
    after = db.fetch_one("SELECT * FROM bullet_point WHERE id=?", (bullet["origin_id"],))
    assert after["sort_order"] == row["sort_order"]
    assert db.get_bullet_point_keywords(bullet["origin_id"]) == kws
    lang = _section(doc, "languages")["items"][2]
    sort_before = db.fetch_one("SELECT sort_order FROM language WHERE id=?",
                               (lang["origin_id"],))["sort_order"]
    lang["proficiency_level"] = "C2"
    resume_doc.promote_item(db, app_id, doc, languages.LANGUAGE, lang)
    assert db.fetch_one("SELECT sort_order FROM language WHERE id=?",
                        (lang["origin_id"],))["sort_order"] == sort_before


def test_language_schema_and_default_order() -> None:
    """The language table has sort_order from the start (no migration line on
    a new database). New languages go to the end of the default order, updates
    keep their place, and a new resume starts in the library order."""
    import contextlib
    import io

    out = io.StringIO()
    db = Database(_tmp / "language-order.db")
    with contextlib.redirect_stdout(out):
        db.connect()
    assert "language.sort_order" not in out.getvalue(), out.getvalue()
    assert "sort_order" in {c["name"] for c in db.fetch_all("PRAGMA table_info(language)")}

    def names() -> list[str]:
        return [l["name"] for l in db.get_languages()]

    english = db.upsert_language("English", "Native")
    german = db.upsert_language("German", "B2")
    french = db.upsert_language("French", "A2")
    assert names() == ["English", "German", "French"], names()
    assert db.upsert_language("German", "C1") == german, "same name updates in place"
    db.upsert_language("English", "Fluent", id=english)
    assert names() == ["English", "German", "French"], "updates keep their position"

    db.set_language_order([french, english, german])
    assert names() == ["French", "English", "German"]
    doc = resume_doc.build(db, db.upsert_profile("P"), [])
    in_resume = [l["name"] for l in _section(doc, "languages")["items"]]
    assert in_resume == ["French", "English", "German"], in_resume
    rendered = [l["name"] for l in view_model(doc["main"])["languages"]]
    assert rendered == ["French", "English", "German"], rendered
    db.close()


def test_promote_recreated_language_goes_last() -> None:
    db, profile_id = _fixture_db()
    app_id, doc = _new_app(db, profile_id)
    node = _section(doc, "languages")["items"][0]
    db.delete_language(node["origin_id"])
    resume_doc.promote_item(db, app_id, doc, languages.LANGUAGE, node, None, recreate=True)
    assert db.get_languages()[-1]["name"] == node["name"], db.get_languages()
    db.close()


def test_promote_is_all_or_nothing() -> None:
    db, profile_id = _fixture_db()
    app_id, doc = _new_app(db, profile_id)
    job = _section(doc, "experience")["items"][0]
    bullet = job["bullets"][0]
    library_before = bullet["text"]
    origin_before = copy.deepcopy(doc["origin"])
    stored_before = db.get_application(app_id)["resume_doc"]
    bullet["text"] = "Never saved"

    def boom(*_args):
        raise sqlite3.OperationalError("disk I/O error (injected)")

    db.save_resume_doc = boom
    try:
        resume_doc.promote_item(db, app_id, doc, experience.BULLET, bullet, job)
        raise AssertionError("expected the injected failure")
    except sqlite3.OperationalError:
        pass
    finally:
        del db.save_resume_doc
    live = experience.BULLET.library_fields(db, bullet, job)
    assert live["text"] == library_before, "library write must roll back"
    assert doc["origin"] == origin_before, "in-memory origin must be restored"
    assert db.get_application(app_id)["resume_doc"] == stored_before


def test_promote_conflict_and_deleted() -> None:
    db, profile_id = _fixture_db()
    app_id, doc = _new_app(db, profile_id)
    job = _section(doc, "experience")["items"][0]
    bullet, other = job["bullets"][0], job["bullets"][1]
    bullet["text"] = "Mine"
    db.update_bullet_text(bullet["origin_id"], "Edited elsewhere")
    assert resume_doc.promote_check(db, experience.BULLET, bullet, job, doc["origin"]) == "conflict"
    resume_doc.promote_item(db, app_id, doc, experience.BULLET, bullet, job)  # overwrite
    assert experience.BULLET.library_fields(db, bullet, job)["text"] == "Mine"

    other["text"] = "Recreate me"
    old_id = other["origin_id"]
    db.delete_bullet_point(old_id)
    assert resume_doc.promote_check(db, experience.BULLET, other, job, doc["origin"]) == "deleted"
    resume_doc.promote_item(db, app_id, doc, experience.BULLET, other, job, recreate=True)
    assert other["origin_id"] != old_id
    row = db.fetch_one("SELECT * FROM bullet_point WHERE id=?", (other["origin_id"],))
    assert row["text"] == "Recreate me" and row["work_experience_id"] == job["origin_id"]
    assert not diff(experience.BULLET, other, doc["origin"], job)

    summary_node = _section(doc, "summary")["data"]
    db.delete_profile(summary_node["source_profile_id"])
    assert resume_doc.promote_check(
        db, summary.SUMMARY, summary_node, None, doc["origin"]) == "deleted"
    assert not summary.SUMMARY.can_recreate


# ── refresh from library ─────────────────────────────────────────────────


def test_refresh() -> None:
    db, profile_id = _fixture_db()
    _, doc = _new_app(db, profile_id)
    job = _section(doc, "experience")["items"][0]
    b_plain, b_edited, b_removed = job["bullets"][0], job["bullets"][1], job["bullets"][2]
    b_edited["text"] = "My wording"
    job["bullets"].remove(b_removed)

    db.update_bullet_text(b_plain["origin_id"], "Library update A")
    db.update_bullet_text(b_edited["origin_id"], "Library update B")
    db.update_bullet_text(b_removed["origin_id"], "Library update C")
    new_bullet = db.upsert_bullet_point(job["origin_id"], "Brand new bullet", 9)
    new_project = db.upsert_project("Project New", "", "2026-01", None, False, "t")
    db.execute("UPDATE resume_template SET font_size=12.5")

    plan = resume_doc.refresh(db, doc)
    assert plan.added == 2
    assert [c.node for c in plan.conflicts] == [b_edited]
    assert plan.conflicts[0].library == {"text": "Library update B"}
    assert plan.conflicts[0].mine == {"text": "My wording"}
    assert {t.name for t, _, _ in plan.silent} == {"style", "bullet"}
    assert doc["origin"] != plan.origin, "refresh() itself changes nothing"

    keep = copy.deepcopy(doc)
    resume_doc.apply_refresh(keep, resume_doc.refresh(db, keep), keep_mine={0})
    resume_doc.apply_refresh(doc, plan)  # "Use library version" for every conflict
    kept_job = _section(keep, "experience")["items"][0]
    assert kept_job["bullets"][1]["text"] == "My wording"
    assert diff(experience.BULLET, kept_job["bullets"][1], keep["origin"], kept_job)
    assert b_edited["text"] == "Library update B"
    assert b_plain["text"] == "Library update A", "unedited items update silently"
    assert doc["main"]["style"]["font_size"] == 12.5
    texts = [b["text"] for b in job["bullets"]]
    assert "Library update C" not in texts and "Brand new bullet" not in texts, \
        "refresh never adds to main"
    pool = experience.origin_job(doc["origin"], job)["bullets"]
    assert any(b["origin_id"] == new_bullet for b in pool), "new bullet in the picker pool"
    assert any(p["origin_id"] == new_project for p in doc["origin"]["projects"])


def test_refresh_keeps_rows_deleted_from_library() -> None:
    db, profile_id = _fixture_db()
    _, doc = _new_app(db, profile_id)
    project = _section(doc, "projects")["items"][0]
    db.delete_project(project["origin_id"])
    plan = resume_doc.refresh(db, doc)
    resume_doc.apply_refresh(doc, plan)
    assert project in _section(doc, "projects")["items"]
    assert any(p["origin_id"] == project["origin_id"] for p in doc["origin"]["projects"])


# ── migration ────────────────────────────────────────────────────────────


def _legacy_db() -> tuple[Path, dict[str, int]]:
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"legacy-{_count}.db", "typical")
    make_legacy_db(fx.db_path)
    ids = insert_legacy_apps(fx.db_path, fx.profile_id)
    conn = sqlite3.connect(fx.db_path)
    conn.execute(
        "INSERT INTO application_referral (application_id, name, date_added) VALUES (?,?,?)",
        (ids["full"], "Jo", "2026-01-05"),
    )
    conn.commit()
    conn.close()
    return fx.db_path, ids


def test_migration() -> None:
    path, ids = _legacy_db()
    db = Database(path)
    db.connect()
    try:
        columns = {r["name"] for r in db.fetch_all("PRAGMA table_info(job_application)")}
        assert columns == {"id", "profile_id", "status_id", "position_name", "company_name",
                           "date_created", "date_applied", "date_last_updated",
                           "resume_pdf_path", "job_posting_url", "job_posting_description",
                           "resume_doc"}, columns
        tables = {r["name"] for r in db.fetch_all("SELECT name FROM sqlite_master")}
        assert "application_bullet_override" not in tables
        assert db.data_version() == APP_VERSION == (1, 1)
        assert db.conn.execute("PRAGMA user_version").fetchone()[0] == encode_version((1, 1))
        full = db.get_application(ids["full"])
        assert full["company_name"] == "Initech" and full["status"] == "interview"
        assert full["date_created"] == "2026-01-02"
        assert full["job_posting_url"] == "https://full.example/job"
        assert db.get_application(ids["noprofile"])["profile_id"] is None
        assert [r["name"] for r in db.get_application_referrals(ids["full"])] == ["Jo"]
        docs = {name: resume_doc.load(db.get_application(i)["resume_doc"]) for name, i in ids.items()}
        assert "resume_doc" not in db.get_applications()[0]
    finally:
        db.close()
    backups = list(path.parent.glob(f"{path.name}.pre-1.0-*"))
    assert len(backups) == 1, backups
    conn = sqlite3.connect(backups[0])
    legacy_cols = {r[1] for r in conn.execute("PRAGMA table_info(job_application)")}
    conn.close()
    assert "included_bullets" in legacy_cols, "backup holds the pre-1.0 data"

    # idempotent: a second connect changes nothing and makes no new backup
    db = Database(path)
    db.connect()
    try:
        again = {name: resume_doc.load(db.get_application(i)["resume_doc"])
                 for name, i in ids.items()}
        assert again == docs
    finally:
        db.close()
    assert len(list(path.parent.glob(f"{path.name}.pre-1.0-*"))) == 1


def test_migration_rolls_back_on_failure() -> None:
    path, ids = _legacy_db()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE job_application SET included_bullets='{not json' WHERE id=?",
                 (ids["full"],))
    conn.commit()
    conn.close()
    db = Database(path)
    try:
        db.connect()
        raise AssertionError("expected the migration to fail")
    except RuntimeError as e:
        assert f"application {ids['full']}" in str(e)
    finally:
        db.close()
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(job_application)")}
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    assert "included_bullets" in cols and "resume_doc" not in cols, "must roll back"
    assert version == 1, "still 0.1"


def _assert_still_pre_1_0(path: Path) -> None:
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(job_application)")}
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    assert "included_bullets" in cols and "resume_doc" not in cols, "must roll back"
    assert version == 1, "still 0.1"


def test_migration_blocked_message_names_the_problem() -> None:
    """A value the conversion can't read stops the upgrade before anything is
    changed (no backup either), naming the application, column and fix."""
    from db.migrations.m1_resume_doc import MigrationBlocked

    path, ids = _legacy_db()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE job_application SET sections_enabled='null' WHERE id=?", (ids["full"],))
    conn.commit()
    conn.close()
    db = Database(path)
    try:
        db.connect()
        raise AssertionError("expected the upgrade to be blocked")
    except MigrationBlocked as e:
        message = str(e)
    finally:
        db.close()
    assert f"job application {ids['full']} " in message
    assert "column sections_enabled holds null" in message
    assert f"UPDATE job_application SET sections_enabled=NULL WHERE id={ids['full']};" in message
    assert "your data is unchanged" in message
    _assert_still_pre_1_0(path)
    assert not list(path.parent.glob(f"{path.name}.pre-1.0-*")), "no backup when blocked early"


def test_migration_rolls_back_when_conversion_fails() -> None:
    """A failure past the pre-flight check rolls the whole conversion back."""
    from db.migrations.m1_resume_doc import MigrationBlocked

    path, ids = _legacy_db()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE job_application SET included_languages=? WHERE id=?",
                 ('[{"id": [1]}]', ids["full"]))  # passes the shape check, fails converting
    conn.commit()
    conn.close()
    db = Database(path)
    try:
        db.connect()
        raise AssertionError("expected the migration to fail")
    except MigrationBlocked as e:
        assert f"job application {ids['full']} " in str(e) and "backup" in str(e)
    finally:
        db.close()
    _assert_still_pre_1_0(path)


def test_new_database_is_1_0_without_backup() -> None:
    path = _tmp / "fresh.db"
    db = Database(path)
    db.connect()
    try:
        assert db.data_version() == (1, 1)  # 1.0 conversion done, stamped current
    finally:
        db.close()
    assert not list(_tmp.glob("fresh.db.pre-1.0-*"))


# ── template style (1.1) ─────────────────────────────────────────────────

LAYOUT = {"paper": "us-letter", "heading_labels": {"experience": "Work"}}
FILES = {"main.typ": "#let data = json(bytes(sys.inputs.data))\n= #data.contact.name\n"}


def _template(db: Database, name: str = "Custom", **kw) -> int:
    return db.upsert_template(name, "Noto Sans", 10.5, 7, 7, 7, 7, 2, 5,
                              layout=kw.get("layout", LAYOUT), files=kw.get("files", FILES))


def test_snapshot_carries_template_layout_files_and_ref() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    db.execute("UPDATE app_settings SET default_template_id=?", (tid,))
    style = resume_doc.build(db, profile_id, [])["origin"]["style"]
    assert style["layout"] == LAYOUT and style["files"] == FILES
    assert style["template_id"] == tid and style["template_name"] == "Custom"
    assert style["font_size"] == 10.5
    explicit = resume_doc.snapshot_style(db, profile_id, tid)
    assert explicit == style
    missing = resume_doc.snapshot_style(db, profile_id, 10**9)
    assert missing["template_id"] == tid, "a missing template falls back to the precedence"
    plain = resume_doc.snapshot_style(db, profile_id)
    assert plain == style


def test_snapshot_without_template_has_defaults_and_no_ref() -> None:
    db, profile_id = _fixture_db()
    db.execute("UPDATE app_settings SET default_template_id=NULL")
    style = resume_doc.build(db, profile_id, [])["origin"]["style"]
    assert style["layout"] == {} and style["files"] is None
    assert "template_id" not in style and "template_name" not in style


def test_damaged_template_json_falls_back_to_defaults() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    db.execute("UPDATE resume_template SET layout='{oops' WHERE id=?", (tid,))
    try:
        db.get_template(tid)
    except ValueError as e:
        assert "Custom" in str(e) and "layout" in str(e)
    else:
        raise AssertionError("damaged layout JSON accepted")
    style = resume_doc.snapshot_style(db, profile_id, tid)
    assert style["layout"] == {} and style["files"] is None and style["font_size"] == 10.5


def test_reset_and_modified_cover_layout_and_files() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    doc = resume_doc.build(db, profile_id, [])
    resume_doc.use_template(doc, db, tid)
    style = doc["main"]["style"]
    assert not diff(resume_doc.STYLE_ITEM, style, doc["origin"])
    style["layout"] = {"paper": "a4"}
    style["files"] = None
    assert diff(resume_doc.STYLE_ITEM, style, doc["origin"]), "layout / files edits are modifications"
    reset(resume_doc.STYLE_ITEM, style, doc["origin"])
    assert style["layout"] == LAYOUT and style["files"] == FILES
    assert style["layout"] is not doc["origin"]["style"]["layout"], "reset must copy, not share"
    assert not diff(resume_doc.STYLE_ITEM, style, doc["origin"])


def test_refresh_covers_layout_and_files() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    doc = resume_doc.build(db, profile_id, [])
    resume_doc.use_template(doc, db, tid)
    db.upsert_template("Renamed", "Noto Sans", 10.5, 7, 7, 7, 7, 2, 5, id=tid,
                       layout={"paper": "a4"}, files=None)
    plan = resume_doc.refresh(db, doc)
    assert [t.name for t, _, _ in plan.silent] == ["style"] and not plan.conflicts
    resume_doc.apply_refresh(doc, plan)
    style = doc["main"]["style"]
    assert style["layout"] == {"paper": "a4"} and style["files"] in (None, "")
    assert style["template_id"] == tid and style["template_name"] == "Renamed"

    style["layout"] = {"paper": "us-letter"}  # edited in this resume
    db.upsert_template("Renamed", "Noto Sans", 10.5, 7, 7, 7, 7, 2, 5, id=tid,
                       layout={"bullet": "–"}, files=FILES)
    plan = resume_doc.refresh(db, doc)
    assert len(plan.conflicts) == 1
    assert set(plan.conflicts[0].changed_fields()) == {"layout", "files"}


def test_refresh_tracks_the_picked_template() -> None:
    db, profile_id = _fixture_db()
    default_id = db.get_settings()["default_template_id"]
    picked = _template(db, "Picked")
    doc = resume_doc.build(db, profile_id, [])
    assert doc["origin"]["style"]["template_id"] == default_id
    resume_doc.use_template(doc, db, picked)
    db.execute("UPDATE resume_template SET font_size=13 WHERE id=?", (picked,))
    db.execute("UPDATE resume_template SET font_size=9 WHERE id=?", (default_id,))
    resume_doc.apply_refresh(doc, resume_doc.refresh(db, doc))
    assert doc["main"]["style"]["font_size"] == 13
    assert doc["origin"]["style"]["template_id"] == picked


def test_1_0_doc_loads_without_diff_or_conflict() -> None:
    db, profile_id = _fixture_db()
    doc = resume_doc.build(db, profile_id, [])
    old = json.loads(resume_doc.dumps(doc))
    for style in (old["origin"]["style"], old["main"]["style"]):
        for key in ("layout", "files", "template_id", "template_name"):
            style.pop(key, None)
    loaded = resume_doc.load(json.dumps(old))
    for style in (loaded["origin"]["style"], loaded["main"]["style"]):
        assert style["layout"] == {} and style["files"] is None
    assert not diff(resume_doc.STYLE_ITEM, loaded["main"]["style"], loaded["origin"])
    plan = resume_doc.refresh(db, loaded)
    assert not plan.conflicts, [c.changed_fields() for c in plan.conflicts]


def test_use_template_keeps_date_format() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    doc = resume_doc.build(db, profile_id, [])
    doc["main"]["style"]["date_format"] = "MM/YYYY"
    resume_doc.use_template(doc, db, tid)
    origin, main = doc["origin"]["style"], doc["main"]["style"]
    assert origin["template_id"] == main["template_id"] == tid
    assert main["layout"] == origin["layout"] == LAYOUT and main["files"] == FILES
    assert main["layout"] is not origin["layout"]
    assert main["date_format"] == "MM/YYYY" and origin["date_format"] == "MMM YYYY"
    try:
        resume_doc.use_template(doc, db, 10**9)
    except LookupError:
        pass
    else:
        raise AssertionError("a missing template was accepted")
    assert doc["main"]["style"]["template_id"] == tid, "a failed pick changes nothing"


def test_clone_copies_template_style_verbatim() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    app_id, doc = _new_app(db, profile_id)
    resume_doc.use_template(doc, db, tid)
    db.save_resume_doc(app_id, resume_doc.dumps(doc))
    clone_id = db.clone_application(app_id, "Other", "Dev", profile_id, "", 1)
    assert db.get_application(clone_id)["resume_doc"] == db.get_application(app_id)["resume_doc"]
    assert _stored(db, clone_id)["main"]["style"]["files"] == FILES


def test_delete_template_clears_references() -> None:
    db, profile_id = _fixture_db()
    tid = _template(db)
    db.execute("UPDATE app_settings SET default_template_id=?", (tid,))
    app_id, doc = _new_app(db, profile_id)
    db.delete_template(tid)
    assert db.get_settings()["default_template_id"] is None, "Settings default -> none"
    assert _stored(db, app_id)["main"]["style"]["files"] == FILES, "documents keep their snapshot"


# ── runner ───────────────────────────────────────────────────────────────


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            import traceback
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
