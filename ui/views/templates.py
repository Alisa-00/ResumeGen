"""
ui/views/templates.py
Templates: the list of resume templates (New / Duplicate / Delete) and the
template editor (ui/template_editor/) for the selected one.

Edits stay in memory until Save. Leaving a template with unsaved changes
(another list item, another view, closing the window) asks Save / Discard /
Cancel. A new database shows one unsaved "Default — Clean Minimal" template,
created on its first Save.
"""

from __future__ import annotations

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from db.database import Database
from ui.template_editor import TemplateEditor
from ui.template_editor import model
from ui.template_editor.editor import CANCEL, DISCARD
from ui.widgets import section_title

LIST_WIDTH = 240
PLACEHOLDER, UNSAVED = "placeholder", "unsaved"  # list item keys besides template ids


class TemplatesView(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._switching = False
        self._item: QListWidgetItem | None = None  # the item whose template is in the editor

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_list())
        self.editor = TemplateEditor(db)
        self.editor.saved.connect(self._on_saved)
        root.addWidget(self.editor, 1)
        self._load()

    def _build_list(self) -> QWidget:
        side = QWidget()
        side.setFixedWidth(LIST_WIDTH)
        side.setStyleSheet("QWidget#TemplateSide { border-right: 1px solid #313244; }")
        side.setObjectName("TemplateSide")
        col = QVBoxLayout(side)
        col.setContentsMargins(12, 12, 12, 12)
        col.addWidget(section_title("Templates"))
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_current_changed)
        col.addWidget(self.list, 1)
        self.new_btn = QPushButton("+ New")
        self.new_btn.clicked.connect(self.new_template)
        self.duplicate_btn = QPushButton("Duplicate")
        self.duplicate_btn.clicked.connect(self.duplicate_template)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.clicked.connect(self.delete_template)
        for button in (self.new_btn, self.duplicate_btn, self.delete_btn):
            col.addWidget(button)
        return side

    # ── list ──────────────────────────────────────────────────────────

    def _load(self, select: object = None) -> None:
        """Fill the list from the database and select ``select`` (an id)."""
        self._switching = True
        try:
            self.list.clear()
            for row in self.db.get_templates():
                self._add_item(row["name"], row["id"])
            if self.list.count() == 0:
                self._add_item(model.DEFAULT_NAME, PLACEHOLDER)
        finally:
            self._switching = False
        keys = [self._key(self.list.item(i)) for i in range(self.list.count())]
        self._select(keys.index(select) if select in keys else 0)

    def _add_item(self, name: str, key: object) -> QListWidgetItem:
        item = QListWidgetItem(name or "(unnamed)")
        item.setData(Qt.ItemDataRole.UserRole, key)
        self.list.addItem(item)
        return item

    @staticmethod
    def _key(item: QListWidgetItem | None) -> object:
        return None if item is None else item.data(Qt.ItemDataRole.UserRole)

    def _select(self, row: int) -> None:
        """Select ``row`` and open its template (no unsaved-changes prompt)."""
        self._switching = True
        try:
            self.list.setCurrentRow(row)
        finally:
            self._switching = False
        self._open(self.list.currentItem())

    def _open(self, item: QListWidgetItem | None) -> None:
        self._item = item
        key = self._key(item)
        if key == PLACEHOLDER:
            self.editor.set_template(model.default_template(), stored=True)
        elif isinstance(key, int):
            self.editor.set_template(self._read(key), stored=True)

    def _read(self, template_id: int) -> dict:
        try:
            row = self.db.get_template(template_id)
        except ValueError as e:
            QMessageBox.warning(self, "Template damaged",
                                f"{e}\n\nIt opens with the default layout and the built-in "
                                "source; Save replaces the damaged data.")
            raw = self.db.fetch_one("SELECT * FROM resume_template WHERE id=?", (template_id,))
            row = {**raw, "layout": None, "files": None}
        return model.from_row(row or {})

    def _on_current_changed(self, current, previous) -> None:
        if self._switching or current is previous:
            return
        if not self._leave_item(self._item):
            self._switching = True
            try:
                self.list.setCurrentItem(previous)
            finally:
                self._switching = False
            return
        self._open(self.list.currentItem())

    def _leave_item(self, item: QListWidgetItem | None, can_cancel: bool = True) -> bool:
        """Ask about unsaved changes of ``item``'s template; drop an unsaved
        new template that was discarded. False: stay."""
        answer = self.editor.leave(can_cancel)
        if answer == CANCEL:
            return False
        if answer == DISCARD and self._key(item) == UNSAVED:
            self._switching = True
            try:
                self.list.takeItem(self.list.row(item))
            finally:
                self._switching = False
            self._item = None
        return True

    # ── actions ───────────────────────────────────────────────────────

    def _start_unsaved(self, tpl: dict) -> None:
        item = self._add_item(tpl["name"], UNSAVED)
        self._switching = True
        try:
            self.list.setCurrentItem(item)
        finally:
            self._switching = False
        self._item = item
        self.editor.set_template(tpl, stored=False)

    def new_template(self) -> None:
        if self._leave_item(self._item):
            self._start_unsaved(model.new_template())

    def duplicate_template(self) -> None:
        if self._leave_item(self._item):
            self._start_unsaved(model.duplicate(self.editor.template()))

    def delete_template(self) -> None:
        item = self.list.currentItem()
        key = self._key(item)
        if item is None or key == PLACEHOLDER:
            return
        answer = QMessageBox.question(
            self, "Delete template",
            f"Delete the template '{item.text()}'? Resumes keep the style they already "
            "use; the Settings default falls back to none.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        if isinstance(key, int):
            try:
                self.db.delete_template(key)
            except sqlite3.Error as e:
                QMessageBox.critical(self, "Not deleted", f"The template could not be deleted.\n\n{e}")
                return
        keys = [self._key(self.list.item(i)) for i in range(self.list.count())]
        row = self.list.row(item)
        del keys[row]
        self._load(select=keys[min(row, len(keys) - 1)] if keys else None)

    def _on_saved(self, template_id: int) -> None:
        """Relabel the saved item in place (the editor keeps its state). It may
        no longer be the current item: Save can be the answer to "leave?"."""
        item = self._item
        if item is not None:
            item.setText(self.editor.template()["name"])
            item.setData(Qt.ItemDataRole.UserRole, template_id)

    # ── leaving the view ──────────────────────────────────────────────

    def has_unsaved_changes(self) -> bool:
        return self.editor.is_dirty()

    def maybe_leave(self) -> bool:
        """Before another view or closing the window. False: stay."""
        return self._leave_item(self._item)

    def hideEvent(self, event) -> None:
        """Safety net for a hide nobody asked about (it can't be cancelled)."""
        if not event.spontaneous() and self.editor.is_dirty():
            self._leave_item(self._item, can_cancel=False)
        super().hideEvent(event)
