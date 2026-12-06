"""
ui/wizard/wizard.py
Two-step application wizard.
Step 1: job details form.
Step 2: live resume editor + PDF preview.

All three entry points end in the same StepPreview(db, db_path, job_data, id):
  new    step 1 -> Next -> build the resume document -> create_application
  open   straight to step 2; the editor loads the saved document
  clone  step 1 (prefilled) -> Next -> clone_application copies the document
The back button on step 2 closes the wizard entirely (goes to Applications view).

Opening an application whose saved document is damaged shows the error and
offers "Rebuild from library" (the damaged text is kept in a file next to the
database). If the user cancels, ``cancelled`` is True and nothing is shown.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMessageBox, QStackedWidget, QVBoxLayout, QWidget

from db.database import Database
from resume import doc as resume_doc
from ui.wizard.step_details import StepDetails
from ui.wizard.step_preview import StepPreview


def damaged_copy_path(db_path: Path, application_id: int) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return db_path.with_name(f"{db_path.name}.damaged-app{application_id}-{stamp}.json")


def ask_rebuild(parent: QWidget, app: dict, error: ValueError, copy_path: Path) -> bool:
    """Tell the user the saved resume can't be opened; True to rebuild it."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle("Resume can't be opened")
    box.setText(
        f"The saved resume for {app.get('company_name') or '?'} — "
        f"{app.get('position_name') or '?'} is damaged and can't be opened."
    )
    box.setInformativeText(
        "Rebuild from library creates a new resume for this application from "
        "your current library, like a new application. Edits made in this "
        "resume are lost. The damaged copy is kept in:\n"
        f"{copy_path}"
    )
    box.setDetailedText(str(error))
    rebuild = box.addButton("Rebuild from library", QMessageBox.ButtonRole.AcceptRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is rebuild


class WizardWidget(QWidget):
    closed = Signal()
    library_changed = Signal()

    def __init__(
        self,
        db: Database,
        db_path: Path,
        application_id: int | None = None,
        clone_from: int | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.db_path = db_path
        self.application_id = application_id
        self._clone_from = clone_from
        self.cancelled = False  # the user declined to rebuild a damaged resume

        self._stack = QStackedWidget()
        QVBoxLayout(self).addWidget(self._stack)
        self.layout().setContentsMargins(0, 0, 0, 0)

        existing = db.get_application(application_id) if application_id else None
        if existing:
            # Reopening goes straight to step 2, which reads only the saved
            # document: no step-1 form (it would load profiles and keywords).
            self._step1 = None
            self._stack.addWidget(QWidget())
            opened, doc = self._open_doc(existing)
            if not opened:
                self.cancelled = True
                return
            self._build_step2(self._job_data(existing), doc)
            self._stack.setCurrentIndex(1)
            return

        clone_source = db.get_application(clone_from) if clone_from else None
        self._step1 = StepDetails(db, clone_source=clone_source)
        self._step1.next_requested.connect(self._on_next)
        self._stack.addWidget(self._step1)

    @staticmethod
    def _job_data(app: dict) -> dict:
        return {
            "company_name": app["company_name"],
            "position_name": app["position_name"],
            "profile_id": app["profile_id"],
            "status_id": app["status_id"],
            "date_applied": app.get("date_applied", ""),
            "job_posting_url": app.get("job_posting_url", ""),
        }

    def _open_doc(self, app: dict) -> tuple[bool, dict | None]:
        """(True, document) to open; (True, None) when there is no document yet
        (the editor builds one); (False, None) when the user cancelled."""
        raw = app.get("resume_doc")
        if not raw:
            return True, None
        try:
            return True, resume_doc.load(raw)
        except ValueError as e:
            copy_path = damaged_copy_path(Path(self.db_path), app["id"])
            if not ask_rebuild(self, app, e, copy_path):
                return False, None
            copy_path.write_text(raw, encoding="utf-8")
            doc = resume_doc.build(self.db, app.get("profile_id"))
            self.db.save_resume_doc(app["id"], resume_doc.dumps(doc))
            print(f"[DOC] rebuilt application {app['id']}; damaged copy: {copy_path}")
            return True, doc

    # ------------------------------------------------------------------

    def _on_next(self, job_data: dict):
        """Called from step 1. Creates (or clones) the application, then shows step 2."""
        statuses = {s["status"]: s["id"] for s in self.db.get_statuses()}
        status_id = statuses.get("to-apply", 1)
        referrals = job_data.pop("referrals", [])
        job_data["status_id"] = status_id

        if self._clone_from:
            try:
                self.application_id = self._clone(job_data, referrals)
            except ValueError as e:
                QMessageBox.critical(
                    self, "Can't clone",
                    "The resume of the application being cloned is damaged. Open "
                    f"that application to rebuild it, then clone it.\n\n{e}",
                )
                return
        else:
            doc = resume_doc.build(
                self.db, job_data["profile_id"], job_data.get("extra_kw_ids", [])
            )
            self.application_id = self.db.create_application(
                profile_id=job_data["profile_id"],
                status_id=status_id,
                position_name=job_data["position_name"],
                company_name=job_data["company_name"],
                resume_doc=resume_doc.dumps(doc),
                date_applied=job_data.get("date_applied"),
                job_posting_url=job_data.get("job_posting_url", ""),
                referrals=referrals,
            )
        self._build_step2(job_data)
        self._stack.setCurrentIndex(1)

    def _clone(self, job_data: dict, referrals: list[dict]) -> int:
        """Copy the source's document verbatim; only a changed keyword
        selection in step 1 is applied to the copy."""
        source = self.db.get_application(self._clone_from)
        doc_json = None
        if source and source.get("resume_doc"):
            doc = resume_doc.load(source["resume_doc"])
            chosen = list(job_data.get("extra_kw_ids", []))
            if chosen != resume_doc.keyword_ids(doc):
                resume_doc.set_keywords(doc, chosen, self.db.get_keywords())
                doc_json = resume_doc.dumps(doc)
        return self.db.clone_application(
            source_id=self._clone_from,
            company_name=job_data["company_name"],
            position_name=job_data["position_name"],
            profile_id=job_data["profile_id"],
            job_posting_url=job_data.get("job_posting_url", ""),
            status_id=job_data["status_id"],
            resume_doc=doc_json,
            referrals=referrals,
        )

    def _build_step2(self, job_data: dict, doc: dict | None = None):
        if self._stack.count() > 1:
            old = self._stack.widget(1)
            self._stack.removeWidget(old)
            old.deleteLater()

        step2 = StepPreview(
            db=self.db,
            db_path=self.db_path,
            job_data=job_data,
            application_id=self.application_id,
            doc=doc,
        )
        step2.back_requested.connect(self.closed)
        step2.saved.connect(self._on_saved)
        step2.library_changed.connect(self.library_changed)
        self._stack.addWidget(step2)

    def _on_saved(self, application_id: int):
        self.application_id = application_id
