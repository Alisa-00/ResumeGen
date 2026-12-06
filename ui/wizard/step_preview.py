"""
ui/wizard/step_preview.py
Wizard step 2: live resume editor + PDF preview.

The editor works on the application's resume document (resume/doc.py) in
memory. The section editors (ui/wizard/sections/) write edits into
``doc["main"]``; every change re-renders from ``main`` on a worker thread and
the document is saved (deferred) to job_application.resume_doc. The library is
read only by "Refresh from library" and "Save to library".
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from db.database import Database
from pdf.display import PdfPreviewWidget
from perf import trace
from resume import doc as resume_doc
from resume.render import render_main
from resume.sections import REGISTRY, ItemType
from ui.widgets import primary_btn
from ui.wizard.refresh_dialog import RefreshDialog
from ui.wizard.sections import EDITORS
from ui.wizard.sections._common import EditorContext, SectionList, SectionRow

# A change renders on the next event-loop turn (so the several signals one
# edit can emit collapse into one render). While a render is in flight, further
# changes only mark the state dirty; when it finishes, one more render runs with
# the newest state (latest wins, never a queue).
COALESCE_MS = 0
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


# ── worker ────────────────────────────────────────────────────────────


class _Sig(QObject):
    done = Signal(bytes)
    error = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn, *args):
        super().__init__()
        self.fn = fn
        self.args = args
        self.sigs = _Sig()
        self.perf_token: int | None = None

    def run(self):
        trace.mark("worker_start", self.perf_token)
        try:
            with trace.bind(self.perf_token):
                result = self.fn(*self.args)
            self.sigs.done.emit(result)
        except Exception as e:
            self.sigs.error.emit(str(e))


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
        self._regen_token = 0
        self._active_tasks: set = set()

        # Render scheduling (see COALESCE_MS / SAVE_IDLE_MS)
        self._render_in_flight: bool = False
        self._dirty: bool = False
        self._unsaved_main: str | None = None  # last rendered main, not yet saved

        self._doc: dict = doc if doc is not None else self._load_doc()
        self._ctx = EditorContext(self._doc, self._on_change, self._promote)

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(COALESCE_MS)
        self._render_timer.timeout.connect(self._regenerate)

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
        root.addWidget(self._build_header())

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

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

        self._preview = PdfPreviewWidget()
        self._preview.setMinimumWidth(280)
        splitter.addWidget(left_scroll)
        splitter.addWidget(self._preview)
        splitter.setSizes([600, 400])
        root.addWidget(splitter, 1)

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

        refresh_btn = QPushButton("↻ Refresh from library")
        refresh_btn.setToolTip("Add new library data to the pickers and take library "
                               "changes into this resume")
        refresh_btn.clicked.connect(self._refresh_from_library)
        save_btn = primary_btn("Save Application")
        dl_btn = primary_btn("↓ Download PDF")
        save_btn.clicked.connect(lambda: self._save())
        dl_btn.clicked.connect(self._download)

        tl.addWidget(back)
        tl.addSpacing(8)
        tl.addWidget(title)
        tl.addStretch()
        tl.addWidget(self._status_lbl)
        tl.addSpacing(4)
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

    # ── render scheduling ─────────────────────────────────────────────

    def _on_change(self):
        """Called on any edit. Renders as soon as no render is in flight."""
        trace.mark("key", busy=self._render_in_flight)
        self._dirty = True
        self._status_lbl.setText("Updating...")
        if not self._render_in_flight and not self._render_timer.isActive():
            self._render_timer.start()

    def _regenerate(self):
        self._dirty = False
        self._render_in_flight = True
        self._regen_token += 1
        token = self._regen_token
        trace.mark("render_start", token)
        with trace.span("get_state", token):
            main_json = json.dumps(self._doc["main"], ensure_ascii=False)
        task = _Task(render_main, main_json)
        task.perf_token = token
        self._active_tasks.add(task)
        task.sigs.done.connect(
            lambda pdf, t=token, tk=task, m=main_json: self._on_regen_done(pdf, t, tk, m)
        )
        task.sigs.error.connect(lambda msg, tk=task: self._on_regen_error(msg, tk))
        QThreadPool.globalInstance().start(task)

    def _render_next_if_dirty(self) -> None:
        self._render_in_flight = False
        if self._dirty:
            self._render_timer.start()

    def _on_regen_done(self, pdf_bytes: bytes, token: int, task, main_json: str):
        """PDF success: update the preview; schedule a save of what rendered."""
        trace.mark("ui_recv", token)
        self._active_tasks.discard(task)
        self._pdf_bytes = pdf_bytes
        self._preview.load_bytes(pdf_bytes, perf_token=token)
        # Only states that rendered successfully are saved (last good state).
        self._unsaved_main = main_json
        self._save_timer.start()
        self._status_lbl.setText("Updating..." if self._dirty else "Preview updated")
        self._render_next_if_dirty()

    def _on_regen_error(self, msg: str, task):
        """PDF failed: keep the last good preview and state, show the error."""
        self._active_tasks.discard(task)
        self._status_lbl.setText(f"Error: {msg}")
        self._render_next_if_dirty()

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
            with trace.span("save", self._regen_token):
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
        if not self._pdf_bytes or self._render_in_flight or self._dirty:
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
        self._on_change()
        updated = len(plan.silent) + len(plan.conflicts) - len(keep)
        self._status_lbl.setText(
            f"Refreshed: {plan.added} new in pickers, {updated} updated, {len(keep)} kept"
        )
