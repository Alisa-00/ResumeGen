"""
ui/wizard/template_picker.py
The resume editor's "Template:" combo. Opening an application reads only its
row, so until the popup opens the combo holds just the resume's current
template (from its document); the list is read from the database when the
popup opens. Picking emits ``picked(template_id)``.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox

DEFAULT_LABEL = "(profile/default)"


class TemplatePicker(QComboBox):
    picked = Signal(int)

    def __init__(self, list_templates: Callable[[], list[dict]], parent=None):
        super().__init__(parent)
        self._list_templates = list_templates
        self._current: int | None = None
        self._current_name = ""
        self.setMinimumWidth(220)
        self.setToolTip("The template this resume uses. ↺ Reset of the style and Refresh "
                        "follow the picked template.")
        self.activated.connect(self._on_activated)

    def show_current(self, style: dict) -> None:
        """Show the template a resume's ``style`` names (no database read)."""
        self._current = style.get("template_id")
        self._current_name = style.get("template_name") or ""
        self.blockSignals(True)
        self.clear()
        self.addItem(self._label(), userData=self._current)
        self.blockSignals(False)

    def _label(self) -> str:
        if self._current is None:
            return DEFAULT_LABEL
        return self._current_name or f"Template {self._current}"

    def load_choices(self) -> None:
        """Every template, the current one selected (kept even if deleted)."""
        self.blockSignals(True)
        self.clear()
        rows = self._list_templates()
        if self._current is None:
            self.addItem(DEFAULT_LABEL, userData=None)
        elif all(row["id"] != self._current for row in rows):
            self.addItem(f"{self._label()} (deleted)", userData=self._current)
        for row in rows:
            self.addItem(row["name"], userData=row["id"])
        self.setCurrentIndex(max(0, self.findData(self._current)))
        self.blockSignals(False)

    def showPopup(self) -> None:
        self.load_choices()
        super().showPopup()

    def _on_activated(self, index: int) -> None:
        template_id = self.itemData(index)
        if template_id is not None and template_id != self._current:
            self.picked.emit(template_id)
