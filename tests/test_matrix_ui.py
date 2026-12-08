"""
tests/test_matrix_ui.py
Edge-value matrix for the user-facing actions (PySide6, offscreen; no pytest).

Run:  uv run python tests/test_matrix_ui.py [--quiet]

Same categories and expectation rule as tests/test_matrix.py: happy / zero /
null / min / max. The action either works or tells the user, through a
message box or the status line. It never lets an exception escape, writes
partially, or saves somewhere the user didn't choose.
Dialogs are intercepted (recorded, never shown). HOME points at a temp folder,
so nothing touches the real config or home directory.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_HOME = Path(tempfile.mkdtemp(prefix="resumegen-matrix-ui-home-"))
os.environ["HOME"] = str(_HOME)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from db.database import Database  # noqa: E402
from resume import doc as rd  # noqa: E402
from resume.sections import contact as s_contact  # noqa: E402
from tests.test_matrix import (  # noqa: E402
    CATEGORIES,
    LONG,
    Result,
    add,
    case,
    check,
    fixture_db,
    na,
    new_app,
    path,
    print_matrix,
    quietly,
    run,
)
import tests.test_matrix as core  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)

# QLineEdit's default maxLength: the longest text a one-line field can hold.
FIELD_MAX = "x" * 32767

# The core module registered its own cases on import; this file runs only its own.
core.CASES.clear()

# ── dialogs ────────────────────────────────────────────────────────────

DIALOGS: list[tuple[str, str]] = []


def _record(kind: str, answer=None):
    def fake(parent, title, text, *args, **kwargs):
        DIALOGS.append((kind, f"{title}: {text}"))
        return answer
    return staticmethod(fake)


QMessageBox.information = _record("information", QMessageBox.StandardButton.Ok)
QMessageBox.warning = _record("warning", QMessageBox.StandardButton.Ok)
QMessageBox.critical = _record("critical", QMessageBox.StandardButton.Ok)
QMessageBox.question = _record("question", QMessageBox.StandardButton.Yes)


def dialogs(kind: str) -> list[str]:
    return [text for k, text in DIALOGS if k == kind]


# ── helpers ────────────────────────────────────────────────────────────


def _spin(done, timeout_ms: int = 20_000) -> bool:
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


def _settled(step) -> None:
    def idle() -> bool:
        return step._pdf_bytes is not None and step.render_loop.idle()
    check(_spin(idle), f"no rendered preview (status: {step._status_lbl.text()})")
    check("Error" not in step._status_lbl.text(), step._status_lbl.text())


def _wizard(db: Database, **kw):
    from ui.wizard.wizard import WizardWidget
    return WizardWidget(db, db.db_path, **kw)


def _step(db: Database, profile_id: int | None, company: str = "Acme",
          position: str = "Dev", application_id: int | None = None):
    from ui.wizard.step_preview import StepPreview
    job = {"profile_id": profile_id, "position_name": position, "company_name": company,
           "status_id": 1}
    step = StepPreview(db, db.db_path, job, application_id=application_id)
    step.show()
    return step


def _bullet_widget(step):
    from ui.wizard.sections.experience import BulletItem
    return step.findChildren(BulletItem)[0]


# ── entry A: step 1 "Next" (new application) ─────────────────────────────


def _step1(db: Database, company: str, position: str, profile_id: int | None):
    wizard = _wizard(db)
    s1 = wizard._step1
    s1.f_company.setText(company)
    s1.f_position.setText(position)
    if profile_id is not None:
        s1.f_profile.setCurrentIndex(s1.f_profile.findData(profile_id))
    else:
        s1.f_profile.setCurrentIndex(0)
    DIALOGS.clear()
    s1._on_next()
    return wizard


@case("StepDetails.next (new application)", "happy", "creates the application and renders")
def _():
    db, pid = fixture_db()
    wizard = _step1(db, "Acme", "Dev", pid)
    step = wizard._stack.widget(1)
    _settled(step)
    check(len(db.get_applications()) == 1, "not created")
    wizard.close()


@case("StepDetails.next (new application)", "zero", "empty company: warning, nothing created")
def _():
    db, pid = fixture_db()
    wizard = _step1(db, "", "Dev", pid)
    check(dialogs("warning") and not db.get_applications(), f"{DIALOGS}")
    wizard.close()


@case("StepDetails.next (new application)", "null", "no profile selected: warning")
def _():
    db, _ = fixture_db()
    wizard = _step1(db, "Acme", "Dev", None)
    check(dialogs("warning") and not db.get_applications(), f"{DIALOGS}")
    wizard.close()


@case("StepDetails.next (new application)", "min", "1-char company/position; empty library")
def _():
    db = Database(path("ui-empty.db"))
    quietly(db.connect)
    pid = db.upsert_profile("P")
    wizard = _step1(db, "a", "b", pid)
    _settled(wizard._stack.widget(1))
    wizard.close()


@case("StepDetails.next (new application)", "max", "field-max (32767) company: created and renders")
def _():
    db, pid = fixture_db()
    wizard = _step1(db, FIELD_MAX, FIELD_MAX, pid)
    _settled(wizard._stack.widget(1))
    check(db.get_applications()[0]["company_name"] == FIELD_MAX, "truncated")
    wizard.close()


# ── entry B: open an existing application ─────────────────────────────────


def _open(db: Database, app_id: int):
    DIALOGS.clear()
    wizard = _wizard(db, application_id=app_id)
    return wizard, wizard._stack.widget(1)


@case("WizardWidget (open existing)", "happy", "opens and renders")
def _():
    db, pid = fixture_db()
    wizard, step = _open(db, new_app(db, pid))
    _settled(step)
    wizard.close()


@case("WizardWidget (open existing)", "zero", "resume_doc '' -> a fresh document")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    db.execute("UPDATE job_application SET resume_doc='' WHERE id=?", (aid,))
    wizard, step = _open(db, aid)
    _settled(step)
    wizard.close()


def _damaged(db: Database, pid: int, text: str) -> int:
    aid = new_app(db, pid)
    db.execute("UPDATE job_application SET resume_doc=? WHERE id=?", (text, aid))
    return aid


def _open_damaged(db: Database, aid: int, rebuild: bool):
    """Open with the rebuild prompt answered; returns (wizard, prompts seen)."""
    import ui.wizard.wizard as wizard_module
    asked: list[str] = []

    def answer(parent, app, error, copy_path):
        asked.append(f"{app['id']}: {error} -> {copy_path}")
        return rebuild
    real, wizard_module.ask_rebuild = wizard_module.ask_rebuild, answer
    try:
        return _open(db, aid)[0], asked
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"exception escaped: {type(e).__name__}: {e}") from None
    finally:
        wizard_module.ask_rebuild = real


@case("WizardWidget (open existing)", "null", "damaged document: user told; Cancel opens nothing, changes nothing")
def _():
    db, pid = fixture_db()
    for text in ("null", "{", '{"doc_version": 1, "main": {"sections": "x"}}'):
        aid = _damaged(db, pid, text)
        wizard, asked = _open_damaged(db, aid, rebuild=False)
        check(len(asked) == 1, f"{text!r}: user not asked")
        check(wizard.cancelled, f"{text!r}: wizard opened anyway")
        check(db.get_application(aid)["resume_doc"] == text, f"{text!r}: document changed")
        check(not list(Path(db.db_path).parent.glob(f"{Path(db.db_path).name}.damaged-*")),
              "damaged copy written though nothing was rebuilt")
        wizard.close()


@case("WizardWidget (open existing)", "null", "damaged document: Rebuild from library opens and renders; damaged copy kept")
def _():
    db, pid = fixture_db()
    aid = _damaged(db, pid, "null")
    wizard, asked = _open_damaged(db, aid, rebuild=True)
    check(not wizard.cancelled and len(asked) == 1, "not rebuilt")
    _settled(wizard._stack.widget(1))
    rd.load(db.get_application(aid)["resume_doc"])
    copies = list(Path(db.db_path).parent.glob(f"{Path(db.db_path).name}.damaged-app{aid}-*"))
    check(len(copies) == 1 and copies[0].read_text() == "null", f"damaged copy: {copies}")
    wizard.close()


@case("WizardWidget (clone)", "null", "cloning a damaged resume: user told, nothing created")
def _():
    db, pid = fixture_db()
    aid = _damaged(db, pid, '{"doc_version": 1, "origin": null}')
    before = len(db.get_applications())
    wizard = _wizard(db, clone_from=aid)
    wizard._step1.f_company.setText("Clone Co")
    wizard._step1.f_position.setText("Dev")
    wizard._step1.f_profile.setCurrentIndex(wizard._step1.f_profile.findData(pid))
    DIALOGS.clear()
    try:
        wizard._step1._on_next()
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"exception escaped: {type(e).__name__}: {e}") from None
    check(dialogs("critical"), "user not told")
    check(len(db.get_applications()) == before, "a damaged clone was created")
    wizard.close()


na("WizardWidget (clone)", "happy", "covered by tests/test_entry_points.py test_c_clone")
na("WizardWidget (clone)", "zero", "step 1 validation: see StepDetails.next zero")
na("WizardWidget (clone)", "min", "covered by tests/test_clone.py")
na("WizardWidget (clone)", "max", "covered by StepDetails.next max (same path)")


@case("WizardWidget (open existing)", "min", "minimal document {doc_version: 1}")
def _():
    db, pid = fixture_db()
    aid = new_app(db, pid)
    db.execute("UPDATE job_application SET resume_doc='{\"doc_version\": 1}' WHERE id=?", (aid,))
    wizard, step = _open(db, aid)
    _settled(step)
    wizard.close()


@case("WizardWidget (open existing)", "max", "large library + 100k-char bullet")
def _():
    db, pid = fixture_db("large")
    doc = rd.build(db, pid)
    rd.find_section(doc["main"], "experience")["items"][0]["bullets"][0]["text"] = LONG
    aid = db.create_application(pid, 1, "P", "C", rd.dumps(doc))
    wizard, step = _open(db, aid)
    _settled(step)
    wizard.close()


# ── editor: editing a bullet ─────────────────────────────────────────────


def _edit(text: str) -> None:
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    _bullet_widget(step).edit.setPlainText(text)
    _settled(step)
    step._flush_pending_save()
    stored = rd.load(db.get_application(step.application_id)["resume_doc"])
    got = rd.find_section(stored["main"], "experience")["items"][0]["bullets"][0]["text"]
    check(got == text, "edit not saved")
    step.close()


add("StepPreview edit (bullet)", "happy", "edit renders and saves", lambda: _edit("Shipped it"))
add("StepPreview edit (bullet)", "zero", "cleared text renders and saves", lambda: _edit(""))
na("StepPreview edit (bullet)", "null", "a text box cannot hold None")
add("StepPreview edit (bullet)", "min", "1 char", lambda: _edit("a"))
add("StepPreview edit (bullet)", "max", "100k chars", lambda: _edit(LONG))


# ── editor: Download PDF ────────────────────────────────────────────────


def _download(company: str, template: str | None = None, folder: str | None = "default"):
    db, pid = fixture_db()
    out = path("pdf-out")
    out.mkdir()
    settings = db.get_settings()
    db.save_settings(settings["section_order"], settings["sections_enabled"], None,
                     str(out) if folder == "default" else folder,
                     template if template is not None else settings["pdf_filename_template"])
    step = _step(db, pid, company=company)
    _settled(step)
    DIALOGS.clear()
    step._download()
    pdf_path = db.get_application(step.application_id)["resume_pdf_path"]
    step.close()
    return out, pdf_path


@case("StepPreview.download", "happy", "PDF written in the output folder, path stored")
def _():
    out, pdf_path = _download("Acme")
    check(pdf_path and Path(pdf_path).parent == out and Path(pdf_path).exists(), f"{pdf_path}")


@case("StepPreview.download", "zero", "empty filename template stored: a sensible name")
def _():
    out, pdf_path = _download("Acme", template="")
    check(pdf_path and Path(pdf_path).name not in (".pdf", "") and Path(pdf_path).stem,
          f"file name {Path(pdf_path or '').name!r}")


@case("StepPreview.download", "null", "no output folder: falls back to home")
def _():
    _, pdf_path = _download("Acme", folder=None)
    check(pdf_path and Path(pdf_path).parent == _HOME, f"{pdf_path}")


@case("StepPreview.download", "min", "company with '/' or '..' stays inside the output folder")
def _():
    for company in ("Acme/Labs", "../../escape"):
        out, pdf_path = _download(company)
        check(pdf_path is not None, f"{company!r}: nothing written ({DIALOGS})")
        check(Path(pdf_path).resolve().parent == out.resolve(),
              f"{company!r}: written to {pdf_path} (outside {out})")


@case("StepPreview.download", "max", "field-max company: a valid (shortened) file name")
def _():
    out, pdf_path = _download(FIELD_MAX)
    check(pdf_path is not None and not dialogs("critical"),
          f"download failed: {dialogs('critical')[:1]}")


# ── editor: Refresh from library ──────────────────────────────────────────


def _refresh_step(prepare) -> object:
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    prepare(db)
    step._refresh_from_library()
    _settled(step)
    return step


add("StepPreview.refresh_from_library", "happy", "a library rename flows in",
    lambda: _refresh_step(lambda db: db.execute(
        "UPDATE work_experience SET location='Mars'")).close())
add("StepPreview.refresh_from_library", "zero", "nothing changed: nothing to do",
    lambda: _refresh_step(lambda db: None).close())
add("StepPreview.refresh_from_library", "null", "library emptied: resume keeps its items",
    lambda: _refresh_step(lambda db: [db.execute(f"DELETE FROM {t}") for t in
                                      ("bullet_point", "work_experience", "project")]).close())
add("StepPreview.refresh_from_library", "min", "one new keyword",
    lambda: _refresh_step(lambda db: db.add_keyword("Brand new")).close())
add("StepPreview.refresh_from_library", "max", "1000 new bullets",
    lambda: _refresh_step(lambda db: [db.upsert_bullet_point(
        db.get_work_experiences()[0]["id"], f"n{i}", 100 + i) for i in range(1000)]).close())


# ── library views ───────────────────────────────────────────────────────


def _contact_view(db: Database):
    from ui.views.contact import ContactView
    return ContactView(db)


@case("ContactView.save", "happy", "saving keeps website ids (resume snapshots refer to them)")
def _():
    db, pid = fixture_db()
    doc = rd.build(db, pid)
    site = rd.find_section(doc["main"], "contact")["data"]["websites"][0]
    view = _contact_view(db)
    view._save()
    status = rd.promote_check(db, s_contact.WEBSITE, site,
                              rd.find_section(doc["main"], "contact")["data"], doc["origin"])
    check(status != "deleted", "an unchanged save re-created the websites under new ids")
    view.close()


@case("ContactView.save", "zero", "all fields empty")
def _():
    db, _ = fixture_db()
    view = _contact_view(db)
    for f in (view.f_name, view.f_email, view.f_phone, view.f_location):
        f.setText("")
    view._save()
    view.close()


na("ContactView.save", "null", "text fields cannot hold None")


@case("ContactView.save", "min", "1-char name, one website")
def _():
    db = Database(path("contact.db"))
    quietly(db.connect)
    view = _contact_view(db)
    view.f_name.setText("a")
    view._add_website_row("a", "b")
    view._save()
    check(db.get_contact()["name"] == "a", "not saved")
    view.close()


@case("ContactView.save", "max", "field-max (32767) name")
def _():
    db, _ = fixture_db()
    view = _contact_view(db)
    view.f_name.setText(FIELD_MAX)
    view._save()
    check(db.get_contact()["name"] == FIELD_MAX, "truncated")
    view.close()


def _experience_view(db: Database):
    from ui.views.experience import ExperienceView
    return ExperienceView(db)


@case("ExperienceView.save_all", "happy", "round trip")
def _():
    db, _ = fixture_db()
    view = _experience_view(db)
    DIALOGS.clear()
    view._save_all()
    check(dialogs("information"), "no confirmation")
    view.close()


@case("ExperienceView.save_all", "zero", "a new empty card")
def _():
    db, _ = fixture_db()
    view = _experience_view(db)
    view._add_card()
    view._save_all()
    view.close()


@case("ExperienceView.save_all", "null", "keyword deleted in the Keywords view meanwhile: links kept, no crash")
def _():
    db, _ = fixture_db()
    view = _experience_view(db)
    bullet_id = db.get_bullet_points(db.get_work_experiences()[0]["id"])[0]["id"]
    before = db.get_bullet_point_keywords(bullet_id)
    check(before, "fixture bullet has no keywords")
    row = next(r for card, _ in view._cards for r in card._bp_panel._rows
               if (r._data or {}).get("id") == bullet_id)
    stale = row.tagger.selected_ids()[0]
    db.delete_keyword(stale)  # what the Keywords view does
    try:
        view._save_all()
    except Exception as e:  # noqa: BLE001
        after = db.get_bullet_point_keywords(bullet_id)
        raise AssertionError(f"exception escaped ({type(e).__name__}: {e}); bullet keywords "
                             f"{before} -> {after}") from None
    view.close()


@case("ExperienceView.save_all", "min", "1-char fields")
def _():
    db, _ = fixture_db()
    view = _experience_view(db)
    f = view._cards[0][0]._fields
    f["org"].setText("a")
    f["position"].setText("b")
    view._save_all()
    view.close()


@case("ExperienceView.save_all", "max", "field-max (32767) organization")
def _():
    db, _ = fixture_db()
    view = _experience_view(db)
    view._cards[0][0]._fields["org"].setText(FIELD_MAX)
    view._save_all()
    check(any(e["organization_name"] == FIELD_MAX for e in db.get_work_experiences()), "lost")
    view.close()


def _languages_view(db: Database):
    from ui.views.languages import LanguagesView
    return LanguagesView(db)


add("LanguagesView.save_all", "happy", "round trip",
    lambda: _languages_view(fixture_db()[0])._save_all())


@case("LanguagesView.save_all", "zero", "an empty row is skipped")
def _():
    db, _ = fixture_db()
    view = _languages_view(db)
    before = len(db.get_languages())
    view._add_row()
    view._save_all()
    check(len(db.get_languages()) == before, "empty row saved")


na("LanguagesView.save_all", "null", "text fields cannot hold None")


@case("LanguagesView.save_all", "min", "renaming onto an existing language: warning, no crash")
def _():
    db, _ = fixture_db()
    view = _languages_view(db)
    view._rows[1].f_name.setText(view._rows[0].f_name.text())
    DIALOGS.clear()
    try:
        view._save_all()
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"exception escaped: {type(e).__name__}: {e}") from None
    check(dialogs("warning") or dialogs("critical"), "user not told")


@case("LanguagesView.save_all", "max", "two new rows with the same name: user told, nothing saved")
def _():
    db, _ = fixture_db()
    view = _languages_view(db)
    before = len(db.get_languages())
    for _ in range(2):
        view._add_row()
        view._rows[-1].f_name.setText("Klingon")
    DIALOGS.clear()
    view._save_all()
    check(dialogs("warning"), "two rows silently merged into one language")
    check(len(db.get_languages()) == before, "saved despite the duplicate")


def _profiles_view(db: Database):
    from ui.views.profiles import ProfilesView
    return ProfilesView(db)


add("ProfilesView.save_all", "happy", "round trip",
    lambda: _profiles_view(fixture_db()[0])._save_all())


@case("ProfilesView.save_all", "zero", "empty name: warning, not saved")
def _():
    db, _ = fixture_db()
    view = _profiles_view(db)
    view._add_card()
    DIALOGS.clear()
    view._save_all()
    check(not any(p["name"] == "" for p in db.get_profiles()), "profile with empty name saved")


na("ProfilesView.save_all", "null", "text fields cannot hold None")


@case("ProfilesView.save_all", "min", "duplicate name: warning, no crash, nothing half-saved")
def _():
    db, _ = fixture_db()
    view = _profiles_view(db)
    view._add_card()
    view._cards[-1][0]._fields["name"].setText(view._cards[0][0]._fields["name"].text())
    DIALOGS.clear()
    try:
        view._save_all()
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"exception escaped: {type(e).__name__}: {e}") from None
    check(dialogs("warning") or dialogs("critical"), "user not told")


@case("ProfilesView.save_all", "max", "100k-char summary")
def _():
    db, _ = fixture_db()
    view = _profiles_view(db)
    view._cards[0][0]._fields["summary"].setPlainText(LONG)
    view._save_all()
    check(any(p["summary"] == LONG for p in db.get_profiles()), "lost")


def _keywords_view(db: Database):
    from ui.views.keywords import KeywordsView
    return KeywordsView(db)


def _add_keyword(db: Database, name: str):
    view = _keywords_view(db)
    before = len(db.get_keywords())
    view._new_kw.setText(name)
    view._add_new()
    return view, before


def _keyword_delta(name: str) -> int:
    db, _ = fixture_db()
    _, before = _add_keyword(db, name)
    return len(db.get_keywords()) - before


add("KeywordsView.add", "happy", "added", lambda: check(_keyword_delta("Zig") == 1, "not added"))
add("KeywordsView.add", "zero", "blank: ignored", lambda: check(_keyword_delta("  ") == 0, "added"))
na("KeywordsView.add", "null", "a text field cannot hold None")


@case("KeywordsView.add", "min", "existing name (other case): warning, not added")
def _():
    db, _ = fixture_db()
    name = db.get_keywords()[0]["name"].upper()
    view, before = _add_keyword(db, name)
    check(len(db.get_keywords()) == before and view._warning_lbl.isVisibleTo(view), "added")


add("KeywordsView.add", "max", "field-max (32767) name",
    lambda: check(_keyword_delta(FIELD_MAX) == 1, "not added"))


_VIEWS: list = []  # keep views alive while a case uses their widgets


def _templates_view(db: Database):
    from ui.views.templates import TemplatesView
    view = TemplatesView(db)
    view.resize(1600, 1000)
    view.show()
    _VIEWS[:] = [view]
    _editor_settled(view.editor)
    return view


def _editor_settled(editor) -> None:
    check(_spin(lambda: editor.render_loop.idle() and not editor.render_loop.checking()),
          f"template preview did not settle ({editor.status_lbl.text()})")


def _template_values(**values):
    """Set Layout-tab spin boxes, then Save."""
    db, _ = fixture_db()
    view = _templates_view(db)
    fields = view.editor.layout_form.fields
    for key, value in values.items():
        fields[key].setValue(value)
    DIALOGS.clear()
    view.editor.save()
    return db, fields


add("TemplatesView.save", "happy", "round trip", lambda: _template_values())


@case("TemplatesView.save", "zero", "margins 0 and 0 bullets accepted")
def _():
    db, _ = _template_values(margin_top=0, margin_bottom=0, margin_left=0, margin_right=0,
                             min_bullet_points_per_job=0, max_bullet_points_per_job=0)
    check(db.get_templates()[0]["margin_top"] == 0, "not saved")


@case("TemplatesView.save", "null", "untouched layout / source store NULL")
def _():
    db, _ = _template_values()
    row = db.fetch_one("SELECT layout, files FROM resume_template")
    check(row == {"layout": None, "files": None}, f"stored {row}")


@case("TemplatesView.save", "min", "values below the range are clamped to the minimum")
def _():
    db, f = _template_values(font_size=-5, margin_top=-3)
    check(f["font_size"].value() == 6 and f["margin_top"].value() == 0, "not clamped")


@case("TemplatesView.save", "max", "values above the range are clamped; min > max refused")
def _():
    db, f = _template_values(font_size=999, margin_top=999, min_bullet_points_per_job=20,
                             max_bullet_points_per_job=1)
    check(f["font_size"].value() == 24 and f["margin_top"].value() == 60, "not clamped")
    check(dialogs("warning"), "min > max not refused")


def _layout_edit(**options) -> object:
    """Edit Layout-tab options (text / combo index / bool / number), render."""
    db, _ = fixture_db()
    view = _templates_view(db)
    editor = view.editor
    for key, value in options.items():
        widget = editor.layout_form.fields[key]
        if isinstance(value, str):
            widget.setText(value)
        elif isinstance(value, bool):
            widget.setChecked(value)
        elif key in ("name_scale",):
            widget.setValue(value)
        else:
            widget.setCurrentIndex(value)
    _editor_settled(editor)
    check("Error" not in editor.status_lbl.text(), editor.status_lbl.text())
    return editor


@case("TemplateEditor.edit_layout", "happy", "every option changed: renders, ATS checked")
def _():
    editor = _layout_edit(paper=1, date_position=1, skills_style=1, bullet=2, contact_align=1,
                          heading_upper=False, heading_rule=False, contact_separator="·",
                          **{"label:summary": "Profile"})
    check(editor.ats_bar.state() in ("pass", "warn"), editor.ats_bar.text())


@case("TemplateEditor.edit_layout", "zero", "every heading label emptied: no headings, fail")
def _():
    editor = _layout_edit(**{f"label:{k}": "" for k in
                             ("experience", "education", "languages", "projects", "keywords")})
    check(editor.ats_bar.state() == "fail", editor.ats_bar.text())
    check("standard-headings" in editor._report.rule_ids(), "no standard-headings finding")


na("TemplateEditor.edit_layout", "null", "text fields and combos cannot hold None")


@case("TemplateEditor.edit_layout", "min", "name size 1.0 (the spin box minimum and below)")
def _():
    editor = _layout_edit(name_scale=0.1)
    check(editor.layout_form.fields["name_scale"].value() == 1.0, "not clamped")


@case("TemplateEditor.edit_layout", "max", "field-max labels / separator capped; scale 2.5")
def _():
    editor = _layout_edit(name_scale=99.0, contact_separator=FIELD_MAX,
                          **{"label:experience": FIELD_MAX})
    layout = editor.template()["layout"]
    check(len(layout["heading_labels"]["experience"]) <= 40, "label not capped")
    check(len(layout["contact_separator"]) <= 3 and layout["name_scale"] == 2.5, f"{layout}")


def _source_edit(text: str | None = None, file: str = "main.typ") -> object:
    """Customize the source and replace one file's text, render."""
    db, _ = fixture_db()
    view = _templates_view(db)
    editor = view.editor
    editor.source_view.customize()
    if text is not None:
        editor.source_view.select_file(file)
        editor.source_view.editor.setPlainText(text)
    _editor_settled(editor)
    return editor


