"""
ui/wizard/sections/languages.py
Languages editor: languages (reorder, add from the library, remove) with an
editable proficiency.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from resume.sections import languages as kind
from ui.widgets import flat_link_btn, small_danger_btn
from ui.wizard.sections._common import (
    EditorContext,
    SubList,
    arrow_buttons,
    nothing_to_add,
    pick,
    row_label,
    set_text_quietly,
)
from ui.wizard.sections._controls import ItemControls


class LanguageRow(QWidget):
    """▲▼, the language name, proficiency field, controls, remove."""

    removed = Signal(object)
    moved_up = Signal(object)
    moved_down = Signal(object)

    def __init__(self, node: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self.node = node
        self._ctx = ctx
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        arrow_buttons(root, self, self.moved_up, self.moved_down)
        root.addWidget(row_label(f"{node.get('name') or ''}:", 120))

        self._level = QLineEdit(node.get("proficiency_level") or "")
        self._level.setPlaceholderText("e.g. Native, Full Professional Proficiency")
        self._level.setStyleSheet(
            "QLineEdit { background: #141618; border: 1px solid #89b4fa;"
            " border-radius: 4px; padding: 4px 8px; color: #cdd6f4; }"
        )
        self._level.textChanged.connect(self._on_edit)
        root.addWidget(self._level, 1)

        self.controls = ItemControls(ctx, kind.LANGUAGE, node, None, self._show)
        root.addWidget(self.controls)
        rm = small_danger_btn()
        rm.clicked.connect(lambda: self.removed.emit(self))
        root.addWidget(rm)

    def _show(self) -> None:
        set_text_quietly(self._level, self.node.get("proficiency_level") or "")

    def _on_edit(self, text: str) -> None:
        self.node["proficiency_level"] = text.strip()
        self.controls.update_state()
        self._ctx.changed()


class LanguagesEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        self._list = SubList(section.setdefault("items", []), ctx, spacing=4)
        for node in self._list.nodes:
            self._list.add_item(LanguageRow(node, ctx))
        root.addWidget(self._list)
        add_btn = flat_link_btn("+ Add language")
        add_btn.clicked.connect(self._add_picker)
        root.addWidget(add_btn)

    def _add_picker(self) -> None:
        pool = self._ctx.origin.get("languages") or []
        current = self._list.origin_ids()
        available = [(l["origin_id"], l.get("name") or "") for l in pool
                     if l["origin_id"] not in current]
        if not available:
            nothing_to_add(self, "All languages from your profile are already included.")
            return
        lang_id = pick(self, "Add Language", available)
        row = next((l for l in pool if l["origin_id"] == lang_id), None)
        if row is not None:
            self._list.append(LanguageRow(kind.node_from_origin(row), self._ctx))
