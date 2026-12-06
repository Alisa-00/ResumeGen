"""
tests/test_template_editor.py
The template editor (Templates view) offscreen; no pytest.

Run:  uv run python tests/test_template_editor.py

  - a Layout change re-renders and updates the ATS bar; nothing is written to
    the database until Save, which persists layout and files
  - Source: Customize / Revert, the file selector keeps each file's text and
    cursor, add / rename / delete with inline validation
  - a Typst error keeps the last preview, shows the message and a clickable
    line, and the bar says "Not checked"; a package import is refused offline
  - Show focuses the field a finding points at
  - unsaved changes prompt Save / Discard / Cancel (list, view switch, close);
    a sync pull waits for them; Settings lists templates saved here
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from ats import Location  # noqa: E402
from db.database import Database  # noqa: E402
from templates.files import builtin_files  # noqa: E402
from tests.test_ats import NoNetwork  # noqa: E402
from ui.template_editor import model  # noqa: E402
from ui.views.templates import PLACEHOLDER, UNSAVED, TemplatesView  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-tpl-"))
_count = 0
Button = QMessageBox.StandardButton

# ── dialogs: recorded, answered from a queue ─────────────────────────────

DIALOGS: list[tuple[str, str]] = []
ANSWERS: list[Button] = []


def _fake(kind: str, default: Button):
    def fake(parent, title, text, *args, **kwargs):
        DIALOGS.append((kind, f"{title}: {text}"))
        return ANSWERS.pop(0) if ANSWERS and kind == "question" else default
    return staticmethod(fake)


QMessageBox.question = _fake("question", Button.Yes)
QMessageBox.warning = _fake("warning", Button.Ok)
QMessageBox.critical = _fake("critical", Button.Ok)
QMessageBox.information = _fake("information", Button.Ok)


def _dialogs(kind: str) -> list[str]:
    return [text for k, text in DIALOGS if k == kind]


# ── helpers ──────────────────────────────────────────────────────────────


def _spin(done, timeout_ms: int = 15_000) -> bool:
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


def _db(with_template: bool = True) -> Database:
    global _count
    _count += 1
    db = Database(_tmp / f"tpl-{_count}.db")
    db.connect()
    if with_template:
        db.upsert_template("Classic", "Liberation Serif", 11, 8, 8, 8, 8, 2, 5)
    return db


def _view(db: Database) -> TemplatesView:
    DIALOGS.clear()
    ANSWERS.clear()
    view = TemplatesView(db)
    view.resize(1600, 1000)
    view.show()
    _settle(view)
    return view


def _settle(view: TemplatesView) -> None:
    editor = view.editor
    assert _spin(lambda: editor.render_loop.idle() and not editor.render_loop.checking()), \
        "render / check did not settle"


def _rows(db: Database) -> list[dict]:
    return db.fetch_all("SELECT * FROM resume_template ORDER BY id")


def _keys(view: TemplatesView) -> list:
    return [view._key(view.list.item(i)) for i in range(view.list.count())]


# ── layout ───────────────────────────────────────────────────────────────


def test_layout_change_renders_without_db_write() -> None:
    db = _db()
    view = _view(db)
    editor = view.editor
    before = _rows(db)
    first_pdf = editor._pdf_bytes
    assert first_pdf and editor.ats_bar.state() == "pass", editor.ats_bar.text()
    assert not editor.is_dirty()

    editor.layout_form.fields["label:experience"].setText("My Journey")
    assert _spin(lambda: editor.ats_bar.is_checking(), 2000), "the bar dims while re-checking"
    _settle(view)
    assert not editor.ats_bar.is_checking()
    assert editor._pdf_bytes != first_pdf, "no re-render"
    assert editor.ats_bar.state() == "fail" and "standard-headings" in editor._report.rule_ids()
    assert editor.is_dirty() and not editor.dirty_lbl.isHidden()
    assert _rows(db) == before, "the database was written before Save"

    editor.layout_form.fields["paper"].setCurrentIndex(1)  # US Letter
    editor.layout_form.fields["font_size"].setValue(10.5)
    assert editor.save()
    row = db.get_template(_rows(db)[0]["id"])
    assert row["layout"]["heading_labels"]["experience"] == "My Journey"
    assert row["layout"]["paper"] == "us-letter" and row["font_size"] == 10.5
    assert not editor.is_dirty() and editor.dirty_lbl.isHidden()


def test_show_focuses_the_field() -> None:
    db = _db()
    view = _view(db)
    editor = view.editor
    form = editor.layout_form
    editor.tabs.setCurrentWidget(editor.source_view)
    form.fields["font_size"].setValue(7)
    form.fields["label:experience"].setText("My Journey")
    form.set_accent("#ffff00")
    _settle(view)
    ids = editor._report.rule_ids()
    assert {"font-size", "standard-headings", "contrast"} <= ids, ids
    for rule, key in (("font-size", "font_size"), ("standard-headings", "label:experience"),
                      ("contrast", "accent")):
        editor.tabs.setCurrentWidget(editor.source_view)
        row = next(r for r in editor.ats_panel.rows() if r.finding.rule_id == rule)
        assert row.tag.text() == f"Template '{editor.template()['name']}'", row.tag.text()
        row.show_btn.click()
        assert editor.tabs.currentWidget() is form, f"{rule}: Layout tab not shown"
        assert view.focusWidget() is form.fields[key], f"{rule}: {key} not focused"
    form.fields["margin_left"].setValue(2)
    _settle(view)
    editor.show_location(Location("style", field="margin_left"))
    assert view.focusWidget() is form.fields["margin_left"]


# ── source ───────────────────────────────────────────────────────────────


def test_customize_and_revert() -> None:
    db = _db()
    view = _view(db)
    editor, source = view.editor, view.editor.source_view
    assert source.editor.isReadOnly() and source.files() == builtin_files()
    assert source.customize_btn.isVisibleTo(source) and not source.revert_btn.isVisibleTo(source)
    source.customize()
    assert editor.template()["files"] == builtin_files() and not source.editor.isReadOnly()
    assert source.revert_btn.isVisibleTo(source)
    assert not editor.layout_form.banner.isHidden(), "Layout tab notes the custom source"
    assert editor.is_dirty()
    _settle(view)

    ANSWERS.append(Button.No)
    assert not source.revert_to_builtin()
    assert editor.template()["files"] is not None, "No keeps the source"
    ANSWERS.append(Button.Yes)
    assert source.revert_to_builtin()
    assert editor.template()["files"] is None and source.editor.isReadOnly()
    assert editor.layout_form.banner.isHidden()
    assert not editor.is_dirty(), "back to the saved state"


def test_file_selector_keeps_text_and_cursor() -> None:
    db = _db()
    view = _view(db)
    source = view.editor.source_view
    source.customize()
    assert [source.file_combo.itemText(i) for i in range(source.file_combo.count())] == \
        ["main.typ", "sections.typ", "theme.typ"]
    source.select_file("theme.typ")
    source.editor.moveCursor(source.editor.textCursor().MoveOperation.End)
    source.editor.insertPlainText("\n// theme note\n")
    theme_pos = source.editor.textCursor().position()
    source.select_file("main.typ")
    assert source.current_file() == "main.typ"
    assert source.editor.toPlainText() == view.editor.template()["files"]["main.typ"]
    source.select_file("theme.typ")
    assert source.editor.toPlainText().endswith("// theme note\n")
    assert source.editor.textCursor().position() == theme_pos, "cursor not kept"
    assert view.editor.template()["files"]["theme.typ"].endswith("// theme note\n")


def test_add_rename_delete_with_inline_errors() -> None:
    db = _db()
    view = _view(db)
    source = view.editor.source_view
    source.customize()
    assert "can't be renamed" in source.rename_file("start.typ")
    assert "can't be deleted" in source.delete_file()
    assert source.add_file("../escape.typ") and not source.name_error.isHidden()
    assert source.add_file("theme.typ"), "duplicate name accepted"
    assert source.add_file("parts/header.typ") == "" and source.name_error.isHidden()
    assert source.current_file() == "parts/header.typ"
    assert source.rename_file("parts/top.typ") == ""
    files = view.editor.template()["files"]
    assert "parts/top.typ" in files and "parts/header.typ" not in files
    assert source.delete_file() == "" and "parts/top.typ" not in view.editor.template()["files"]
    assert source.current_file() == "main.typ"


def test_typst_error_keeps_preview_and_links_line() -> None:
    db = _db()
    view = _view(db)
    editor, source = view.editor, view.editor.source_view
    source.customize()
    _settle(view)
    good_pdf = editor._pdf_bytes
    source.select_file("main.typ")
    source.editor.moveCursor(source.editor.textCursor().MoveOperation.End)
    source.editor.insertPlainText("\n#let broken = (\n")
    _settle(view)
    assert editor._pdf_bytes == good_pdf, "the last good preview was replaced"
    assert editor.ats_bar.state() == "unknown" and "Not checked" in editor.ats_bar.text()
    strip = source.error_text()
    assert "unclosed delimiter" in strip and "main.typ:" in strip, strip
    assert "goto:main.typ:" in strip, "the line is not clickable"
    href = strip.split('href="', 1)[1].split('"', 1)[0]
    source.editor.moveCursor(source.editor.textCursor().MoveOperation.Start)
    source._on_link(href)
    line = int(href.split(":")[2])
    assert source.editor.textCursor().blockNumber() == line - 1, "cursor not moved"

    source.editor.undo()  # remove the broken line
    _settle(view)
    assert not source.error_text() and editor.ats_bar.state() == "pass", editor.ats_bar.text()


def test_package_import_refused_offline() -> None:
    db = _db()
    view = _view(db)
    editor, source = view.editor, view.editor.source_view
    source.customize()
    _settle(view)
    good_pdf = editor._pdf_bytes
    with NoNetwork() as guard:
        source.editor.moveCursor(source.editor.textCursor().MoveOperation.Start)
        source.editor.insertPlainText('#import "@preview/x:0.1.0": *\n')
        _settle(view)
    assert not guard.attempts, guard.attempts
    assert editor._pdf_bytes == good_pdf
    assert "downloaded from the internet" in source.error_text(), source.error_text()
    before = _rows(db)
    assert not editor.save()
    assert any("internet" in w for w in _dialogs("warning")), DIALOGS
    assert _rows(db) == before, "a template with a package import was saved"


# ── save ─────────────────────────────────────────────────────────────────


def test_save_persists_layout_and_files() -> None:
    db = _db()
    view = _view(db)
    editor, source = view.editor, view.editor.source_view
    source.customize()
    source.select_file("theme.typ")
    source.editor.moveCursor(source.editor.textCursor().MoveOperation.End)
    source.editor.insertPlainText("// mine\n")
    editor.layout_form.fields["bullet"].setCurrentIndex(1)
    editor.name_edit.setText("Mine")
    _settle(view)
    assert editor.save()
    row = db.get_template(editor.template_id())
    assert row["name"] == "Mine" and row["files"]["theme.typ"].endswith("// mine\n")
    assert row["layout"]["bullet"] == "–"
    assert view.list.currentItem().text() == "Mine"
    editor.name_edit.setText("  ")
    assert not editor.save() and _dialogs("warning"), "an empty name was saved"


def test_new_database_saves_the_default_placeholder() -> None:
    db = _db(with_template=False)
    view = _view(db)
    assert _keys(view) == [PLACEHOLDER] and not view.editor.is_dirty()
    assert view.editor.template()["name"] == model.DEFAULT_NAME
    assert _rows(db) == []
    assert view.editor.save()
    assert [r["name"] for r in _rows(db)] == [model.DEFAULT_NAME]
    assert _keys(view) == [_rows(db)[0]["id"]]


def test_new_duplicate_delete() -> None:
    db = _db()
    view = _view(db)
    classic = _rows(db)[0]["id"]
    view.editor.layout_form.fields["skills_style"].setCurrentIndex(1)
    assert view.editor.save()
    view.duplicate_template()
    copy = view.editor.template()
    assert copy["id"] is None and copy["name"] == "Classic (copy)"
    assert copy["layout"] == {"skills_style": "list"} and view.editor.is_dirty()
    assert view.editor.save() and len(_rows(db)) == 2

    view.new_template()
    assert view.editor.template()["name"] == model.NEW_NAME and UNSAVED in _keys(view)
    ANSWERS.append(Button.Discard)
    view.list.setCurrentRow(0)
    assert UNSAVED not in _keys(view), "a discarded new template stays listed"

    s = db.get_settings()
    db.save_settings(s["section_order"], s["sections_enabled"], classic)
    view._select(_keys(view).index(classic))
    ANSWERS.append(Button.Yes)
    view.delete_template()
    assert classic not in _keys(view) and len(_rows(db)) == 1
    assert db.get_settings()["default_template_id"] is None


# ── leaving ──────────────────────────────────────────────────────────────


def test_unsaved_prompt_on_list_switch() -> None:
    db = _db()
    db.upsert_template("Second", "Arial", 11, 8, 8, 8, 8, 2, 5)
    view = _view(db)
    editor = view.editor
    first = editor.template_id()

    editor.layout_form.fields["font_size"].setValue(12)
    ANSWERS.append(Button.Cancel)
    view.list.setCurrentRow(1)
    assert view.list.currentRow() == 0 and editor.template_id() == first, "Cancel switched"
    assert editor.is_dirty() and editor.template()["font_size"] == 12

    ANSWERS.append(Button.Discard)
    view.list.setCurrentRow(1)
    assert editor.template_id() != first
    assert db.get_template(first)["font_size"] == 11, "Discard saved"

    editor.layout_form.fields["font_size"].setValue(13)
    second = editor.template_id()
    ANSWERS.append(Button.Save)
    view.list.setCurrentRow(0)
    assert editor.template_id() == first and db.get_template(second)["font_size"] == 13
    assert sum("Unsaved template" in d for d in _dialogs("question")) == 3


def test_window_guards_unsaved_template() -> None:
    from ui.ui import NAV_ITEMS, AppWindow

    db = _db()
    DIALOGS.clear()
    window = AppWindow(db)
    window.show()
    index = next(i for i, (_, k) in enumerate(NAV_ITEMS) if k == "templates")
    window._nav.setCurrentRow(index)
    view = window._content_stack.widget(index)
    _settle(view)
    view.editor.layout_form.fields["font_size"].setValue(12)

    ANSWERS.append(Button.Cancel)
    window._nav.setCurrentRow(0)
    assert window._content_stack.currentIndex() == index and window._nav.currentRow() == index

    class FakeEngine:
        def pull_apply(self, *_a, **_k):
            raise AssertionError("pull applied over unsaved template edits")

    window.engine = FakeEngine()
    window._apply_pull((object(), b""))  # deferred, not applied

    ANSWERS.append(Button.Cancel)
    assert not window.close(), "closing ignored the unsaved template"
    ANSWERS.append(Button.Save)
    assert window.close()
    assert db.get_template(view.editor.template_id())["font_size"] == 12


def test_settings_lists_templates_saved_here() -> None:
    from ui.views.settings import SettingsView

    db = _db()
    settings = SettingsView(db)
    view = _view(db)
    view.new_template()
    view.editor.name_edit.setText("Fresh")
    assert view.editor.save()
    settings.show()
    names = [settings._tmpl_combo.itemText(i) for i in range(settings._tmpl_combo.count())]
    assert names[0] == "— none —" and "Fresh" in names and "Classic" in names, names


def test_library_preview_data() -> None:
    from tools.perf_fixtures import build_fixture

    fx = build_fixture(_tmp / f"lib-{_count}.db", "typical")
    db = Database(fx.db_path)
    db.connect()
    view = _view(db)
    sample_pdf = view.editor._pdf_bytes
    view.editor.data_combo.setCurrentIndex(1)
    _settle(view)
    assert view.editor._pdf_bytes != sample_pdf
    assert "University 1" in view.editor._main_json(), "the library is not the preview data"
    assert view.editor.ats_bar.state() in ("pass", "warn"), view.editor.ats_bar.text()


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
