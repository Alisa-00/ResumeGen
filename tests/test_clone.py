"""
tests/test_clone.py
Self-contained tests for Database.clone_application (no pytest / PySide6 required).

Run:  uv run python tests/test_clone.py

A clone copies the source's resume document (origin + main) verbatim and takes
the new job fields; referrals and job-specific fields are not copied.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.database import Database  # noqa: E402
from resume import doc as resume_doc  # noqa: E402


def _db() -> Database:
    db = Database(Path(tempfile.mkdtemp()) / "clone.db")
    db.connect()
    return db


def _statuses(db: Database) -> dict[str, int]:
    return {s["status"]: s["id"] for s in db.get_statuses()}


def _source(db: Database) -> tuple[int, int]:
    """Create a tailored application. Returns (app_id, profile_id)."""
    profile_id = db.upsert_profile("Backend", "Builds backends.")
    exp_id = db.upsert_work_experience("Acme", "Dev", "", "", "", False, "2020-01", None)
    db.upsert_bullet_point(exp_id, "Built things")
    kw_ids = [db.add_keyword(n) for n in ("python", "sql", "rust")]
    db.set_profile_keywords(profile_id, kw_ids[:2])
    doc = resume_doc.build(db, profile_id, [kw_ids[2]])
    experience = resume_doc.find_section(doc["main"], "experience")
    experience["items"][0]["bullets"][0]["text"] = "Built *many* things"
    resume_doc.find_section(doc["main"], "summary")["data"]["text"] = "Tailored summary"
    app_id = db.create_application(
        profile_id=profile_id,
        status_id=_statuses(db)["interview"],
        position_name="Senior Dev",
        company_name="OldCo",
        resume_doc=resume_doc.dumps(doc),
        date_applied="2026-01-01",
        job_posting_url="https://old.example/job",
        job_posting_description="Old posting",
    )
    db.set_resume_pdf_path(app_id, "/tmp/old.pdf")
    return app_id, profile_id


def _clone(db: Database, src_id: int, profile_id: int, resume_doc_json: str | None = None) -> int:
    return db.clone_application(
        source_id=src_id,
        company_name="NewCo",
        position_name="Staff Dev",
        profile_id=profile_id,
        job_posting_url="https://new.example/job",
        status_id=_statuses(db)["to-apply"],
        resume_doc=resume_doc_json,
    )


# ── tests ────────────────────────────────────────────────────────────────


def test_clone_copies_resume_doc_verbatim():
    db = _db()
    src_id, profile_id = _source(db)
    new_id = _clone(db, src_id, profile_id)
    src, new = db.get_application(src_id), db.get_application(new_id)
    assert new_id != src_id
    assert new["resume_doc"] == src["resume_doc"]
    doc = resume_doc.load(new["resume_doc"])
    assert doc["origin"] == json.loads(src["resume_doc"])["origin"]
    bullets = resume_doc.find_section(doc["main"], "experience")["items"][0]["bullets"]
    assert bullets[0]["text"] == "Built *many* things"


def test_clone_resets_job_specific_fields():
    db = _db()
    src_id, profile_id = _source(db)
    new = db.get_application(_clone(db, src_id, profile_id))
    assert new["company_name"] == "NewCo"
    assert new["position_name"] == "Staff Dev"
    assert new["job_posting_url"] == "https://new.example/job"
    assert new["job_posting_description"] is None
    assert new["resume_pdf_path"] is None
    assert new["status"] == "to-apply"
    assert new["date_created"] == new["date_applied"] == new["date_last_updated"]


def test_clone_with_replacement_doc():
    db = _db()
    src_id, profile_id = _source(db)
    doc = resume_doc.load(db.get_application(src_id)["resume_doc"])
    resume_doc.set_keywords(doc, [1], db.get_keywords())
    new_id = _clone(db, src_id, profile_id, resume_doc.dumps(doc))
    assert resume_doc.keyword_ids(resume_doc.load(db.get_application(new_id)["resume_doc"])) == [1]
    assert resume_doc.keyword_ids(resume_doc.load(db.get_application(src_id)["resume_doc"])) != [1]


def test_clone_does_not_copy_referrals():
    db = _db()
    src_id, profile_id = _source(db)
    db.add_application_referral(src_id, name="Jo")
    new_id = _clone(db, src_id, profile_id)
    assert db.get_application_referrals(new_id) == []


def test_source_unchanged_and_clone_independent():
    db = _db()
    src_id, profile_id = _source(db)
    before = db.get_application(src_id)
    new_id = _clone(db, src_id, profile_id)
    assert db.get_application(src_id) == before
    doc = resume_doc.load(db.get_application(new_id)["resume_doc"])
    resume_doc.find_section(doc["main"], "summary")["data"]["text"] = "Changed in the clone"
    db.save_resume_doc(new_id, resume_doc.dumps(doc))
    assert db.get_application(src_id)["resume_doc"] == before["resume_doc"]
    db.delete_application(src_id)
    assert db.get_application(new_id) is not None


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