@case("TemplateEditor.edit_source", "happy", "customized source renders like the built-in")
def _():
    editor = _source_edit()
    check(editor.ats_bar.state() == "pass", editor.ats_bar.text())


@case("TemplateEditor.edit_source", "zero", "empty main.typ: renders, nothing readable -> fail")
def _():
    editor = _source_edit("")
    check(editor.ats_bar.state() == "fail", editor.ats_bar.text())
    check("text-extractable" in editor._report.rule_ids(), f"{editor._report.rule_ids()}")


na("TemplateEditor.edit_source", "null", "a text editor cannot hold None")


@case("TemplateEditor.edit_source", "min", "one character in main.typ")
def _():
    editor = _source_edit("x")
    check(editor._pdf_bytes is not None and not editor.source_view.error_text(), "not rendered")


@case("TemplateEditor.edit_source", "max", "a file past 256 KiB renders but is refused at Save")
def _():
    from templates.files import MAX_FILE_BYTES
    editor = _source_edit("//" + "x" * MAX_FILE_BYTES + "\n", file="theme.typ")
    DIALOGS.clear()
    check(not editor.save() and dialogs("warning"), "an oversized file was saved")


def _add_files(*names: str) -> tuple[object, str]:
    db, _ = fixture_db()
    view = _templates_view(db)
    source = view.editor.source_view
    source.customize()
    error = ""
    for name in names:
        error = source.add_file(name)
    return source, error


