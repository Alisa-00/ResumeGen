"""
tests/test_resume_doc_parity.py
The resume document renders the same view model the pre-1.0 override pipeline
did (no pytest / PySide6 needed).

Run:  uv run python tests/test_resume_doc_parity.py

Goldens (tests/golden/*.json) were recorded from the pre-1.0 editor and
generator by tests/golden/capture_legacy.py:
  new-<size>       a new application on the perf fixture  -> doc.build()
  legacy-<name>    each 0.1 application in tests/legacy_fixture.py
                   -> the 1.0 migration on Database.connect()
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
from resume.render import view_model  # noqa: E402
from tests.legacy_fixture import LEGACY_APPS, insert_legacy_apps, make_legacy_db  # noqa: E402
from tools.perf_fixtures import SIZES, build_fixture  # noqa: E402

GOLDEN = ROOT / "tests" / "golden"
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-parity-"))


def normalize(view: dict) -> dict:
    """Same normalisation as capture_legacy.py: installed font fallbacks vary.

    ``style.layout`` is dropped: the goldens are pre-1.0 view models, and the
    layout options (1.1) are an additive key whose defaults reproduce the
    pre-1.1 PDF (tests/test_pdf_correctness.py checks the output).
    """
    out = json.loads(json.dumps(view))
    out["style"]["fonts"] = out["style"]["fonts"][:1]
    out["style"].pop("layout", None)
    return out


def _golden(name: str) -> dict:
    return json.loads((GOLDEN / f"{name}.json").read_text())


def _assert_same(name: str, got: dict) -> None:
    want = _golden(name)
    got = normalize(got)
    if got == want:
        return
    diffs = [k for k in sorted(set(want) | set(got)) if want.get(k) != got.get(k)]
    detail = "; ".join(f"{k}: want {want.get(k)!r} got {got.get(k)!r}" for k in diffs)
    raise AssertionError(f"{name} differs in {diffs}: {detail[:1500]}")


# ── tests ────────────────────────────────────────────────────────────────


def test_new_application_matches_golden() -> None:
    for size in SIZES:
        fx = build_fixture(_tmp / f"new-{size}.db", size)
        db = Database(fx.db_path)
        db.connect()
        try:
            extra = [k["id"] for k in db.get_profile_keywords(fx.profile_id)]
            doc = resume_doc.build(db, fx.profile_id, extra)
        finally:
            db.close()
        # through JSON, like a saved and reopened application
        doc = resume_doc.load(resume_doc.dumps(doc))
        _assert_same(f"new-{size}", view_model(doc["main"]))


def test_migrated_legacy_applications_match_golden() -> None:
    fx = build_fixture(_tmp / "legacy.db", "typical")
    make_legacy_db(fx.db_path)
    ids = insert_legacy_apps(fx.db_path, fx.profile_id)
    assert set(ids) == set(LEGACY_APPS)
    db = Database(fx.db_path)
    db.connect()  # runs the 1.0 migration
    try:
        for name, app_id in ids.items():
            app = db.get_application(app_id)
            doc = resume_doc.load(app["resume_doc"])
            _assert_same(f"legacy-{name}", view_model(doc["main"]))
    finally:
        db.close()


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
