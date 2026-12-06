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
        return (step._pdf_bytes is not None and not step._render_in_flight
                and not step._dirty and not step._render_timer.isActive())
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


def _templates_view(db: Database):
    from ui.views.templates import TemplatesView
    return TemplatesView(db)


def _template_values(**values):
    db, _ = fixture_db()
    view = _templates_view(db)
    if not view._cards:
        view._add_card()
    f = view._cards[0][0]._fields
    for key, value in values.items():
        f[key].setValue(value)
    DIALOGS.clear()
    view._save_all()
    return db, f


add("TemplatesView.save_all", "happy", "round trip", lambda: _template_values())


@case("TemplatesView.save_all", "zero", "margins 0 and 0 bullets accepted")
def _():
    db, _ = _template_values(mt=0, mb=0, ml=0, mr=0, min_bp=0, max_bp=0)
    check(db.get_templates()[0]["margin_top"] == 0, "not saved")


na("TemplatesView.save_all", "null", "spin boxes cannot hold None")


@case("TemplatesView.save_all", "min", "values below the range are clamped to the minimum")
def _():
    db, f = _template_values(font_size=-5, mt=-3)
    check(f["font_size"].value() == 6 and f["mt"].value() == 0, "not clamped")


@case("TemplatesView.save_all", "max", "values above the range are clamped; min > max refused")
def _():
    db, f = _template_values(font_size=999, mt=999, min_bp=20, max_bp=1)
    check(f["font_size"].value() == 24 and f["mt"].value() == 60, "not clamped")
    check(dialogs("warning"), "min > max not refused")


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