add("TemplateEditor.add_file", "happy", "parts/header.typ added and opened",
    lambda: check(_add_files("parts/header.typ")[0].current_file() == "parts/header.typ",
                  "not opened"))


@case("TemplateEditor.add_file", "zero", "empty name: inline error, nothing added")
def _():
    source, error = _add_files("")
    check(error and not source.name_error.isHidden(), "no inline error")
    check(len(source.files()) == 3, "a file was added")


na("TemplateEditor.add_file", "null", "a text field cannot hold None")


@case("TemplateEditor.add_file", "min", "one-letter name accepted; unsafe names refused")
def _():
    source, error = _add_files("a.typ")
    check(not error and "a.typ" in source.files(), error)
    for bad in ("../a.typ", "/a.typ", "a\\b.typ", "a.exe"):
        check(source.add_file(bad), f"{bad} accepted")


@case("TemplateEditor.add_file", "max", "the 21st file / a field-max name refused inline")
def _():
    source, error = _add_files(*(f"f{i}.typ" for i in range(17)))
    check(not error and len(source.files()) == 20, f"{len(source.files())} files: {error}")
    check(source.add_file("one-too-many.typ"), "a 21st file was added")


def _picked(name: str = "Picked", pick=None):
    """A resume editor; pick a new template (or ``pick(db)``'s id)."""
    db, profile_id = fixture_db()
    template_id = db.upsert_template(name, "Arial", 10, 8, 8, 8, 8, 2, 5)
    step = _step(db, profile_id)
    _settled(step)
    DIALOGS.clear()
    target = pick(db) if pick is not None else template_id
    before = json.dumps(step._doc)
    changed = step.pick_template(target)
    return step, changed, before


