"""
ui/template_editor/editor.py
TemplateEditor: one template, edited in memory with a live preview and the
ATS template checks (scope "template"); the database is written only by Save.

Same layout as the resume editor (ui/editor_frame.py): header, ATS bar, the
findings panel above [Layout | Source tabs | PDF preview]. The preview renders
sample data or the user's library with exactly the style a resume using the
template would get.

"Check online…" (only when online checks are enabled in
~/.resumegen_ats_online.json) sends the synthetic SAMPLE resume rendered with
the template as edited, whatever the preview shows, after the same review
and confirmation as the resume editor's (ui/ats/online_dialog.py,
``sample=True``); the leak scan looks for the library's personal values.
Results live in memory only.
"""

from __future__ import annotations

import copy
import hashlib
import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ats import Location, Report
from db.database import Database
from pdf.typst_engine import HEADING_KINDS
from resume import doc as resume_doc
from resume.render import Rendered
from resume.sample import sample_main
from ui.editor_frame import EditorFrame
from ui.render_loop import RenderLoop
from ui.template_editor import model
from ui.template_editor.layout_form import LayoutForm
from ui.template_editor.source_view import SourceView
from ui.widgets import primary_btn, save_atomically

SAVE, DISCARD, CANCEL, CLEAN = "saved", "discarded", "cancel", "clean"


