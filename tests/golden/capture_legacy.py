"""
tests/golden/capture_legacy.py
Records the golden view models used by tests/test_resume_doc_parity.py.

It drives the PRE-1.0 editor and generator (StepPreview._get_state ->
resume.generator._assemble -> context_to_typst_data), so it only runs on the
pre-1.0 code. Check that out first (any commit up to c050ee4), for example:

    git worktree add /tmp/rg-legacy c050ee4
    cp tests/legacy_fixture.py tests/golden/capture_legacy.py /tmp/rg-legacy/tests/...
    QT_QPA_PLATFORM=offscreen uv run python tests/golden/capture_legacy.py

The goldens are what the old editor rendered for:
  new-<size>        a new application on the perf fixture (no overrides)
  legacy-<name>     each application in tests/legacy_fixture.py, reopened
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402
from resume.generator import _assemble  # noqa: E402

from db.database import Database  # noqa: E402
from pdf.typst_engine import context_to_typst_data  # noqa: E402
from tests.legacy_fixture import insert_legacy_apps, make_legacy_db  # noqa: E402
from tools.perf_fixtures import SIZES, build_fixture  # noqa: E402
from ui.wizard.step_preview import StepPreview  # noqa: E402

GOLDEN = Path(__file__).resolve().parent
_app = QApplication.instance() or QApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-golden-"))


def normalize(view: dict) -> dict:
    """Drop the machine-dependent font fallbacks (installed fonts vary)."""
    out = json.loads(json.dumps(view))
    out["style"]["fonts"] = out["style"]["fonts"][:1]
    return out


def _editor_view(db: Database, db_path: Path, job: dict, app_id: int | None) -> dict:
    step = StepPreview(db, db_path, job, app_id)
    s = step._get_state()
    step.deleteLater()
    ctx = _assemble(
        db, job["profile_id"],
        explicit_keyword_ids=s["keyword_ids"],
        section_order_override=s["section_order"],
        sections_enabled_override=s["sections_enabled"],
        bullet_overrides=s["bullet_overrides"],
        included_bullets_map=s["included_bullets_map"],
        included_experience_ids=s["included_experiences"],
        included_education_ids=s["included_education"],
        included_project_ids=s["included_projects"],
        included_languages=s["included_languages"],
        experience_overrides=s["experience_overrides"],
        education_overrides=s["education_overrides"],
        project_text_overrides=s["project_text_overrides"],
        project_name_overrides=s["project_name_overrides"],
        contact_override=s["contact_override"],
        websites_override=s["websites_override"],
        summary_text_override=s["summary_text_override"],
    )
    return normalize(context_to_typst_data(ctx))


def _write(name: str, view: dict) -> None:
    path = GOLDEN / f"{name}.json"
    path.write_text(json.dumps(view, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"wrote {path.relative_to(ROOT)}")


def capture_new(size: str) -> None:
    fx = build_fixture(_tmp / f"new-{size}.db", size)
    db = Database(fx.db_path)
    db.connect()
    try:
        # Step 1 pre-fills the profile's keywords (by name) as the extras.
        extra = [k["id"] for k in db.get_profile_keywords(fx.profile_id)]
        job = {"profile_id": fx.profile_id, "position_name": "P", "company_name": "C",
               "extra_kw_ids": extra}
        _write(f"new-{size}", _editor_view(db, fx.db_path, job, None))
    finally:
        db.close()


def capture_legacy() -> None:
    fx = build_fixture(_tmp / "legacy.db", "typical")
    make_legacy_db(fx.db_path)
    ids = insert_legacy_apps(fx.db_path, fx.profile_id)
    db = Database(fx.db_path)
    db.connect()
    try:
        for name, app_id in ids.items():
            app = db.get_application(app_id)
            job = {"profile_id": app["profile_id"], "position_name": app["position_name"],
                   "company_name": app["company_name"],
                   "extra_kw_ids": json.loads(app.get("extra_keywords") or "[]")}
            _write(f"legacy-{name}", _editor_view(db, fx.db_path, job, app_id))
    finally:
        db.close()


if __name__ == "__main__":
    for size in SIZES:
        capture_new(size)
    capture_legacy()