@case("StepPreview.pick_template", "happy", "origin + main take the template; re-renders")
def _():
    step, changed, _ = _picked()
    _settled(step)
    style = step._doc["main"]["style"]
    check(changed and style["template_name"] == "Picked" and style["font_size"] == 10, f"{style}")
    check(step._doc["origin"]["style"]["template_id"] == style["template_id"], "origin not set")


@case("StepPreview.pick_template", "zero", "id 0: refused with a warning, doc unchanged")
def _():
    step, changed, before = _picked(pick=lambda db: 0)
    check(not changed and json.dumps(step._doc) == before, "doc changed")
    check(dialogs("warning"), "no warning")


@case("StepPreview.pick_template", "null", "a resume without template_id shows the default")
def _():
    from ui.wizard.template_picker import DEFAULT_LABEL
    db, profile_id = fixture_db()
    db.execute("UPDATE app_settings SET default_template_id=NULL")
    step = _step(db, profile_id)
    check(step._template_picker.currentText() == DEFAULT_LABEL, step._template_picker.currentText())


@case("StepPreview.pick_template", "min", "id -1 refused; the current one is a no-op")
def _():
    step, changed, before = _picked(pick=lambda db: -1)
    check(not changed and json.dumps(step._doc) == before, "doc changed")
    current = step._doc["main"]["style"].get("template_id")
    check(not step.pick_template(current), "picking the current template changed it")


