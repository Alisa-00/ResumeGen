"""
ui/wizard/sections/experience.py
Experience editor: jobs (reorder, add, remove; company description and
website) and each job's bullet points (reorder, add, remove, edit).
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from resume.sections import experience as kind
from ui.widgets import flat_link_btn, small_danger_btn
from ui.wizard.sections._common import (
    FIELD_STYLE,
    EditorContext,
    SubItem,
    SubList,
    arrow_buttons,
    nothing_to_add,
    pick,
    set_text_quietly,
)
from ui.wizard.sections._controls import ItemControls


class BulletItem(QWidget):
    removed = Signal(object)
    moved_up = Signal(object)
    moved_down = Signal(object)

    def __init__(self, node: dict, job: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self.node = node
        self._ctx = ctx
        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 1, 0, 1)
        hl.setSpacing(4)
        arrow_buttons(hl, self, self.moved_up, self.moved_down)

        self.edit = QTextEdit(node.get("text") or "")
        self.edit.setAcceptRichText(False)
        self.edit.setPlainText(node.get("text") or "")
        self.edit.setFixedHeight(72)
        self.edit.setStyleSheet(
            "QTextEdit { font-size: 16px; border: 1px solid #313244; border-radius: 4px; }"
        )
        self.edit.textChanged.connect(self._on_edit)
        hl.addWidget(self.edit, 1)

        self.controls = ItemControls(ctx, kind.BULLET, node, job, self._show)
        hl.addWidget(self.controls)
        rm = small_danger_btn()
        rm.clicked.connect(lambda: self.removed.emit(self))
        hl.addWidget(rm)

    def _show(self) -> None:
        set_text_quietly(self.edit, self.node.get("text") or "")

    def _on_edit(self) -> None:
        self.node["text"] = self.edit.toPlainText()
        self.controls.update_state()
        self._ctx.changed()


class _BulletList(QWidget):
    def __init__(self, job: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._job = job
        self._ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)
        self._list = SubList(job.setdefault("bullets", []), ctx, spacing=2)
        for node in self._list.nodes:
            self._list.add_item(BulletItem(node, job, ctx))
        root.addWidget(self._list)
        add_btn = flat_link_btn("+ Add bullet point")
        add_btn.clicked.connect(self._pick_bullet)
        root.addWidget(add_btn)

    def _pick_bullet(self) -> None:
        pool = (kind.origin_job(self._ctx.origin, self._job) or {}).get("bullets") or []
        current = self._list.origin_ids()
        available = [
            (b["origin_id"], (b.get("text") or "")[:70] + ("…" if len(b.get("text") or "") > 70 else ""))
            for b in pool if b["origin_id"] not in current
        ]
        if not available:
            nothing_to_add(self, "All bullet points are already included.")
            return
        bullet_id = pick(self, "Add Bullet Point", available)
        bullet = next((b for b in pool if b["origin_id"] == bullet_id), None)
        if bullet is not None:
            self._list.append(BulletItem(kind.bullet_node(bullet), self._job, self._ctx))


class ExperienceItem(SubItem):
    def __init__(self, node: dict, ctx: EditorContext, parent=None):
        super().__init__(node, kind.label(node), parent)
        self._ctx = ctx
        self.controls = ItemControls(ctx, kind.EXPERIENCE, node, None, self._show)
        self.add_header_widget(self.controls)

        meta_lbl = QLabel("Per-application company info")
        meta_lbl.setStyleSheet("color: #a6adc8; font-size: 16px; font-weight: bold;")
        self._body_layout.addWidget(meta_lbl)

        self._fields: dict[str, QLineEdit] = {}
        for key, label, placeholder in (
            ("organization_description", "Description", "e.g. startup working on X"),
            ("organization_website", "Website", "https://company.com"),
        ):
            field = QLineEdit(node.get(key) or "")
            field.setPlaceholderText(placeholder)
            field.setStyleSheet(FIELD_STYLE)
            field.textChanged.connect(lambda text, k=key: self._on_edit(k, text))
            self._fields[key] = field
            self.add_body_row(label, field)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #313244; margin-top: 8px;")
        self._body_layout.addWidget(sep)
        self._body_layout.addWidget(_BulletList(node, ctx))

    def _show(self) -> None:
        for key, field in self._fields.items():
            set_text_quietly(field, self.node.get(key) or "")
        self.header_label.setText(kind.label(self.node))

    def _on_edit(self, key: str, text: str) -> None:
        self.node[key] = text.strip()
        self.controls.update_state()
        self._ctx.changed()


class ExperienceEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        self._list = SubList(section.setdefault("items", []), ctx)
        for node in self._list.nodes:
            self._list.add_item(ExperienceItem(node, ctx))
        root.addWidget(self._list)
        add_btn = flat_link_btn("+ Add experience")
        add_btn.clicked.connect(self._add_picker)
        root.addWidget(add_btn)

    def _add_picker(self) -> None:
        pool = self._ctx.origin.get("experience") or []
        current = self._list.origin_ids()
        available = [(j["origin_id"], kind.label(j)) for j in pool if j["origin_id"] not in current]
        if not available:
            nothing_to_add(self, "All experiences are already included.")
            return
        job_id = pick(self, "Add Experience", available)
        job = next((j for j in pool if j["origin_id"] == job_id), None)
        if job is not None:
            self._list.append(ExperienceItem(kind.node_from_origin(job), self._ctx))
