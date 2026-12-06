"""
tests/test_entry_points.py
The three wizard entry points end in a rendered preview and a saved
resume_doc (PySide6, offscreen; no pytest).

Run:  uv run python tests/test_entry_points.py

  A  new application from step 1
  B  reopen it, and reopen migrated pre-1.0 applications (one with no profile);
     opening reads no library data
  C  clone: the copy's document equals the source's; editing it leaves the
     source alone
Plus the editor's item controls (↺ reset, ⤴ save to library), Refresh from
library, and section enable / reorder written into the document.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from db.database import Database  # noqa: E402
from resume import doc as resume_doc  # noqa: E402
from resume.render import view_model  # noqa: E402
from tests.legacy_fixture import insert_legacy_apps, make_legacy_db  # noqa: E402
from tools.perf_fixtures import build_fixture  # noqa: E402
from ui.wizard import step_preview as step_preview_mod  # noqa: E402
from ui.wizard.sections.experience import BulletItem  # noqa: E402
from ui.wizard.step_preview import StepPreview  # noqa: E402
from ui.wizard.wizard import WizardWidget  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-entry-"))
_count = 0

LIBRARY_GETTERS = (
    "get_contact", "get_contact_websites", "get_work_experiences", "get_bullet_points",
    "get_education", "get_languages", "get_projects", "get_profiles", "get_keywords",
    "get_profile_keywords", "get_settings", "get_profile_settings", "get_templates",
)


# ── helpers ───────────────────────────────────────────────────────────


def _spin(done, timeout_ms: int = 15_000) -> bool:
    """Run a real event loop (releases the GIL for the render worker)."""
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(5)
    poll.timeout.connect(lambda: done() and loop.quit())
    QTimer.singleShot(timeout_ms, loop.quit)
    poll.start()
    if not done():
        loop.exec()
    poll.stop()
    return done()


def _fixture() -> tuple[Database, int]:
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"entry-{_count}.db", "typical")
    db = Database(fx.db_path)
    db.connect()
    return db, fx.profile_id


def _step2(wizard: WizardWidget) -> StepPreview:
    assert wizard._stack.currentIndex() == 1, "wizard did not reach step 2"
    return wizard._stack.widget(1)


def _rendered(step: StepPreview) -> None:
    def idle() -> bool:
        return step._pdf_bytes is not None and step.render_loop.idle()
    assert _spin(idle), f"no rendered preview (status: {step._status_lbl.text()})"
    assert "Error" not in step._status_lbl.text(), step._status_lbl.text()


def _settle_and_save(step: StepPreview) -> None:
    _rendered(step)
    step._flush_pending_save()


def _stored(db: Database, app_id: int) -> dict:
    return json.loads(db.get_application(app_id)["resume_doc"])


def _create_via_step1(db: Database, profile_id: int) -> tuple[WizardWidget, int]:
    wizard = WizardWidget(db, db.db_path)
    step1 = wizard._step1
    step1.f_company.setText("Acme")
    step1.f_position.setText("Engineer")
    step1.f_url.setText("https://acme.example/job")
    step1.f_profile.setCurrentIndex(step1.f_profile.findData(profile_id))
    step1._referrals.append({"name": "Jo", "email": "jo@example.com"})
    step1._on_next()
    step = _step2(wizard)
    _settle_and_save(step)
    return wizard, step.application_id


class _NoLibrary:
    """Make every library getter fail while active."""

    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        for name in LIBRARY_GETTERS:
            setattr(self.db, name, self._fail(name))

    def __exit__(self, *_exc):
        for name in LIBRARY_GETTERS:
            delattr(self.db, name)

    @staticmethod
    def _fail(name: str):
        def fail(*_args, **_kwargs):
            raise AssertionError(f"library read on open: {name}")
        return fail


# ── A / B / C ─────────────────────────────────────────────────────────


def test_a_new_application() -> None:
    db, profile_id = _fixture()
    wizard, app_id = _create_via_step1(db, profile_id)
    app = db.get_application(app_id)
    assert app["company_name"] == "Acme" and app["profile_id"] == profile_id
    assert app["job_posting_url"] == "https://acme.example/job"
    assert app["status"] == "to-apply"
    doc = resume_doc.load(app["resume_doc"])
    assert doc["origin"]["profile_id"] == profile_id
    assert [s["kind"] for s in doc["main"]["sections"]][:3] == ["contact", "summary", "experience"]
    assert len(resume_doc.keyword_ids(doc)) == 12, "profile keywords pre-filled in step 1"
    assert [r["name"] for r in db.get_application_referrals(app_id)] == ["Jo"]
    wizard.deleteLater()


def test_b_reopen_reads_no_library() -> None:
    db, profile_id = _fixture()
    wizard, app_id = _create_via_step1(db, profile_id)
    wizard.deleteLater()
    before = db.get_application(app_id)["resume_doc"]
    with _NoLibrary(db):
        reopened = WizardWidget(db, db.db_path, application_id=app_id)
        step = _step2(reopened)
        _settle_and_save(step)
        assert step.application_id == app_id
    assert _stored(db, app_id) == json.loads(before), "reopen + save changed the doc"
    reopened.deleteLater()


def test_b_reopen_migrated_applications() -> None:
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"entry-legacy-{_count}.db", "typical")
    make_legacy_db(fx.db_path)
    ids = insert_legacy_apps(fx.db_path, fx.profile_id)
    db = Database(fx.db_path)
    db.connect()  # migrates
    try:
        assert db.get_application(ids["noprofile"])["profile_id"] is None
        for name, app_id in ids.items():
            with _NoLibrary(db):
                wizard = WizardWidget(db, db.db_path, application_id=app_id)
                step = _step2(wizard)
                _settle_and_save(step)
            doc = _stored(db, app_id)
            assert doc["doc_version"] == 1, name
            wizard.deleteLater()
    finally:
        db.close()


def test_c_clone() -> None:
    db, profile_id = _fixture()
    wizard, src_id = _create_via_step1(db, profile_id)
    step = _step2(wizard)
    step.findChildren(BulletItem)[0].edit.insertPlainText(" Tailored")
    _settle_and_save(step)
    wizard.deleteLater()
    source_before = db.get_application(src_id)["resume_doc"]

    clone = WizardWidget(db, db.db_path, clone_from=src_id)
    step1 = clone._step1
    assert step1.f_profile.currentData() == profile_id, "profile prefilled"
    source_doc = resume_doc.load(source_before)
    assert step1.kw_tagger.selected_ids() == resume_doc.keyword_ids(source_doc)
    step1.f_company.setText("CloneCo")
    step1.f_position.setText("Clone Engineer")
    step1._on_next()
    step = _step2(clone)
    _rendered(step)
    new_id = step.application_id
    assert new_id != src_id
    new = db.get_application(new_id)
    assert (new["company_name"], new["position_name"]) == ("CloneCo", "Clone Engineer")
    new_doc = resume_doc.load(new["resume_doc"])
    assert new_doc["origin"] == source_doc["origin"]
    assert new_doc["main"] == source_doc["main"]

    step.findChildren(BulletItem)[0].edit.insertPlainText(" Only in the clone")
    _settle_and_save(step)
    assert "Only in the clone" in db.get_application(new_id)["resume_doc"]
    assert db.get_application(src_id)["resume_doc"] == source_before, "source changed"
    clone.deleteLater()


# ── editor operations ─────────────────────────────────────────────────


def _new_step(db: Database, profile_id: int) -> StepPreview:
    job = {"profile_id": profile_id, "position_name": "Dev", "company_name": "Ops Co",
           "status_id": db.get_statuses()[0]["id"]}
    step = StepPreview(db, db.db_path, job)
    step.show()
    _settle_and_save(step)
    return step


def test_item_controls_reset_and_promote() -> None:
    db, profile_id = _fixture()
    step = _new_step(db, profile_id)
    item = step.findChildren(BulletItem)[0]
    original = item.node["text"]
    changes = []
    step.library_changed.connect(lambda: changes.append(True))

    assert item.controls.isHidden(), "controls hidden while unmodified"
    for btn in (item.controls.reset_btn, item.controls.promote_btn):
        # painted icons, and a size the app-wide QPushButton padding can't squeeze
        assert not btn.icon().isNull() and not btn.text(), btn.toolTip()
        assert btn.minimumWidth() >= 40 and btn.maximumWidth() >= 40, btn.minimumSize()
    item.edit.insertPlainText(" Reset me")
    assert not item.controls.isHidden()
    item.controls.reset_btn.click()
    assert item.node["text"] == original and item.edit.toPlainText() == original
    assert item.controls.isHidden()
    _settle_and_save(step)
    assert original in db.get_application(step.application_id)["resume_doc"]

    item.edit.setPlainText("Promoted bullet")
    item.controls.promote_btn.click()
    row = db.fetch_one("SELECT text FROM bullet_point WHERE id=?", (item.node["origin_id"],))
    assert row["text"] == "Promoted bullet"
    assert changes == [True], "library_changed emitted"
    assert item.controls.isHidden(), "origin now matches"
    assert "Promoted bullet" in db.get_application(step.application_id)["resume_doc"]
    step.close()


def test_refresh_from_library() -> None:
    db, profile_id = _fixture()
    step = _new_step(db, profile_id)
    items = step.findChildren(BulletItem)
    edited, plain = items[0], items[1]
    edited.edit.setPlainText("My own words")
    _settle_and_save(step)
    db.update_bullet_text(edited.node["origin_id"], "Library rewrite")
    db.update_bullet_text(plain.node["origin_id"], "Library update")
    job_id = step.doc["main"]["sections"][2]["items"][0]["origin_id"]
    new_bullet = db.upsert_bullet_point(job_id, "Fresh library bullet", 9)

    seen = []

    class FakeDialog:
        def __init__(self, conflicts, parent=None):
            seen.extend(c.node["text"] for c in conflicts)

        def exec(self):
            return step_preview_mod.QDialog.DialogCode.Accepted

        def keep_mine(self):
            return {0}

    real = step_preview_mod.RefreshDialog
    step_preview_mod.RefreshDialog = FakeDialog
    try:
        step._refresh_from_library()
    finally:
        step_preview_mod.RefreshDialog = real
    _settle_and_save(step)
    assert seen == ["My own words"], seen
    bullets = step.doc["main"]["sections"][2]["items"][0]["bullets"]
    assert [b["text"] for b in bullets][:2] == ["My own words", "Library update"]
    pool = step.doc["origin"]["experience"][0]["bullets"]
    assert any(b["origin_id"] == new_bullet for b in pool)
    assert "Fresh library bullet" not in json.dumps(step.doc["main"])
    rebuilt = step.findChildren(BulletItem)
    assert not rebuilt[0].controls.isHidden(), "kept edit still differs from library"
    step.close()


def test_sections_enable_and_reorder() -> None:
    db, profile_id = _fixture()
    step = _new_step(db, profile_id)
    rows = step._section_list.rows()
    projects = next(r for r in rows if r.key == "projects")
    projects.checkbox.setChecked(False)
    step._section_list._move(rows[1], +1)  # summary below experience
    _settle_and_save(step)
    doc = _stored(db, step.application_id)
    kinds = [s["kind"] for s in doc["main"]["sections"]]
    assert kinds[:3] == ["contact", "experience", "summary"], kinds
    assert next(s for s in doc["main"]["sections"] if s["kind"] == "projects")["enabled"] is False
    assert next(s for s in doc["main"]["sections"] if s["kind"] == "projects")["items"], \
        "disabled sections keep their content"
    step.close()


def _language_names(nodes: list[dict]) -> list[str]:
    return [n["name"] for n in nodes]


def test_language_order_per_resume() -> None:
    """▲▼ in a resume's Languages section reorders that resume only: the PDF
    follows, the order survives reopening, the library default is untouched."""
    db, profile_id = _fixture()
    library = _language_names(db.get_languages())
    step = _new_step(db, profile_id)
    rows = step._section_list.get_content("languages")._list.item_widgets()
    assert _language_names([r.node for r in rows]) == library, "starts in library order"
    rows[0].moved_down.emit(rows[0])
    _settle_and_save(step)

    expected = [library[1], library[0], *library[2:]]
    main = _stored(db, step.application_id)["main"]
    section = next(s for s in main["sections"] if s["kind"] == "languages")
    assert _language_names(section["items"]) == expected, section["items"]
    assert _language_names(view_model(main)["languages"]) == expected
    assert _language_names(db.get_languages()) == library, "library default untouched"
    app_id = step.application_id
    step.close()

    wizard = WizardWidget(db, db.db_path, application_id=app_id)
    rows = _step2(wizard)._section_list.get_content("languages")._list.item_widgets()
    assert _language_names([r.node for r in rows]) == expected
    wizard.close()


def test_library_language_order_is_the_default() -> None:
    """▲▼ in the Languages view saves the default order right away (no Save
    All), and new resumes start with it. A row added with Save All can be
    moved and saved again without creating a duplicate."""
    from ui.views import languages as languages_view

    db, profile_id = _fixture()
    before = _language_names(db.get_languages())
    view = languages_view.LanguagesView(db)
    view._rows[-1].moved_up.emit(view._rows[-1])
    moved = [*before[:-2], before[-1], before[-2]]
    assert _language_names(db.get_languages()) == moved
    doc = resume_doc.build(db, profile_id, [])
    section = next(s for s in doc["main"]["sections"] if s["kind"] == "languages")
    assert _language_names(section["items"]) == moved

    real_info = languages_view.QMessageBox.information
    languages_view.QMessageBox.information = lambda *a, **k: None
    try:
        view._add_row()
        view._rows[-1].f_name.setText("Italian")
        view._save_all()
        view._rows[-1].moved_up.emit(view._rows[-1])
        view._save_all()
    finally:
        languages_view.QMessageBox.information = real_info
    names = _language_names(db.get_languages())
    assert names == [*moved[:-1], "Italian", moved[-1]], names
    view.close()


# ── ATS bar and panel ─────────────────────────────────────────────────


def _checked(step: StepPreview) -> None:
    _rendered(step)
    assert _spin(lambda: not step.render_loop.checking()), "no ATS report"


def test_ats_bar_email_and_show() -> None:
    from ui.wizard.sections.contact import ContactEditor

    db, profile_id = _fixture()
    step = _new_step(db, profile_id)
    _checked(step)
    assert step.ats_bar.state() in ("pass", "warn"), step.ats_bar.text()
    email = step.findChildren(ContactEditor)[0]._fields["email"]

    email.setText("")
    _checked(step)
    assert step.ats_bar.state() == "fail", step.ats_bar.text()
    assert "Email missing" in step.ats_bar.text()
    rows = [r for r in step.ats_panel.rows() if r.finding.rule_id == "contact-email"]
    assert rows and not rows[0].show_btn.isHidden() and rows[0].tag.text() == "Resume"

    contact = next(r for r in step._section_list.rows() if r.key == "contact")
    assert not contact.is_expanded()
    step._frame.show_panel(True)
    rows[0].show_btn.click()
    assert contact.is_expanded(), "Show expands Contact"
    assert email.hasFocus() or step.focusWidget() is email

    email.setText("alex@example.com")
    _checked(step)
    assert step.ats_bar.state() in ("pass", "warn"), step.ats_bar.text()
    assert not [r for r in step.ats_panel.rows() if r.finding.severity == "fail"]
    step.close()


def test_ats_show_expands_bullet_and_its_job() -> None:
    from ats import Location
    from ui.wizard.sections.experience import ExperienceItem

    db, profile_id = _fixture()
    step = _new_step(db, profile_id)
    job_widget = step.findChildren(ExperienceItem)[1]
    bullet = job_widget.node["bullets"][0]
    assert job_widget._body.isHidden()
    step.show_location(Location("experience", bullet["uid"], "text"))
    experience = next(r for r in step._section_list.rows() if r.key == "experience")
    assert experience.is_expanded() and not job_widget._body.isHidden()
    item = next(b for b in step.findChildren(BulletItem) if b.node is bullet)
    assert step.focusWidget() is item.edit
    step.close()


# ── template picker ───────────────────────────────────────────────────


def test_template_picker() -> None:
    db, profile_id = _fixture()
    default_id = db.get_settings()["default_template_id"]
    picked = db.upsert_template("Journey", "Noto Sans", 7, 8, 8, 8, 8, 2, 5,
                                layout={"heading_labels": {"experience": "My Journey"}})
    step = _new_step(db, profile_id)
    picker = step._template_picker
    assert picker.count() == 1 and picker.itemData(0) == default_id, "listed before opening"
    picker.load_choices()
    assert {picker.itemData(i) for i in range(picker.count())} == {default_id, picked}
    first_pdf = step._pdf_bytes

    assert step.pick_template(picked)
    style, origin = step._doc["main"]["style"], step._doc["origin"]["style"]
    assert style["template_id"] == origin["template_id"] == picked
    assert style["layout"] == origin["layout"] == {"heading_labels": {"experience": "My Journey"}}
    assert style["font_size"] == 7 and style["date_format"] == origin["date_format"]
    assert picker.currentText() == "Journey"
    _checked(step)
    assert step._pdf_bytes != first_pdf, "no re-render"
    found = [r for r in step.ats_panel.rows() if r.finding.rule_id == "standard-headings"]
    assert found and found[0].tag.text() == "Template 'Journey'", [r.tag.text() for r in found]
    assert "Template picker" in found[0].hint.text(), "template hint names where to act"
    size = next(r for r in step.ats_panel.rows() if r.finding.rule_id == "font-size")
    size.show_btn.click()
    assert step.focusWidget() is picker, "Show on a template setting focuses the picker"
    step._flush_pending_save()
    app_id = step.application_id
    step.close()

    wizard = WizardWidget(db, db.db_path, application_id=app_id)
    reopened = _step2(wizard)
    _rendered(reopened)
    assert reopened._doc["main"]["style"]["template_id"] == picked, "pick lost on reopen"
    assert reopened._template_picker.currentText() == "Journey"

    db.upsert_template("Journey 2", "Noto Sans", 12, 8, 8, 8, 8, 2, 5, id=picked)
    db.execute("UPDATE resume_template SET font_size=9 WHERE id=?", (default_id,))
    reopened._refresh_from_library()
    style = reopened._doc["main"]["style"]
    assert style["template_id"] == picked and style["font_size"] == 12, \
        "Refresh did not track the picked template"
    assert style["layout"] == {} and reopened._template_picker.currentText() == "Journey 2"
    _rendered(reopened)
    wizard.deleteLater()


def test_template_picker_deleted_template() -> None:
    db, profile_id = _fixture()
    picked = db.upsert_template("Gone soon", "Noto Sans", 10, 8, 8, 8, 8, 2, 5)
    step = _new_step(db, profile_id)
    assert step.pick_template(picked)
    db.delete_template(picked)
    step._template_picker.load_choices()
    assert step._template_picker.currentText() == "Gone soon (deleted)"
    assert step._doc["main"]["style"]["template_id"] == picked, "the resume keeps its style"
    other = db.upsert_template("Other", "Arial", 11, 8, 8, 8, 8, 2, 5)
    db.delete_template(other)
    warned: list[str] = []
    real = QMessageBox.warning
    QMessageBox.warning = staticmethod(lambda _p, title, text, *a, **k: warned.append(text))
    try:
        assert not step.pick_template(other), "a deleted template was picked"
    finally:
        QMessageBox.warning = real
    assert warned and "no longer exists" in warned[0], warned
    assert step._doc["main"]["style"]["template_id"] == picked
    step.close()


# ── applications view ─────────────────────────────────────────────────


def test_details_panel_switching_with_referrals() -> None:
    """Switching cards rebuilds the referral rows. Rows used to be deleted while
    still in the layout, which corrupted the heap (segfault within a few hundred
    switches; every run crashed before the fix)."""
    from ui.views.applications import _DetailsPanel

    db, profile_id = _fixture()
    ids = [db.create_application(profile_id=profile_id, status_id=1, position_name="P",
                                 company_name=name, resume_doc='{"doc_version": 1}')
           for name in "AB"]
    for n in range(3):
        db.add_application_referral(application_id=ids[0], name=f"R{n}", email="r@x.y")
    apps = [db.get_application(i) for i in ids]
    panel = _DetailsPanel(db)
    panel.show()
    for i in range(300):
        panel.set_application(apps[i % 2])
        _spin(lambda: False, timeout_ms=2)
    panel.set_application(apps[0])
    layout = panel.layout()
    rows = [w for w, _ in panel._referral_labels]
    assert len(rows) == 3
    positions = [layout.indexOf(w) for w in rows]
    assert positions == sorted(positions) and positions[-1] + 1 == layout.indexOf(
        panel._add_ref_btn), "rows sit just above + Add"
    panel.clear()
    assert panel._referral_labels == [] and all(layout.indexOf(w) == -1 for w in rows)
    panel.close()


# ── runner ────────────────────────────────────────────────────────────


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