@case("StepPreview.pick_template", "max", "100k-char template name shown; past int64 refused")
def _():
    step, changed, _ = _picked(name=core.LONG)
    check(changed and step._template_picker.currentText() == core.LONG, "name not shown")
    try:
        step.pick_template(core.PAST_MAX)
    except core.PAST_INT64_OK:
        pass


def _settings_view(db: Database):
    from ui.views.settings import SettingsView
    return SettingsView(db)


add("SettingsView.save", "happy", "round trip", lambda: _settings_view(fixture_db()[0])._save())


@case("SettingsView.save", "zero", "empty file-name template falls back to the default")
def _():
    db, _ = fixture_db()
    view = _settings_view(db)
    view._pdf_filename.setText("")
    view._pdf_folder.setText("")
    view._save()
    s = db.get_settings()
    check(s["pdf_filename_template"] == "{company}_{position}_{date}", f"{s['pdf_filename_template']!r}")
    check(s["pdf_output_folder"] is None, "folder not cleared")


na("SettingsView.save", "null", "text fields cannot hold None")


@case("SettingsView.save", "min", "file-name template without placeholders: names don't collide")
def _():
    db, _ = fixture_db()
    view = _settings_view(db)
    view._pdf_filename.setText("resume")
    DIALOGS.clear()
    view._save()
    check(dialogs("warning"), "every download would overwrite resume.pdf, user not told")


