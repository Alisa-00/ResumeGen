"""
ui/wizard/step_preview.py
Wizard step 2: live resume editor + PDF preview.

The editor works on the application's resume document (resume/doc.py) in
memory. The section editors (ui/wizard/sections/) write edits into
``doc["main"]``; every change re-renders from ``main`` on a worker thread
(ui/render_loop.py) and the document is saved (deferred) to
job_application.resume_doc. The library is read only by "Refresh from
library" and "Save to library".

Each render is followed by the ATS check: the bar under the header shows the
verdict, Details opens the findings, and a finding's Show expands the item it
points at. The check never blocks the preview or the download.

"Check online…" (hidden unless ~/.resumegen_ats_online.json enables it) opens
ui/ats/online_dialog.py: an anonymized copy, reviewed and confirmed before anything
is sent. Its results are kept in this instance only.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ats import Location, Report
from db.database import Database
from perf import trace
from resume import doc as resume_doc
from resume.render import Rendered
from resume.sections import REGISTRY, ItemType
from ui.editor_frame import EditorFrame
from ui.render_loop import COALESCE_MS, RenderLoop  # noqa: F401 - COALESCE_MS re-exported
from ui.widgets import primary_btn
from ui.wizard.refresh_dialog import RefreshDialog
from ui.wizard.sections import EDITORS
from ui.wizard.sections._common import EditorContext, SectionList, SectionRow, SubItem
from ui.wizard.template_picker import TemplatePicker

# Rendering is scheduled by ui/render_loop.py (latest wins, never a queue).
# Saves are deferred until the preview has been settled this long. A commit on a
# real disk is ~2 ms with spikes past 40 ms (fsync), too slow for every keypress
# on the UI thread. Pending saves are flushed on download, back, hide and close.
SAVE_IDLE_MS = 1000

DEFAULT_PDF_NAME = "{company}_{position}_{date}"
MAX_PDF_NAME_BYTES = 150
# Path separators and characters Windows forbids in file names, plus controls.
_UNSAFE_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL",
                     *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def pdf_file_name(template: str | None, company: str, position: str, day: str) -> str:
    """The download's file name (without .pdf): the settings template with its
    placeholders filled in, made safe as a single file name on every OS.

    User text can't create folders or leave the output folder ("/", "..");
    the name is capped at MAX_PDF_NAME_BYTES (UTF-8) and never empty.
    """
    for candidate in (template, DEFAULT_PDF_NAME):
        name = ((candidate or "").replace("{company}", company or "")
                .replace("{position}", position or "").replace("{date}", day))
        name = _UNSAFE_NAME_CHARS.sub("_", name.replace(" ", "_"))
        name = name.encode("utf-8")[:MAX_PDF_NAME_BYTES].decode("utf-8", errors="ignore")
        name = name.strip(". ")
        if name.strip("_"):
            break
    else:
        name = "resume"
    if name.split(".")[0].upper() in _WINDOWS_RESERVED:
        name = f"_{name}"
    return name


def _free_path(path: Path) -> Path:
    """``path`` or the first free ``<stem>-N<suffix>`` next to it."""
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


TEMPLATE_HINT = ("Change the template with the Template picker, or edit it in "
                 "Templates and use ↻ Refresh from library.")


def field_widget(owner: QWidget, field: str | None) -> QWidget | None:
    """The input widget an item editor uses for ``field``, if it has one."""
    if field is None:
        return None
    fields = getattr(owner, "_fields", None)
    if isinstance(fields, dict) and isinstance(fields.get(field), QWidget):
        return fields[field]
    for attr in ("edit", "_edit", f"_{field}", "_url" if field == "url" else ""):
        widget = getattr(owner, attr, None) if attr else None
        if isinstance(widget, QWidget):
            return widget
    return None


# ── step 2 ────────────────────────────────────────────────────────────


class StepPreview(QWidget):
    back_requested = Signal()
    saved = Signal(int)
    library_changed = Signal()  # a "Save to library" changed library rows

    def __init__(
        self,
        db: Database,
        db_path: Path,
        job_data: dict,
        application_id: int | None = None,
        doc: dict | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.db_path = db_path
        self.job_data = job_data
        self.application_id = application_id
        self._pdf_bytes: bytes | None = None
        self._unsaved_main: str | None = None  # last rendered main, not yet saved
        self._report: Report | None = None  # last ATS report shown
        self._online_results: list | None = None  # [(Provider, Checked | str)], memory only
        self._online_hash = ""  # sha256 of the main JSON the online check started from

        self._doc: dict = doc if doc is not None else self._load_doc()
        self._ctx = EditorContext(self._doc, self._on_change, self._promote)

        self.render_loop = RenderLoop(self._main_json, scope="all", parent=self)
        self.render_loop.started.connect(lambda _t: self.ats_bar.set_checking(True))
        self.render_loop.rendered.connect(self._on_rendered)
        self.render_loop.failed.connect(self._on_render_failed)
        self.render_loop.checked.connect(self._on_checked)
        self.render_loop.refined.connect(self._on_checked)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_IDLE_MS)
        self._save_timer.timeout.connect(self._flush_pending_save)

        self._build_ui()
        self._on_change()

    def _load_doc(self) -> dict:
        """The saved document; a new one only when there is none yet."""
        if self.application_id:
            app = self.db.get_application(self.application_id)
            if app and app.get("resume_doc"):
                return resume_doc.load(app["resume_doc"])
        return resume_doc.build(
            self.db, self.job_data.get("profile_id"), self.job_data.get("extra_kw_ids") or []
        )

    @property
    def doc(self) -> dict:
        return self._doc

    # ── UI ────────────────────────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left_inner = QWidget()
        ll = QVBoxLayout(left_inner)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)
        hint = QLabel("▲▼ reorder  ·  ✓ enable section  ·  ▶ Edit to expand"
                      "  ·  ↺ reset  ·  ⤴ save to library")
        hint.setStyleSheet("color: #585b70; font-size: 16px;")
        ll.addWidget(hint)
        self._section_list = SectionList()
        self._section_list.order_changed.connect(self._on_order_changed)
        self._section_list.toggle_changed.connect(self._on_change)
        self._populate_sections()
        ll.addWidget(self._section_list, 1)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setWidget(left_inner)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Scroll horizontally when the pane is narrow instead of forcing the
        # editor content's (large, 2.5x-scaled) minimum width onto the window.
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Modest per-pane minimums so setChildrenCollapsible(False) pins the
        # splitter to a small floor rather than the panes' content minimums.
        left_scroll.setMinimumWidth(320)
        self._left_scroll = left_scroll

        self._frame = EditorFrame(self._build_header(), left_scroll, TEMPLATE_HINT)
        self._preview = self._frame.preview
        self.ats_bar = self._frame.bar
        self.ats_panel = self._frame.panel
        self.ats_panel.show_requested.connect(self.show_location)
        root.addWidget(self._frame, 1)

    def _build_header(self) -> QWidget:
        top = QWidget()
        top.setStyleSheet("background: #1e1e2e; border-bottom: 1px solid #313244;")
        top.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tl = QHBoxLayout(top)
        tl.setContentsMargins(12, 8, 12, 8)
        tl.setSpacing(10)

        back = QPushButton("← Back")
        back.setFlat(True)
        back.setStyleSheet("color: #89b4fa;")
        back.clicked.connect(self._on_back)

        title = QLabel(
            f"<b>{self.job_data['position_name']}</b> @ {self.job_data['company_name']}"
        )
        title.setStyleSheet("font-size: 20px; color: #cdd6f4;")
        # Header labels clip instead of widening the window.
        title.setMinimumWidth(1)

        self._status_lbl = QLabel("Ready")
        self._status_lbl.setStyleSheet("color: #a6adc8; font-size: 16px;")
        self._status_lbl.setMinimumWidth(1)

        template_lbl = QLabel("Template:")
        template_lbl.setStyleSheet("font-size: 18px; color: #cdd6f4; border: none;")
        self._template_picker = TemplatePicker(self.db.get_templates)
        self._template_picker.show_current(self._doc["main"]["style"])
        self._template_picker.picked.connect(self.pick_template)

        refresh_btn = QPushButton("↻ Refresh from library")
        refresh_btn.setToolTip("Add new library data to the pickers and take library "
                               "changes into this resume")
        refresh_btn.clicked.connect(self._refresh_from_library)
        save_btn = primary_btn("Save Application")
        dl_btn = primary_btn("↓ Download PDF")
        save_btn.clicked.connect(lambda: self._save())
        dl_btn.clicked.connect(self._download)
        # "Check online…" is created only when online checks are enabled
        # (showEvent): with them off, the header is exactly as before.
        self.online_btn: QPushButton | None = None
        self._header_layout = tl

        tl.addWidget(back)
        tl.addSpacing(8)
        tl.addWidget(title)
        tl.addStretch()
        tl.addWidget(self._status_lbl)
        tl.addSpacing(4)
        tl.addWidget(template_lbl)
        tl.addWidget(self._template_picker)
        tl.addWidget(refresh_btn)
        tl.addWidget(save_btn)
        tl.addWidget(dl_btn)
        return top

    def _populate_sections(self) -> None:
        """One SectionRow per known section of main, in resume order."""
        for section in self._doc["main"]["sections"]:
            kind = REGISTRY.get(section.get("kind"))
            editor = EDITORS.get(section.get("kind"))
            if kind is None or editor is None:
                continue  # unknown kinds round-trip untouched
            self._section_list.add_section(
                SectionRow(section, kind.label, editor(section, self._ctx))
            )

    def _rebuild_sections(self) -> None:
        expanded = {r.key for r in self._section_list.rows() if r.is_expanded()}
        self._section_list.clear()
        self._populate_sections()
        for row in self._section_list.rows():
            if row.key in expanded:
                row.expand()

    def _on_order_changed(self) -> None:
        rows = [r.section for r in self._section_list.rows()]
        shown = {id(s) for s in rows}
        rest = [s for s in self._doc["main"]["sections"] if id(s) not in shown]
        self._doc["main"]["sections"][:] = rows + rest
        self._on_change()

    # ── render scheduling (ui/render_loop.py) ─────────────────────────

    def _main_json(self) -> str:
        return json.dumps(self._doc["main"], ensure_ascii=False)

    def _on_change(self):
        """Called on any edit. Renders as soon as no render is in flight."""
        self.render_loop.request()
        if self._online_results is not None:
            self._update_online_btn()
        self._status_lbl.setText("Updating...")

    def _on_rendered(self, token: int, rendered: Rendered):
        """PDF success: update the preview; schedule a save of what rendered."""
        self._pdf_bytes = rendered.pdf
        self._preview.load_bytes(rendered.pdf, perf_token=token)
        # Only states that rendered successfully are saved (last good state).
        self._unsaved_main = rendered.main_json
        self._save_timer.start()
        self._status_lbl.setText("Updating..." if self.render_loop.dirty else "Preview updated")

    def _on_render_failed(self, token: int, msg: str):
        """PDF failed: keep the last good preview and state, show the error."""
        first_line = (msg.splitlines() or [""])[0]
        self._status_lbl.setText(f"Error: {first_line}")
        self._status_lbl.setToolTip(msg)
        self.ats_bar.set_report(None, checking=self.render_loop.checking())
        self.ats_panel.set_unknown("Not checked: the preview failed to render.")

    def _on_checked(self, token: int, report: object):
        """An ATS report for a rendered state (stale ones never arrive)."""
        checking = self.render_loop.checking()
        if not isinstance(report, Report):
            self._report = None
            self.ats_bar.set_unknown(f"Not checked: {report}")
            self.ats_panel.set_unknown(f"Not checked: {report}")
            return
        self._report = report
        self.ats_bar.set_report(report, checking=checking)
        self.ats_panel.set_report(report, self._doc["main"]["style"].get("template_name"))

    # ── ATS: show a finding ───────────────────────────────────────────

    def show_location(self, location: Location) -> None:
        """Expand the section / item a finding points at and focus its field."""
        if location.kind == "style":  # a template finding: the picker is where to act
            self._template_picker.setFocus(Qt.FocusReason.OtherFocusReason)
            self._status_lbl.setText(TEMPLATE_HINT)
            return
        row = next((r for r in self._section_list.rows() if r.key == location.kind), None)
        if row is None:
            return
        row.expand()
        target: QWidget = row
        owner: QWidget = row.content
        if location.uid:
            item = self._item_widget(row, location.uid)
            if item is not None:
                target = owner = item
        widget = field_widget(owner, location.field)
        if widget is not None and widget.isVisibleTo(self):
            widget.setFocus(Qt.FocusReason.OtherFocusReason)
            target = widget
        QTimer.singleShot(0, lambda: self._left_scroll.ensureWidgetVisible(target, 40, 40))

    @staticmethod
    def _item_widget(row: SectionRow, uid: str) -> QWidget | None:
        """The widget editing node ``uid``, with its collapsed ancestors (and
        itself, when it is a collapsible item) expanded."""
        item = next((w for w in row.findChildren(QWidget)
                     if isinstance(getattr(w, "node", None), dict) and w.node.get("uid") == uid),
                    None)
        if item is None:
            return None
        chain, widget = [], item
        while widget is not None and widget is not row:
            if isinstance(widget, SubItem):
                chain.append(widget)
            widget = widget.parentWidget()
        for sub in reversed(chain):
            sub.expand()
        return item

    # ── save ──────────────────────────────────────────────────────────

    def _flush_pending_save(self) -> None:
        """Save the last successfully rendered state, if not saved yet."""
        self._save_timer.stop()
        if self._unsaved_main is not None:
            main_json, self._unsaved_main = self._unsaved_main, None
            self._save(main_json)

    def _on_back(self) -> None:
        self._flush_pending_save()
        self.back_requested.emit()

    # ── online check ──────────────────────────────────────────────────

    def showEvent(self, event):
        # The per-machine config is read when the editor is shown, never per keystroke.
        from ats_online.config import OnlineConfig

        active = self._online_results is not None or OnlineConfig.load().is_active()
        if active and self.online_btn is None:
            self.online_btn = QPushButton("Check online…")
            self.online_btn.setToolTip("Send an anonymized copy of this resume to the online "
                                       "ATS checks set up in Settings (you review it first)")
            self.online_btn.clicked.connect(lambda: self.open_online_check())
            at = self._header_layout.indexOf(self._template_picker) + 1
            self._header_layout.insertWidget(at, self.online_btn)
        if self.online_btn is not None:
            self.online_btn.setVisible(active)
            self._update_online_btn()
        super().showEvent(event)

    def _main_hash(self) -> str:
        import hashlib

        return hashlib.sha256(self._main_json().encode("utf-8")).hexdigest()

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
        if self._main_hash() != self._online_hash:
            text += " (older version)"
        self.online_btn.setText(text)

    def open_online_check(self, send=None, confirm=None):
        """The online check dialog; with results, it opens on them."""
        from ats_online.config import OnlineConfig
        from ui.ats.online_dialog import OnlineCheckDialog

        origin = self._doc.get("origin") or {}
        library = tuple(k.get("name", "") for k in origin.get("keywords") or []
                        if isinstance(k, dict))
        start_hash = self._main_hash()
        dlg = OnlineCheckDialog(self._doc["main"], OnlineConfig.load(), self,
                                results=self._online_results, send=send, confirm=confirm,
                                keyword_library=library)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show_requested.connect(self.show_location)

        def store(results: list) -> None:
            self._online_results, self._online_hash = results, start_hash
            self._update_online_btn()

        dlg.results_ready.connect(store)
        dlg.open()
        return dlg

    def hideEvent(self, event):
        # Covers leaving the wizard page and closing the window.
        self._flush_pending_save()
        super().hideEvent(event)

    def _save(self, main_json: str | None = None):
        """Save ``main_json`` (a rendered main) or, from the Save button, the
        current document; the explicit save supersedes any pending one."""
        if main_json is None:
            self._save_timer.stop()
            self._unsaved_main = None
            doc_json = resume_doc.dumps(self._doc)
        else:
            doc_json = resume_doc.dumps({**self._doc, "main": json.loads(main_json)})
        try:
            with trace.span("save", self.render_loop.token):
                self._do_save(doc_json)
        except Exception as e:
            self._status_lbl.setText(f"Save failed: {e}")

    def _do_save(self, doc_json: str) -> None:
        """One statement: the document (an application is created if needed)."""
        if self.application_id is None:
            jd = self.job_data
            self.application_id = self.db.create_application(
                profile_id=jd.get("profile_id"),
                status_id=jd.get("status_id", 1),
                position_name=jd["position_name"],
                company_name=jd["company_name"],
                resume_doc=doc_json,
                date_applied=jd.get("date_applied"),
                job_posting_url=jd.get("job_posting_url"),
            )
        else:
            self.db.save_resume_doc(self.application_id, doc_json)
        self.saved.emit(self.application_id)
        self._status_lbl.setText("Saved")

    # ── download ──────────────────────────────────────────────────────

    def _download(self):
        # Never blocked by the ATS result: the bar is the signal.
        if not self._pdf_bytes or self.render_loop.busy():
            QMessageBox.warning(self, "Not ready", "Wait for the preview to finish.")
            return
        self._flush_pending_save()  # the download path is stored on the application
        settings = self.db.get_settings()
        folder = Path(settings.get("pdf_output_folder") or str(Path.home()))
        name = pdf_file_name(
            settings.get("pdf_filename_template"),
            self.job_data["company_name"],
            self.job_data["position_name"],
            date.today().strftime("%Y-%m-%d"),
        )
        out_path = folder / f"{name}.pdf"
        if out_path.resolve().parent != folder.resolve():  # pdf_file_name prevents this
            QMessageBox.critical(self, "Download failed", f"Unsafe file name: {name}")
            return
        out_path = self._confirm_replace(out_path)
        if out_path is None:
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(self._pdf_bytes)
        except Exception as e:
            QMessageBox.critical(self, "Download failed", str(e))
            return
        if self.application_id:
            try:
                self.db.set_resume_pdf_path(self.application_id, str(out_path))
            except LookupError as e:
                self._status_lbl.setText(f"Downloaded; path not stored: {e}")
                self._status_lbl.setToolTip(str(out_path))
                return
        self._status_lbl.setText("Downloaded")
        self._status_lbl.setToolTip(str(out_path))

    def _confirm_replace(self, out_path: Path) -> Path | None:
        """Re-downloading this application's own file replaces it; any other
        existing file is replaced only if the user agrees, else kept beside the
        new one. None: cancelled."""
        if not out_path.exists():
            return out_path
        app = self.db.get_application(self.application_id) if self.application_id else None
        if app and app.get("resume_pdf_path") == str(out_path):
            return out_path
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self, "File already exists",
            f"{out_path.name} already exists in {out_path.parent}.\n\n"
            "Replace it? Choose No to keep both files.",
            buttons.Yes | buttons.No | buttons.Cancel,
        )
        if answer == buttons.Yes:
            return out_path
        if answer == buttons.No:
            return _free_path(out_path)
        return None

    # ── library: save to / refresh from ───────────────────────────────

    def _confirm_promote(self, item_type: ItemType, node: dict, parent: dict | None
                         ) -> bool | None:
        """None: cancelled. Otherwise whether the library row must be re-created."""
        label = item_type.label(node)
        status = resume_doc.promote_check(self.db, item_type, node, parent, self._doc["origin"])
        yes = QMessageBox.StandardButton.Yes
        if status == "conflict":
            answer = QMessageBox.question(
                self, "Save to library",
                f"{label}\n\nThis was changed in the library after this resume was "
                "created. Overwrite the library version?")
            return False if answer == yes else None
        if status == "deleted":
            if not item_type.can_recreate:
                QMessageBox.information(self, "Save to library",
                                        f"{label}\n\nThis was deleted from the library.")
                return None
            answer = QMessageBox.question(
                self, "Save to library",
                f"{label}\n\nThis was deleted from the library. Recreate it?")
            return True if answer == yes else None
        return False

    def _promote(self, item_type: ItemType, node: dict, parent: dict | None) -> bool:
        """Retroactive save of one item: library row + this document, atomically."""
        recreate = self._confirm_promote(item_type, node, parent)
        if recreate is None:
            return False
        # The promote writes the whole current document: no pending save needed.
        self._save_timer.stop()
        self._unsaved_main = None
        try:
            if self.application_id is None:
                self._do_save(resume_doc.dumps(self._doc))
            resume_doc.promote_item(self.db, self.application_id, self._doc,
                                    item_type, node, parent, recreate=recreate)
        except (ValueError, LookupError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Save to library failed", str(e))
            return False
        self._status_lbl.setText("Saved to library")
        self.library_changed.emit()
        return True

    def pick_template(self, template_id: int) -> bool:
        """Switch this resume to another template (origin and main style; the
        date format is kept). Undone only by picking again."""
        if template_id == self._doc["main"]["style"].get("template_id"):
            return False
        try:
            resume_doc.use_template(self._doc, self.db, template_id)
        except LookupError as e:
            QMessageBox.warning(self, "Template not found", f"{e}. Pick another template.")
            return False
        finally:
            self._template_picker.show_current(self._doc["main"]["style"])
        self._on_change()
        return True

    def _refresh_from_library(self) -> None:
        plan = resume_doc.refresh(self.db, self._doc)
        keep: set[int] = set()
        if plan.conflicts:
            dialog = RefreshDialog(plan.conflicts, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            keep = dialog.keep_mine()
        resume_doc.apply_refresh(self._doc, plan, keep)
        self._rebuild_sections()
        self._template_picker.show_current(self._doc["main"]["style"])
        self._on_change()
        updated = len(plan.silent) + len(plan.conflicts) - len(keep)
        self._status_lbl.setText(
            f"Refreshed: {plan.added} new in pickers, {updated} updated, {len(keep)} kept"
        )
