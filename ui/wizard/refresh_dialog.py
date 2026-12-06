"""
ui/wizard/refresh_dialog.py
"Refresh from library" confirmation: one row per item that changed in the
library AND was edited in this resume, with a per-item choice.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from resume.doc import Conflict

USE_LIBRARY = "Use library version"
KEEP_MINE = "Keep mine"


LONG_VALUE = 200  # characters shown of a long text value


def _summary(field: str, value) -> str:
    """One side of a conflicting field, short: a template's layout options and
    Typst source are summarized, never shown."""
    if field == "layout":
        return "layout options changed" if value else "default layout options"
    if field == "files":
        if isinstance(value, dict) and value:
            return f"template source changed ({len(value)} files)"
        return "built-in template source"
    if isinstance(value, (dict, list)):
        return f"{len(value)} entries"
    text = str(value or "")
    return text if len(text) <= LONG_VALUE else text[:LONG_VALUE] + "…"


def _describe(conflict: Conflict, values: dict) -> str:
    fields = conflict.changed_fields() or list(conflict.item_type.fields)
    if len(fields) == 1:
        return _summary(fields[0], values.get(fields[0]))
    return "\n".join(f"{f}: {_summary(f, values.get(f))}" for f in fields)


class RefreshDialog(QDialog):
    def __init__(self, conflicts: list[Conflict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Refresh from library")
        self.setMinimumSize(720, 420)
        root = QVBoxLayout(self)
        root.addWidget(QLabel(
            "These items changed in your library and were also edited in this resume.\n"
            "Choose which version the resume keeps. Reset (↺) will restore the library "
            "version either way."
        ))

        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        for col, title in enumerate(("Item", "Library", "This resume", "")):
            header = QLabel(f"<b>{title}</b>")
            grid.addWidget(header, 0, col)
        self._choices: list[QComboBox] = []
        for row, conflict in enumerate(conflicts, start=1):
            grid.addWidget(QLabel(conflict.label), row, 0)
            for col, values in ((1, conflict.library), (2, conflict.mine)):
                text = QLabel(_describe(conflict, values))
                text.setWordWrap(True)
                text.setFrameShape(QFrame.Shape.StyledPanel)
                grid.addWidget(text, row, col)
            choice = QComboBox()
            choice.addItems([USE_LIBRARY, KEEP_MINE])
            choice.setCurrentText(KEEP_MINE)
            grid.addWidget(choice, row, 3)
            self._choices.append(choice)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setRowStretch(len(conflicts) + 1, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(grid_host)
        root.addWidget(scroll, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def keep_mine(self) -> set[int]:
        """Indexes of the conflicts to keep the resume's version of."""
        return {i for i, c in enumerate(self._choices) if c.currentText() == KEEP_MINE}