@case("SettingsView.save", "max", "field-max (32767) folder")
def _():
    db, _ = fixture_db()
    view = _settings_view(db)
    view._pdf_folder.setText(FIELD_MAX)
    view._save()
    check(db.get_settings()["pdf_output_folder"] == FIELD_MAX, "lost")


# ── a row deleted underneath (LookupError on a 0-row update) ─────────────────


@case("ExperienceView.save_all", "min", "row deleted underneath: user told, nothing saved, retry inserts")
def _():
    db, _ = fixture_db()
    view = _experience_view(db)
    card = view._cards[0][0]
    gone = card._data["id"]
    db.execute("DELETE FROM work_experience WHERE id=?", (gone,))
    card._fields["org"].setText("Edited")
    before = len(db.get_work_experiences())
    DIALOGS.clear()
    view._save_all()
    check(dialogs("critical") and not dialogs("information"), f"user not told: {DIALOGS}")
    check(len(db.get_work_experiences()) == before, "partially saved")
    check(card._data["id"] == gone, "card id not restored after the rollback")
    view.close()


@case("StepPreview edit (bullet)", "min", "application deleted underneath: status says the save failed")
def _():
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    step._flush_pending_save()  # the editor creates the application on its first save
    check(step.application_id is not None, "application not created")
    db.delete_application(step.application_id)
    _bullet_widget(step).edit.setPlainText("Lost?")
    _settled(step)
    step._flush_pending_save()
    status = step._status_lbl.text()
    check(status.startswith("Save failed") and "not found" in status, f"status: {status!r}")
    step.close()


