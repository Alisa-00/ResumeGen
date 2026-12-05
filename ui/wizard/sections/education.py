"""
ui/wizard/sections/education.py
Education editor: entries (reorder, add, remove) with seven editable fields.
"""

from __future__ import annotations

from PySide6.QtWidgets import QLineEdit, QVBoxLayout, QWidget

from resume.sections import education as kind
from ui.widgets import flat_link_btn
from ui.wizard.sections._common import (
    FIELD_STYLE,
    EditorContext,
    SubItem,
    SubList,
    nothing_to_add,
    pick,
    set_text_quietly,
)
from ui.wizard.sections._controls import ItemControls

FIELDS = [
    ("degree", "Degree", "e.g. B.Sc."),
    ("school", "School", "e.g. MIT"),
    ("school_url", "School URL", "https://university.edu"),
    ("location", "Location", "e.g. Boston, MA"),
    ("field", "Field", "e.g. Computer Science"),
    ("start_date", "Start", "YYYY-MM"),
    ("end_date", "End", "YYYY-MM"),
]


class EducationItem(SubItem):
    def __init__(self, node: dict, ctx: EditorContext, parent=None):
        super().__init__(node, kind.label(node), parent)
        self._ctx = ctx
        self.controls = ItemControls(ctx, kind.EDUCATION, node, None, self._show)
        self.add_header_widget(self.controls)
        self._fields: dict[str, QLineEdit] = {}
        for key, label, placeholder in FIELDS:
            field = QLineEdit(str(node.get(key) or ""))
            field.setPlaceholderText(placeholder)
            field.setStyleSheet(FIELD_STYLE)
            field.textChanged.connect(lambda text, k=key: self._on_edit(k, text))
            self._fields[key] = field
            self.add_body_row(label, field)

    def _show(self) -> None:
        for key, field in self._fields.items():
            set_text_quietly(field, str(self.node.get(key) or ""))

    def _on_edit(self, key: str, text: str) -> None:
        self.node[key] = text.strip()
        self.controls.update_state()
        self._ctx.changed()


class EducationEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        self._list = SubList(section.setdefault("items", []), ctx)
        for node in self._list.nodes:
            self._list.add_item(EducationItem(node, ctx))
        root.addWidget(self._list)
        add_btn = flat_link_btn("+ Add education")
        add_btn.clicked.connect(self._add_picker)
        root.addWidget(add_btn)

    def _add_picker(self) -> None:
        pool = self._ctx.origin.get("education") or []
        current = self._list.origin_ids()
        available = [(e["origin_id"], kind.label(e)) for e in pool if e["origin_id"] not in current]
        if not available:
            nothing_to_add(self, "All education entries are already included.")
            return
        edu_id = pick(self, "Add Education", available)
        row = next((e for e in pool if e["origin_id"] == edu_id), None)
        if row is not None:
            self._list.append(EducationItem(kind.node_from_origin(row), self._ctx))
