"""
ui/wizard/sections/_controls.py
ItemControls: the ↺ Reset and ⤴ Save to library buttons of one resume item.

Shown only while the item differs from its origin (library snapshot). Reset is
in memory: the node's own fields come back from origin, the item's widgets are
refreshed with signals blocked, and one change is reported (one render, one
deferred save). Save to library is delegated to the step (EditorContext.promote).
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from resume.sections import ItemType, diff, reset
from ui.wizard.sections._common import EditorContext

_BTN_STYLE = (
    "QPushButton { color: #a6adc8; background: transparent; border: none;"
    " font-size: 18px; min-height: 0; min-width: 0; }"
    "QPushButton:hover { color: #cdd6f4; }"
)


class ItemControls(QWidget):
    def __init__(
        self,
        ctx: EditorContext,
        item_type: ItemType,
        node: dict,
        parent_node: dict | None = None,
        on_reset: Callable[[], None] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._ctx = ctx
        self.item_type = item_type
        self.node = node
        self.parent_node = parent_node
        self._on_reset = on_reset

        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(2)
        self.reset_btn = self._button("↺", "Reset to the library version", self.reset)
        self.promote_btn = self._button("⤴", "Save to library", self.promote)
        hl.addWidget(self.reset_btn)
        hl.addWidget(self.promote_btn)
        self.promote_btn.setVisible(item_type.can_promote)
        self.update_state()

    def _button(self, text: str, tip: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setFixedSize(32, 32)
        btn.setFlat(True)
        btn.setToolTip(tip)
        btn.setStyleSheet(_BTN_STYLE)
        btn.clicked.connect(slot)
        return btn

    def is_modified(self) -> bool:
        return diff(self.item_type, self.node, self._ctx.origin, self.parent_node)

    def update_state(self) -> None:
        """Show the buttons only while the item differs from origin."""
        self.setVisible(self.is_modified())

    def reset(self) -> None:
        reset(self.item_type, self.node, self._ctx.origin, self.parent_node)
        if self._on_reset:
            self._on_reset()
        self.update_state()
        self._ctx.changed()

    def promote(self) -> None:
        self._ctx.promote(self.item_type, self.node, self.parent_node)
        self.update_state()