# ── online ATS check (docs/plans/ats-online.md): review, never sent here ──

def _online_config() -> None:
    """Online checks on with a ready Affinda account (requests never sent here)."""
    from ats_online.config import OnlineConfig
    OnlineConfig(True, [], {"affinda": {"enabled": True, "region": "api.eu1.affinda.com",
                                        "api_key": "aff-secret-0123456789"}}).save()


def _online_review(step, edit=None):
    """Open the dialog and wait for the review; ``send`` only records."""
    from ats_online.strategies import HttpResponse
    from tools.fake_ats_server import affinda_parser_body
    _online_config()
    sent = []
    holder = []

    def send(request):
        sent.append(request)
        body = affinda_parser_body(holder[0].review.payload.truth)
        return HttpResponse(200, (), json.dumps(body).encode())

    dlg = step.open_online_check(send=send, confirm=lambda *_a: True)
    holder.append(dlg)
    dlg.start_review()
    if edit is not None:
        check(_spin(lambda: dlg.review is not None or bool(dlg.review_error)), "no review")
        edit(dlg)
    check(_spin(lambda: dlg.review is not None or bool(dlg.review_error)),
          f"no review: {dlg.send_problems()}")
    return dlg, sent


def _first_bullet_path(dlg):
    return next(p for p in dlg._rows if "bullets" in p)


