"""
ui/wizard/sections/keywords.py
Skills / keywords editor: add via the combo, remove by clicking a chip.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.wizard.sections._common import EditorContext

_CHIPS_STYLE = """
    QListWidget { background: transparent; border: none; }
    QListWidget::item { background: #313244; color: #cdd6f4;
        border-radius: 10px; padding: 4px 12px; }
    QListWidget::item:hover { background: #f38ba8; color: #1e1e2e; }
"""


class KeywordsEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        self._items: list[dict] = section.setdefault("items", [])

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(4)

        pick_row = QHBoxLayout()
        self._combo = QComboBox()
        self._combo.setFixedWidth(220)
        self._combo.currentIndexChanged.connect(self._on_pick)
        pick_row.addWidget(self._combo)
        pick_row.addStretch()
        root.addLayout(pick_row)

        self._list = QListWidget()
        self._list.setFlow(QListWidget.Flow.LeftToRight)
        self._list.setWrapping(True)
        self._list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setSpacing(4)
        self._list.setStyleSheet(_CHIPS_STYLE)
        self._list.itemClicked.connect(self._on_chip_clicked)
        root.addWidget(self._list)

        for node in self._items:
            self._add_chip(node)
        self._refresh_combo()
        self._relax_height()

    def _active_ids(self) -> set:
        return {k.get("origin_id") for k in self._items}

    def _refresh_combo(self) -> None:
        active = self._active_ids()
        self._combo.blockSignals(True)
        self._combo.clear()
        self._combo.addItem("— add keyword —", userData=None)
        for kw in sorted(self._ctx.origin.get("keywords") or [], key=lambda k: k["name"]):
            if kw["origin_id"] not in active:
                self._combo.addItem(kw["name"], userData=kw["origin_id"])
        self._combo.blockSignals(False)

    def _on_pick(self, index: int) -> None:
        kw_id = self._combo.itemData(index)
        if kw_id is None:
            return
        kw = next(k for k in self._ctx.origin.get("keywords") or [] if k["origin_id"] == kw_id)
        node = {"origin_id": kw_id, "name": kw["name"]}
        self._items.append(node)
        self._add_chip(node)
        self._refresh_combo()
        self._combo.setCurrentIndex(0)
        self._ctx.changed()

    def _add_chip(self, node: dict) -> None:
        item = QListWidgetItem(f"{node.get('name') or ''}  ×")
        self._list.addItem(item)
        self._relax_height()

    def _on_chip_clicked(self, item: QListWidgetItem) -> None:
        row = self._list.row(item)
        del self._items[row]
        self._list.takeItem(row)
        self._refresh_combo()
        self._relax_height()
        self._ctx.changed()

    def _relax_height(self) -> None:
        count = self._list.count()
        row_h = self._list.sizeHintForRow(0) if count > 0 else 36
        self._list.setFixedHeight(row_h + 4 if count == 0 else self._list.sizeHint().height())
