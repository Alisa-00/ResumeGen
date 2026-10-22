"""
tests/test_clone.py
Self-contained tests for Database.clone_application (no pytest / PySide6 required).

Run:  python3 tests/test_clone.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.database import Database  # noqa: E402

COPIED_COLUMNS = (
    "section_order",
    "sections_enabled",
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


def _db() -> Database:
    db = Database(Path(tempfile.mkdtemp()) / "clone.db")
    db.connect()
    return db


def _statuses(db: Database) -> dict[str, int]:
    return {s["status"]: s["id"] for s in db.get_statuses()}


def _source(db: Database) -> tuple[int, int, int]:
    """Create a fully customised application. Returns (app_id, profile_id, bullet_id)."""
    profile_id = db.upsert_profile("Backend")
    exp_id = db.execute(
        "INSERT INTO work_experience (organization_name, position_name) VALUES (?,?)",
        ("Acme", "Dev"),
    )
    bullet_id = db.execute(
        "INSERT INTO bullet_point (work_experience_id, text) VALUES (?,?)",
        (exp_id, "Built things"),
    )
    app_id = db.upsert_application(
        profile_id=profile_id,
        status_id=_statuses(db)["interview"],
        position_name="Senior Dev",
        company_name="OldCo",
        date_applied="2026-01-01",
        extra_keywords="[1, 2]",
    )
    db.upsert_application(
        profile_id=profile_id,
        status_id=_statuses(db)["interview"],
        position_name="Senior Dev",
        company_name="OldCo",
        date_applied="2026-01-01",
        extra_keywords="[1, 2]",
        section_order=json.dumps(["summary", "experience"]),
        sections_enabled=json.dumps({"summary": 1, "projects": 0}),
        resume_pdf_path="/tmp/old.pdf",
        selected_summary_id=7,
        summary_text_override="Tailored summary",
        contact_override=json.dumps({"email": "x@y.z"}),
        websites_override=json.dumps([]),
        experience_overrides=json.dumps({str(exp_id): {"title": "Lead"}}),
        included_experiences=json.dumps([exp_id]),
        included_education=json.dumps([]),
        included_projects=json.dumps([3]),
        included_bullets=json.dumps({str(exp_id): [bullet_id]}),
        education_overrides=json.dumps({"1": {"degree": "BSc"}}),
        job_posting_url="https://old.example/job",
        job_posting_description="Old posting",
        included_languages=json.dumps([{"id": 1, "proficiency_level": "C1"}]),
        id=app_id,
    )
    kw_ids = [db.add_keyword(n) for n in ("python", "sql", "rust")]
    db.execute(
        "UPDATE job_application SET keyword_list=? WHERE id=?",
        (json.dumps(kw_ids), app_id),
    )
    db.set_bullet_override(app_id, bullet_id, "Built *many* things")
    return app_id, profile_id, bullet_id


def _clone(db: Database, src_id: int, profile_id: int) -> int:
    return db.clone_application(
        source_id=src_id,
        company_name="NewCo",
        position_name="Staff Dev",
        profile_id=profile_id,
        keyword_ids_json="[2, 5]",
        job_posting_url="https://new.example/job",
        status_id=_statuses(db)["to-apply"],
    )


# ── tests ────────────────────────────────────────────────────────────────


def test_clone_copies_resume_state():
    db = _db()
    src_id, profile_id, _ = _source(db)
    new_id = _clone(db, src_id, profile_id)
    src, new = db.get_application(src_id), db.get_application(new_id)
    assert new_id != src_id
    for col in COPIED_COLUMNS:
        assert new[col] == src[col], f"{col}: {new[col]!r} != {src[col]!r}"
        assert src[col] is not None, f"fixture left {col} unset"


def test_clone_resets_job_specific_fields():
    db = _db()
    src_id, profile_id, _ = _source(db)
    new = db.get_application(_clone(db, src_id, profile_id))
    assert new["company_name"] == "NewCo"
    assert new["position_name"] == "Staff Dev"
    assert new["job_posting_url"] == "https://new.example/job"
    assert new["job_posting_description"] is None
    assert new["resume_pdf_path"] is None
    assert new["status"] == "to-apply"
    assert new["extra_keywords"] == "[2, 5]"
    assert new["keyword_list"] == "[2, 5]"
    assert new["date_created"] == new["date_applied"] == new["date_last_updated"]


def test_clone_copies_bullet_overrides_not_referrals():
    db = _db()
    src_id, profile_id, bullet_id = _source(db)
    db.add_application_referral(src_id, name="Jo")
    new_id = _clone(db, src_id, profile_id)
    assert db.get_bullet_overrides(new_id) == {bullet_id: "Built *many* things"}
    assert db.get_application_referrals(new_id) == []


def test_source_unchanged_and_clone_independent():
    db = _db()
    src_id, profile_id, bullet_id = _source(db)
    before = db.get_application(src_id)
    new_id = _clone(db, src_id, profile_id)
    assert db.get_application(src_id) == before
    db.delete_application(src_id)
    assert db.get_application(new_id) is not None
    assert db.get_bullet_overrides(new_id) == {bullet_id: "Built *many* things"}


def test_clone_missing_source_raises():
    db = _db()
    try:
        _clone(db, 999, db.upsert_profile("P"))
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            print(f"FAIL {t.__name__}: {e}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