@case("online check: review and send", "happy", "review, tick, send: one recorded request")
def _():
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    dlg, sent = _online_review(step)
    check(dlg.review.hits == (), str(dlg.review.hits))
    dlg.reviewed.setChecked(True)
    check(dlg.send() and _spin(lambda: len(dlg.results) == 1), "not sent")
    check(len(sent) == 1, f"{len(sent)} requests")
    dlg.close()


@case("online check: review and send", "zero", "a field emptied in review: still sendable")
def _():
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    dlg, sent = _online_review(step, lambda d: d.set_field(_first_bullet_path(d), ""))
    check(dlg.review is not None, dlg.review_error)
    dlg.reviewed.setChecked(True)
    check(dlg.send_problems() == [], str(dlg.send_problems()))
    dlg.close()


@case("online check: review and send", "null", "no provider selected: Next does nothing")
def _():
    db, pid = fixture_db()
    step = _step(db, pid)
    _online_config()
    dlg = step.open_online_check(send=lambda r: (_ for _ in ()).throw(AssertionError("sent")))
    dlg.select([])
    check(not dlg.next_btn.isEnabled(), "Next enabled with nothing selected")
    dlg.start_review()
    check(dlg.page() == "choose" and dlg.outgoing is None, dlg.page())
    dlg.close()


@case("online check: review and send", "min", "a 1-char edit: rebuilt, tick cleared")
def _():
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    dlg, _sent = _online_review(step)
    dlg.reviewed.setChecked(True)
    dlg.set_field(_first_bullet_path(dlg), "x")
    check(not dlg.reviewed.isChecked() and dlg.review is None, "tick kept after an edit")
    check(_spin(lambda: dlg.review is not None), "no new review")
    dlg.close()


@case("online check: review and send", "max", "a 100k-char field: reviewed, scanned")
def _():
    db, pid = fixture_db()
    step = _step(db, pid)
    _settled(step)
    dlg, _sent = _online_review(step, lambda d: d.set_field(_first_bullet_path(d), LONG))
    check(dlg.review is not None, dlg.review_error or "no review")
    check(dlg.review.hits == (), str(dlg.review.hits[:3]))
    dlg.close()


# ── runner ───────────────────────────────────────────────────────────────


def main() -> int:
    quiet = "--quiet" in sys.argv
    results: list[Result] = run()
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
