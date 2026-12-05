"""
ui/wizard/sections/projects.py
Projects editor: projects (reorder, add, remove) with editable name and text.
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QLineEdit, QTextEdit, QVBoxLayout, QWidget

from resume.sections import projects as kind
from ui.widgets import flat_link_btn
from ui.wizard.sections._common import (
    TEXT_STYLE,
    EditorContext,
    SubItem,
    SubList,
    nothing_to_add,
    pick,
    set_text_quietly,
)
from ui.wizard.sections._controls import ItemControls


class ProjectItem(SubItem):
    def __init__(self, node: dict, ctx: EditorContext, parent=None):
        super().__init__(node, node.get("name") or "", parent)
        self._ctx = ctx
        self._name = QLineEdit(node.get("name") or "")
        self._name.setStyleSheet(
            "QLineEdit { color: #cdd6f4; font-size: 18px; background: #141618;"
            " border: 1px solid #89b4fa; border-radius: 4px; padding: 2px 6px; }"
        )
        self._name.textChanged.connect(lambda text: self._on_edit("name", text))
        self.replace_header_label(self._name)
        self.controls = ItemControls(ctx, kind.PROJECT, node, None, self._show)
        self.add_header_widget(self.controls)

        for label, key in (("Link", "link"), ("Start", "start_date")):
            value = node.get(key) or ""
            if value:
                lbl = QLabel(str(value))
                lbl.setStyleSheet("color: #a6adc8; font-size: 16px;")
                lbl.setWordWrap(True)
                self.add_body_row(label, lbl)

        self._text = QTextEdit()
        self._text.setAcceptRichText(False)
        self._text.setPlainText(node.get("text") or "")
        self._text.setFixedHeight(120)
        self._text.setStyleSheet(TEXT_STYLE)
        self._text.textChanged.connect(lambda: self._on_edit("text", self._text.toPlainText()))
        self._body_layout.addWidget(self._text)

    def _show(self) -> None:
        set_text_quietly(self._name, self.node.get("name") or "")
        set_text_quietly(self._text, self.node.get("text") or "")

    def _on_edit(self, key: str, text: str) -> None:
        self.node[key] = text.strip()
        self.controls.update_state()
        self._ctx.changed()


class ProjectsEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        self._list = SubList(section.setdefault("items", []), ctx)
        for node in self._list.nodes:
            self._list.add_item(ProjectItem(node, ctx))
        root.addWidget(self._list)
        add_btn = flat_link_btn("+ Add project")
        add_btn.clicked.connect(self._add_picker)
        root.addWidget(add_btn)

    def _add_picker(self) -> None:
        pool = self._ctx.origin.get("projects") or []
        current = self._list.origin_ids()
        available = [(p["origin_id"], p.get("name") or "") for p in pool
                     if p["origin_id"] not in current]
        if not available:
            nothing_to_add(self, "All projects are already included.")
            return
        project_id = pick(self, "Add Project", available)
        row = next((p for p in pool if p["origin_id"] == project_id), None)
        if row is not None:
            self._list.append(ProjectItem(kind.node_from_origin(row), self._ctx))
