"""
ui/wizard/sections/_common.py
Layout pieces shared by the per-section resume editors: section rows and list,
the item sub-list with reorder / remove, the picker dialog, and EditorContext.

An editor is built from ``(section, ctx)``: it binds its widgets to the
section dict (part of the document's ``main``) and writes edits straight into
it, then calls ``ctx.changed()``. The origin (library snapshot) is read through
``ctx.origin`` at use time, never cached, so a Refresh can replace it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from resume.sections import ItemType
from ui.widgets import check_box, small_danger_btn

ARROW_STYLE = (
    "QPushButton { font-size: 22px; color: #89b4fa;"
    " background-color: #313244; border-radius: 6px; border: none;"
    " min-height: 0; min-width: 0; }"
    "QPushButton:hover { background-color: #45475a; }"
)
FIELD_STYLE = (
    "QLineEdit { background: #141618; border: 1px solid #89b4fa;"
    " border-radius: 4px; padding: 4px 8px; }"
)
TEXT_STYLE = (
    "QTextEdit { background: #141618; border: 2px solid #89b4fa;"
    " border-radius: 4px; padding: 4px 8px; }"
)
ROW_LABEL_STYLE = (
    "color: #a6adc8; font-size: 18px;"
    " border: 1px solid #313244; border-radius: 3px; padding: 4px 6px;"
)


@dataclass
class EditorContext:
    """What a section editor needs from the step: the document's origin,
    a change notification, and "Save to library"."""

    doc: dict
    changed: Callable[[], None]
    # (item type, node, parent) -> True when the library was updated
    promote: Callable[[ItemType, dict, dict | None], bool]

    @property
    def origin(self) -> dict:
        return self.doc["origin"]


# ── layout helpers ───────────────────────────────────────────────────────


def reorder_layout(layout, items: list) -> None:
    """Remove all items from layout then reinsert in current list order."""
    for item in items:
        layout.removeWidget(item)
    for i, item in enumerate(items):
        layout.insertWidget(i, item)


def toggle_expand(btn: QPushButton, body: QWidget, expanded: str, collapsed: str) -> None:
    """Toggle body visibility and update btn text accordingly."""
    visible = not body.isVisible()
    body.setVisible(visible)
    btn.setText(expanded if visible else collapsed)


def arrow_buttons(layout, owner, up: Signal, down: Signal) -> None:
    """Add the ▲ ▼ reorder buttons; each emits ``signal(owner)``."""
    for arrow, sig in (("▲", up), ("▼", down)):
        btn = QPushButton(arrow)
        btn.setFixedSize(48, 48)
        btn.setFlat(True)
        btn.setStyleSheet(ARROW_STYLE)
        btn.clicked.connect(lambda _=None, s=sig: s.emit(owner))
        layout.addWidget(btn)


def row_label(text: str, width: int = 100) -> QLabel:
    lbl = QLabel(text)
    lbl.setFixedWidth(width)
    lbl.setStyleSheet(ROW_LABEL_STYLE)
    return lbl


def set_text_quietly(widget, text: str) -> None:
    """Set a QLineEdit / QTextEdit without emitting change signals."""
    widget.blockSignals(True)
    if hasattr(widget, "setPlainText"):
        widget.setPlainText(text)
    else:
        widget.setText(text)
    widget.blockSignals(False)


def nothing_to_add(parent: QWidget, message: str) -> None:
    QMessageBox.information(parent.window(), "Nothing to add", message)


# ── picker dialog ────────────────────────────────────────────────────────


class PickerDialog(QDialog):
    def __init__(self, title: str, items: list[tuple[object, str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)
        self._list = QListWidget()
        for key, label in items:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self._list.addItem(item)
        layout.addWidget(self._list)
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def selected_id(self):
        item = self._list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None


def pick(parent: QWidget, title: str, items: list[tuple[object, str]]):
    """Run a PickerDialog; the chosen key, or None."""
    dlg = PickerDialog(title, items, parent)
    if dlg.exec() == QDialog.DialogCode.Accepted:
        return dlg.selected_id()
    return None


# ── sub-items ────────────────────────────────────────────────────────────


class SubItem(QWidget):
    """Collapsible item: ▲▼, header, [controls], ▶ Edit, remove. ``node`` is
    the main dict this widget edits."""

    removed = Signal(object)
    moved_up = Signal(object)
    moved_down = Signal(object)

    def __init__(self, node: dict, header_text: str, parent=None):
        super().__init__(parent)
        self.node = node

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 2)
        root.setSpacing(0)

        hdr = QWidget()
        hdr.setStyleSheet(
            "QWidget { background: #252535; border: 1px solid #313244; border-radius: 3px; }"
        )
        self._header_layout = hl = QHBoxLayout(hdr)
        hl.setContentsMargins(8, 4, 8, 4)
        hl.setSpacing(6)
        arrow_buttons(hl, self, self.moved_up, self.moved_down)

        self.header_label = QLabel(header_text)
        self.header_label.setStyleSheet("color: #cdd6f4; font-size: 18px;")
        hl.addWidget(self.header_label, 1)

        self._expand_btn = QPushButton("▶ Edit")
        self._expand_btn.setFixedHeight(48)
        self._expand_btn.setFlat(True)
        self._expand_btn.setStyleSheet(
            "QPushButton { color: #89b4fa; font-size: 20px; padding: 0 8px;"
            " background: transparent; border: none; min-height: 0; }"
            "QPushButton:hover { color: #74c7ec; }"
        )
        self._expand_btn.clicked.connect(self._toggle)
        hl.addWidget(self._expand_btn)

        rm = small_danger_btn()
        rm.clicked.connect(lambda: self.removed.emit(self))
        hl.addWidget(rm)

        self._body = QWidget()
        self._body.setStyleSheet(
            "QWidget { background: #181825; border: 1px solid #313244;"
            " border-top: none; border-radius: 0 0 3px 3px; }"
        )
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(12, 8, 12, 8)
        self._body_layout.setSpacing(6)
        self._body.setVisible(False)

        root.addWidget(hdr)
        root.addWidget(self._body)

    def add_header_widget(self, widget: QWidget) -> None:
        """Insert before ▶ Edit and the remove button."""
        self._header_layout.insertWidget(self._header_layout.count() - 2, widget)

    def replace_header_label(self, widget: QWidget) -> None:
        self._header_layout.replaceWidget(self.header_label, widget)
        self.header_label.deleteLater()

    def _toggle(self):
        toggle_expand(self._expand_btn, self._body, "▼ Edit", "▶ Edit")

    def expand(self) -> None:
        """Open the body (no-op when it is already open)."""
        if self._body.isHidden():
            self._body.setVisible(True)
            self._expand_btn.setText("▼ Edit")

    def add_body_row(self, label: str, widget: QWidget) -> None:
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setFixedWidth(90)
        lbl.setStyleSheet("color: #a6adc8; font-size: 16px;")
        row.addWidget(lbl)
        row.addWidget(widget, 1)
        self._body_layout.addLayout(row)


class SubList(QWidget):
    """Reorderable, removable list of item widgets bound to ``nodes`` (a list
    inside the document): every move or removal is mirrored into it."""

    def __init__(self, nodes: list[dict], ctx: EditorContext, spacing: int = 3, parent=None):
        super().__init__(parent)
        self.nodes = nodes
        self._ctx = ctx
        self._items: list[QWidget] = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)

    def add_item(self, item: QWidget) -> None:
        """Show an item whose node is already in ``nodes``."""
        item.removed.connect(self._remove)
        item.moved_up.connect(lambda i: self._move(i, -1))
        item.moved_down.connect(lambda i: self._move(i, +1))
        self._items.append(item)
        self._layout.addWidget(item)

    def append(self, item: QWidget) -> None:
        """Add a new node + its widget at the end, and notify."""
        self.nodes.append(item.node)
        self.add_item(item)
        self._ctx.changed()

    def item_widgets(self) -> list[QWidget]:
        return list(self._items)

    def origin_ids(self) -> set:
        return {n.get("origin_id") for n in self.nodes if n.get("origin_id") is not None}

    def _sync(self) -> None:
        self.nodes[:] = [i.node for i in self._items]

    def _remove(self, item: QWidget) -> None:
        self._items.remove(item)
        self._layout.removeWidget(item)
        item.deleteLater()
        self._sync()
        self._ctx.changed()

    def _move(self, item: QWidget, delta: int) -> None:
        idx = self._items.index(item)
        new = idx + delta
        if new < 0 or new >= len(self._items):
            return
        self._items[idx], self._items[new] = self._items[new], self._items[idx]
        reorder_layout(self._layout, self._items)
        self._sync()
        self._ctx.changed()


# ── section rows ─────────────────────────────────────────────────────────


class SectionRow(QWidget):
    """One resume section: ▲▼, title, enabled checkbox, ▶ Edit, editor body.
    Writes the checkbox into ``section["enabled"]``."""

    toggled = Signal()
    move_up = Signal()
    move_down = Signal()

    def __init__(self, section: dict, title: str, content_widget: QWidget, parent=None):
        super().__init__(parent)
        self.section = section
        self.key = section.get("kind")
        self._content_widget = content_widget

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 2)
        root.setSpacing(0)

        hdr = QWidget()
        hdr.setStyleSheet(
            "QWidget { background: #1e1e2e; border: 1px solid #313244; border-radius: 4px; }"
        )
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(8, 6, 10, 6)
        hl.setSpacing(6)

        for arrow, sig in (("▲", self.move_up), ("▼", self.move_down)):
            btn = QPushButton(arrow)
            btn.setFixedSize(48, 48)
            btn.setStyleSheet(ARROW_STYLE)
            btn.clicked.connect(sig)
            hl.addWidget(btn)

        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 20px; color: #cdd6f4;")
        hl.addWidget(lbl, 1)

        self.checkbox = check_box()
        self.checkbox.setChecked(bool(section.get("enabled")))
        self.checkbox.setStyleSheet("QCheckBox { border: none; }")
        hl.addWidget(self.checkbox)

        self._expand_btn = QPushButton("▶ Edit")
        self._expand_btn.setFlat(True)
        self._expand_btn.clicked.connect(self._toggle)
        hl.addWidget(self._expand_btn)

        self._body = QFrame()
        self._body.setStyleSheet(
            "QFrame { background: #181825; border: 1px solid #313244;"
            " border-top: none; border-radius: 0 0 4px 4px; }"
        )
        bl = QVBoxLayout(self._body)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(6)
        bl.addWidget(content_widget)
        self._body.setVisible(False)

        root.addWidget(hdr)
        root.addWidget(self._body)

        # wire the checkbox after all widgets are constructed
        self.checkbox.stateChanged.connect(self._on_check_changed)
        self._on_check_changed(notify=False)

    @property
    def content(self) -> QWidget:
        return self._content_widget

    def _toggle(self):
        if not self.checkbox.isChecked():
            return
        toggle_expand(self._expand_btn, self._body, "▼ Edit", "▶ Edit")

    def is_expanded(self) -> bool:
        return self._body.isVisible()

    def expand(self) -> None:
        """Open the editor body of an enabled section (no-op when open)."""
        if self.checkbox.isChecked() and self._body.isHidden():
            self._body.setVisible(True)
            self._expand_btn.setText("▼ Edit")

    def _on_check_changed(self, *_args, notify: bool = True):
        enabled = self.checkbox.isChecked()
        self.section["enabled"] = enabled
        if not enabled and self._body.isVisible():
            self._body.setVisible(False)
            self._expand_btn.setText("▶ Edit")
        color = "#89b4fa" if enabled else "#45475a"
        hover = "#74c7ec" if enabled else "#45475a"
        self._expand_btn.setStyleSheet(
            f"QPushButton {{ color: {color}; font-size: 20px; padding: 0 6px;"
            f" background: transparent; border: none; min-height: 0; }}"
            f"QPushButton:hover {{ color: {hover}; }}"
        )
        if notify:
            self.toggled.emit()

    def is_enabled(self) -> bool:
        return self.checkbox.isChecked()


class SectionList(QWidget):
    order_changed = Signal()
    toggle_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[SectionRow] = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(4)
        self._layout.addStretch()

    def add_section(self, row: SectionRow) -> None:
        row.toggled.connect(self.toggle_changed)
        row.move_up.connect(lambda r=row: self._move(r, -1))
        row.move_down.connect(lambda r=row: self._move(r, +1))
        self._rows.append(row)
        self._layout.insertWidget(self._layout.count() - 1, row)

    def clear(self) -> None:
        for row in self._rows:
            self._layout.removeWidget(row)
            row.deleteLater()
        self._rows = []

    def rows(self) -> list[SectionRow]:
        return list(self._rows)

    def _move(self, row: SectionRow, delta: int) -> None:
        idx = self._rows.index(row)
        new = idx + delta
        if new < 0 or new >= len(self._rows):
            return
        self._rows[idx], self._rows[new] = self._rows[new], self._rows[idx]
        reorder_layout(self._layout, self._rows)
        self.order_changed.emit()

    def get_order(self) -> list[str]:
        return [r.key for r in self._rows]

    def get_enabled(self) -> dict[str, bool]:
        return {r.key: r.is_enabled() for r in self._rows}

    def get_content(self, key: str) -> QWidget | None:
        return next((r.content for r in self._rows if r.key == key), None)
