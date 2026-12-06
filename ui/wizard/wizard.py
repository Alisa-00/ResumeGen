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
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from db.database import Database
from resume import doc as resume_doc
from ui.wizard.step_details import StepDetails
from ui.wizard.step_preview import StepPreview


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

        self._stack = QStackedWidget()
        QVBoxLayout(self).addWidget(self._stack)
        self.layout().setContentsMargins(0, 0, 0, 0)

        existing = db.get_application(application_id) if application_id else None
        if existing:
            # Reopening goes straight to step 2, which reads only the saved
            # document: no step-1 form (it would load profiles and keywords).
            self._step1 = None
            self._stack.addWidget(QWidget())
            self._build_step2(self._job_data(existing))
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

    # ------------------------------------------------------------------

    def _on_next(self, job_data: dict):
        """Called from step 1. Creates (or clones) the application, then shows step 2."""
        statuses = {s["status"]: s["id"] for s in self.db.get_statuses()}
        status_id = statuses.get("to-apply", 1)
        referrals = job_data.pop("referrals", [])
        job_data["status_id"] = status_id

        if self._clone_from:
            self.application_id = self._clone(job_data, referrals)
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

    def _build_step2(self, job_data: dict):
        if self._stack.count() > 1:
            old = self._stack.widget(1)
            self._stack.removeWidget(old)
            old.deleteLater()

        step2 = StepPreview(
            db=self.db,
            db_path=self.db_path,
            job_data=job_data,
            application_id=self.application_id,
        )
        step2.back_requested.connect(self.closed)
        step2.saved.connect(self._on_saved)
        step2.library_changed.connect(self.library_changed)
        self._stack.addWidget(step2)

    def _on_saved(self, application_id: int):
        self.application_id = application_id