class TemplateEditor(QWidget):
    saved = Signal(object)  # the template's id
    dirty_changed = Signal(bool)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._tpl: dict = model.new_template()
        self._baseline: dict = copy.deepcopy(self._tpl)  # what Revert restores
        self._stored = False  # baseline is saved (or the untouched default placeholder)
        self._data_mains: dict[str, dict] = {}
        self._data_key = model.SAMPLE
        self._pdf_bytes: bytes | None = None
        self._report: Report | None = None
        self._render_failed = False
        self._render_pending = False
        self._was_dirty = False
        self.online_btn: QPushButton | None = None  # created in showEvent, if enabled
        self._online_results: list | None = None  # [(Provider, Checked | str)], memory only
        self._online_hash = ""  # sha256 of the sample + style the results are for

        self.render_loop = RenderLoop(self._main_json, scope="template", parent=self)
        self.render_loop.started.connect(lambda _t: self.ats_bar.set_checking(True))
        self.render_loop.rendered.connect(self._on_rendered)
        self.render_loop.failed.connect(self._on_failed)
        self.render_loop.checked.connect(self._on_checked)
        self.render_loop.refined.connect(self._on_checked)

        self.layout_form = LayoutForm()
        self.layout_form.changed.connect(self._on_change)
        self.source_view = SourceView()
        self.source_view.changed.connect(self._on_source_change)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.layout_form, "Layout")
        self.tabs.addTab(self.source_view, "Source")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self._frame = EditorFrame(self._build_header(), self.tabs)
        self.ats_bar, self.ats_panel = self._frame.bar, self._frame.panel
        self.preview = self._frame.preview
        self.ats_panel.show_requested.connect(self.show_location)
        root.addWidget(self._frame)

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setStyleSheet("QFrame { border-bottom: 1px solid #313244; }")
        row = QHBoxLayout(header)
        row.setContentsMargins(16, 8, 16, 8)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Template name")
        self.name_edit.setMinimumWidth(260)
        self.name_edit.textChanged.connect(self._on_name)
        row.addWidget(self.name_edit, 1)
        self.dirty_lbl = QLabel("●")
        self.dirty_lbl.setToolTip("Unsaved changes")
        self.dirty_lbl.setStyleSheet("color: #f9e2af; font-size: 22px; border: none;")
        self.dirty_lbl.hide()
        row.addWidget(self.dirty_lbl)
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #a6adc8; font-size: 16px; border: none;")
        row.addWidget(self.status_lbl)
        data_lbl = QLabel("Preview data:")
        data_lbl.setStyleSheet("font-size: 18px; border: none;")
        row.addWidget(data_lbl)
        self.data_combo = QComboBox()
        self.data_combo.addItem("Sample resume", userData=model.SAMPLE)
        self.data_combo.addItem("My library", userData=model.LIBRARY)
        self.data_combo.currentIndexChanged.connect(
            lambda _i: self.set_preview_data(self.data_combo.currentData()))
        row.addWidget(self.data_combo)
        self._header_row = row
        self.revert_btn = QPushButton("Revert")
        self.revert_btn.clicked.connect(self.revert)
        row.addWidget(self.revert_btn)
        self.save_btn = primary_btn("Save")
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.save_btn)
        return header

    # ── the template ──────────────────────────────────────────────────

    def set_template(self, tpl: dict, stored: bool) -> None:
        """Edit ``tpl``. ``stored``: it matches what is saved (or is the
        untouched default placeholder), so it isn't dirty yet."""
        self._tpl = copy.deepcopy(tpl)
        self._baseline = copy.deepcopy(tpl)
        self._stored = stored
        self._online_results, self._online_hash = None, ""  # they were another template's
        self._show_template()
        self._update_online_btn()

    def _show_template(self) -> None:
        self.name_edit.blockSignals(True)
        self.name_edit.setText(self._tpl.get("name") or "")
        self.name_edit.blockSignals(False)
        self.layout_form.set_template(self._tpl)
        self.source_view.set_template(self._tpl)
        self._render_failed = False
        self._update_dirty()
        self._request()

    def template(self) -> dict:
        """A copy of the template as edited."""
        return copy.deepcopy(self._tpl)

    def template_id(self) -> int | None:
        return self._tpl.get("id")

    def is_dirty(self) -> bool:
        return not self._stored or self._tpl != self._baseline

    def _update_dirty(self) -> None:
        dirty = self.is_dirty()
        self.dirty_lbl.setVisible(dirty)
        if dirty != self._was_dirty:
            self._was_dirty = dirty
            self.dirty_changed.emit(dirty)

    # ── edits ─────────────────────────────────────────────────────────

    def _on_name(self, text: str) -> None:
        self._tpl["name"] = text
        self._update_dirty()

    def _on_change(self) -> None:
        self._update_dirty()
        self._request()
        self._update_online_btn()

    def _on_source_change(self) -> None:
        self.layout_form.update_banner()
        self._on_change()

    def revert(self) -> None:
        """Back to the last saved state (for a new template: as created)."""
        self._tpl = copy.deepcopy(self._baseline)
        self._show_template()

    # ── preview ───────────────────────────────────────────────────────

    def set_preview_data(self, key: str) -> None:
        """Render sample data, or the library (read now, once per selection)."""
        if key == model.LIBRARY:
            self._data_mains[key] = resume_doc.build(self.db, None)["main"]
        self._data_key = key
        index = self.data_combo.findData(key)
        if index != self.data_combo.currentIndex():
            self.data_combo.blockSignals(True)
            self.data_combo.setCurrentIndex(index)
            self.data_combo.blockSignals(False)
        self._request()

    def _data_main(self) -> dict:
        if self._data_key not in self._data_mains:
            self._data_mains[self._data_key] = sample_main()
        return self._data_mains[self._data_key]

    def _main_json(self) -> str:
        return model.preview_json(self._tpl, self._data_main())

    def _request(self) -> None:
        """Render now if shown, else when the editor is next shown."""
        if not self.isVisible():
            self._render_pending = True
            return
        self._render_pending = False
        self.render_loop.request()
        self.status_lbl.setText("Updating…")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._show_online_btn()
        if self._render_pending:
            self._request()

    def _on_rendered(self, token: int, rendered: Rendered) -> None:
        self._pdf_bytes = rendered.pdf
        self._render_failed = False
        self.preview.load_bytes(rendered.pdf, perf_token=token)
        self.source_view.clear_error()
        self.status_lbl.setText("Updating…" if self.render_loop.dirty else "Preview updated")

    def _on_failed(self, token: int, message: str) -> None:
        """Keep the last good PDF; show the error; the bar says Not checked."""
        self._render_failed = True
        self._report = None
        self.status_lbl.setText("Error: " + (message.splitlines() or [""])[0])
        self.status_lbl.setToolTip(message)
        self.source_view.show_error(message)
        self.ats_bar.set_report(None, checking=self.render_loop.checking())
        self.ats_panel.set_unknown("Not checked: the preview failed to render.")

    def _on_checked(self, token: int, report: object) -> None:
        if not isinstance(report, Report):
            self._report = None
            self.ats_bar.set_unknown(f"Not checked: {report}")
            self.ats_panel.set_unknown(f"Not checked: {report}")
            return
        self._report = report
        self.ats_bar.set_report(report, checking=self.render_loop.checking())
        self.ats_panel.set_report(report, self._tpl.get("name") or "")

    # ── online check (the sample resume) ──────────────────────────────

    def _show_online_btn(self) -> None:
        # The per-machine config is read when the editor is shown, never per edit.
        from ats_online.config import OnlineConfig

        active = self._online_results is not None or OnlineConfig.load().is_active()
        if active and self.online_btn is None:
            self.online_btn = QPushButton("Check online…")
            self.online_btn.setToolTip("Send the sample resume (made-up data), rendered with "
                                       "this template, to the online ATS checks set up in "
                                       "Settings (you review it first)")
            self.online_btn.clicked.connect(lambda: self.open_online_check())
            self._header_row.insertWidget(self._header_row.indexOf(self.revert_btn),
                                          self.online_btn)
        if self.online_btn is not None:
            self.online_btn.setVisible(active)
            self._update_online_btn()

    def _sample_json(self) -> str:
        """The sample resume with this template's style, as the check sends it."""
        if model.SAMPLE not in self._data_mains:
            self._data_mains[model.SAMPLE] = sample_main()
        return model.preview_json(self._tpl, self._data_mains[model.SAMPLE])

    def _update_online_btn(self) -> None:
        if self.online_btn is None:
            return
        if self._online_results is None:
            self.online_btn.setText("Check online…")
            return
        reports = [r.report for _p, r in self._online_results if not isinstance(r, str)]
        n = sum(len(r.findings) for r in reports)
        text = f"Online: {n} issue{'s' if n != 1 else ''}" if n else (
            "Online: passed" if reports else "Online: failed")
        if hashlib.sha256(self._sample_json().encode()).hexdigest() != self._online_hash:
            text += " (older version)"
        self.online_btn.setText(text)

    def open_online_check(self, send=None, confirm=None):
        """The online check of the sample with this template; with results,
        it opens on them."""
        from ats_online.config import OnlineConfig
        from ui.ats.online_dialog import OnlineCheckDialog

        sample_json = self._sample_json()
        start_hash = hashlib.sha256(sample_json.encode()).hexdigest()
        library = resume_doc.build(self.db, None)["main"]  # the leak scan's values
        dlg = OnlineCheckDialog(json.loads(sample_json), OnlineConfig.load(), self,
                                results=self._online_results, send=send, confirm=confirm,
                                sample=True, library_main=library)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show_requested.connect(self.show_location)

        def store(results: list) -> None:
            self._online_results, self._online_hash = results, start_hash
            self._update_online_btn()

        dlg.results_ready.connect(store)
        dlg.open()
        return dlg

    # ── Show ──────────────────────────────────────────────────────────

    def show_location(self, location: Location) -> None:
        """Open the tab and focus the field a template finding points at."""
        key = None
        if location.kind == "style":
            key = location.field
        elif location.uid is None and location.field is None and location.kind in HEADING_KINDS:
            key = f"label:{location.kind}"  # standard-headings
        if key is not None and key in self.layout_form.fields:
            self.tabs.setCurrentWidget(self.layout_form)
            self.layout_form.focus_field(key)
        elif self.source_view.customized():
            self.tabs.setCurrentWidget(self.source_view)
            self.source_view.editor.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.tabs.setCurrentWidget(self.layout_form)

    # ── save / leave ──────────────────────────────────────────────────

    def save(self) -> bool:
        """Validate and write the template (one transaction)."""
        self._tpl["name"] = (self._tpl.get("name") or "").strip()
        try:
            model.validate(self._tpl)
        except ValueError as e:
            QMessageBox.warning(self, "Template not saved", str(e))
            return False
        if self._render_failed and QMessageBox.question(
                self, "Template has errors",
                "The template doesn't compile, so resumes using it can't be rendered. "
                "Save anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return False
        result: dict = {}

        def write() -> None:
            result["id"] = model.upsert(self.db, self._tpl)

        if not save_atomically(self, self.db, write, f"Template '{self._tpl['name']}'"):
            return False
        self._tpl["id"] = result["id"]
        self._baseline = copy.deepcopy(self._tpl)
        self._stored = True
        self._update_dirty()
        self.saved.emit(result["id"])
        return True

    def leave(self, can_cancel: bool = True) -> str:
        """Before switching away: "clean", or the answer to Save / Discard /
        Cancel ("saved", "discarded", "cancel"). A failed save is "cancel"."""
        if not self.is_dirty():
            return CLEAN
        buttons = QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
        if can_cancel:
            buttons |= QMessageBox.StandardButton.Cancel
        name = self._tpl.get("name") or "this template"
        answer = QMessageBox.question(self, "Unsaved template",
                                      f"Save your changes to '{name}'?", buttons,
                                      QMessageBox.StandardButton.Save)
        if answer == QMessageBox.StandardButton.Save:
            return SAVE if self.save() else CANCEL
        if answer == QMessageBox.StandardButton.Discard:
            self.revert()
            return DISCARD
        return CANCEL if can_cancel else DISCARD
