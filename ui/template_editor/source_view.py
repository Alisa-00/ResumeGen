"""
ui/template_editor/source_view.py
The Source tab: the template's Typst files. The built-in source is shown
read-only until "Customize source" copies it into the template; "Revert to
built-in" drops the copy. Edits write into the editor's in-memory template
dict (``files``) and emit ``changed``. A failed render shows its message,
hints and a clickable file:line in the error strip under the editor.
"""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase, QKeyEvent, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pdf.typst_engine import parse_error
from templates.files import ENTRY, builtin_files, ordered_names, validate_files

BUILTIN_NOTE = "Uses the built-in layout (read-only)."
CUSTOM_NOTE = "This template has its own source."
TAB = "  "  # what the Tab key inserts


class CodeEdit(QPlainTextEdit):
    """Monospace, no wrapping, Tab inserts two spaces."""

    def __init__(self, parent=None):
        super().__init__(parent)
        family = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        self.setStyleSheet(f'QPlainTextEdit {{ font-family: "{family}"; font-size: 18px; }}')
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * len(TAB))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Tab and not self.isReadOnly():
            self.insertPlainText(TAB)
            return
        super().keyPressEvent(event)


class SourceView(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tpl: dict = {}
        self._builtin: dict[str, str] | None = None
        self._current = ENTRY
        self._cursors: dict[str, tuple[int, int]] = {}  # file -> (position, scroll)
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        root.addLayout(self._banner_row())
        root.addLayout(self._file_row())
        self.name_error = QLabel()
        self.name_error.setStyleSheet("color: #f38ba8; font-size: 18px;")
        self.name_error.hide()
        root.addWidget(self.name_error)
        self.editor = CodeEdit()
        self.editor.textChanged.connect(self._on_text)
        root.addWidget(self.editor, 1)
        self.error_strip = QLabel()
        self.error_strip.setWordWrap(True)
        self.error_strip.setTextFormat(Qt.TextFormat.RichText)
        self.error_strip.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.error_strip.setStyleSheet("color: #f38ba8; font-size: 18px; background: #181825;"
                                       " border: 1px solid #f38ba8; border-radius: 4px;"
                                       " padding: 6px;")
        self.error_strip.linkActivated.connect(self._on_link)
        self.error_strip.hide()
        root.addWidget(self.error_strip)

    # ── build ─────────────────────────────────────────────────────────

    def _banner_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.banner = QLabel(BUILTIN_NOTE)
        self.banner.setStyleSheet("color: #a6adc8; font-size: 18px;")
        row.addWidget(self.banner, 1)
        self.customize_btn = QPushButton("Customize source")
        self.customize_btn.clicked.connect(self.customize)
        row.addWidget(self.customize_btn)
        self.revert_btn = QPushButton("Revert to built-in")
        self.revert_btn.clicked.connect(lambda: self.revert_to_builtin())
        row.addWidget(self.revert_btn)
        return row

    def _file_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.file_combo = QComboBox()
        self.file_combo.setMinimumWidth(220)
        self.file_combo.currentTextChanged.connect(self._on_file_picked)
        row.addWidget(self.file_combo)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("file name, e.g. parts/header.typ")
        self.name_edit.returnPressed.connect(lambda: self.add_file(self.name_edit.text()))
        row.addWidget(self.name_edit, 1)
        self.add_btn = QPushButton("+ File")
        self.add_btn.clicked.connect(lambda: self.add_file(self.name_edit.text()))
        self.rename_btn = QPushButton("Rename")
        self.rename_btn.clicked.connect(lambda: self.rename_file(self.name_edit.text()))
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.clicked.connect(self.delete_file)
        for button in (self.add_btn, self.rename_btn, self.delete_btn):
            row.addWidget(button)
        return row

    # ── state ─────────────────────────────────────────────────────────

    def set_template(self, tpl: dict) -> None:
        """Show ``tpl`` (the editor's dict, edited in place from now on)."""
        self._tpl = tpl
        self._cursors = {}
        self._current = ENTRY
        self.clear_error()
        self._refresh()

    def customized(self) -> bool:
        return bool(self._tpl.get("files"))

    def files(self) -> dict[str, str]:
        """The files shown: the template's own, else the built-in (read-only)."""
        if self.customized():
            return self._tpl["files"]
        if self._builtin is None:
            self._builtin = builtin_files()
        return self._builtin

    def current_file(self) -> str:
        return self._current

    def _refresh(self) -> None:
        """Rebuild the banner, buttons and selector, then show the current file."""
        custom = self.customized()
        self.banner.setText(CUSTOM_NOTE if custom else BUILTIN_NOTE)
        self.customize_btn.setVisible(not custom)
        self.revert_btn.setVisible(custom)
        for widget in (self.name_edit, self.add_btn, self.rename_btn, self.delete_btn):
            widget.setEnabled(custom)
        self.editor.setReadOnly(not custom)
        self._set_name_error("")
        files = self.files()
        if self._current not in files:
            self._current = ENTRY
        self._loading = True
        try:
            self.file_combo.clear()
            self.file_combo.addItems(ordered_names(files))
            self.file_combo.setCurrentText(self._current)
        finally:
            self._loading = False
        self._show_file(self._current)

    def _show_file(self, name: str) -> None:
        position, scroll = self._cursors.get(name, (0, 0))
        self._loading = True
        try:
            self.editor.setPlainText(self.files().get(name, ""))
        finally:
            self._loading = False
        cursor = self.editor.textCursor()
        cursor.setPosition(min(position, len(self.editor.toPlainText())))
        self.editor.setTextCursor(cursor)
        self.editor.verticalScrollBar().setValue(scroll)
        self._current = name

    def _remember_cursor(self) -> None:
        self._cursors[self._current] = (self.editor.textCursor().position(),
                                        self.editor.verticalScrollBar().value())

    # ── edits ─────────────────────────────────────────────────────────

    def _on_text(self) -> None:
        if self._loading or not self.customized():
            return
        self._tpl["files"][self._current] = self.editor.toPlainText()
        self.changed.emit()

    def _on_file_picked(self, name: str) -> None:
        if self._loading or not name or name == self._current:
            return
        self._remember_cursor()
        self._show_file(name)

    def select_file(self, name: str) -> None:
        if name in self.files():
            self.file_combo.setCurrentText(name)

    def customize(self) -> None:
        """Copy the built-in source into the template (editable from now on)."""
        if self.customized():
            return
        self._remember_cursor()
        self._tpl["files"] = builtin_files()
        self._refresh()
        self.changed.emit()

    def revert_to_builtin(self, confirm: bool = True) -> bool:
        if not self.customized():
            return False
        if confirm:
            answer = QMessageBox.question(
                self, "Revert to built-in",
                "Use the built-in layout again? This template's own source is discarded "
                "(until you Save, Revert in the header brings it back).",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return False
        self._remember_cursor()
        self._tpl["files"] = None
        self._refresh()
        self.changed.emit()
        return True

    def _try(self, files: dict) -> str:
        """The validation error for ``files`` ('' when they are valid)."""
        try:
            validate_files(files)
        except ValueError as e:
            return str(e)
        return ""

    def add_file(self, name: str) -> str:
        """Add an empty file and open it. Returns the error shown ('' on success)."""
        name = (name or "").strip()
        files = self._tpl.get("files") or {}
        error = (f"{name} already exists." if name in files
                 else self._try({**files, name: ""}) if self.customized()
                 else "Customize the source first.")
        if not self._set_name_error(error):
            return error
        files[name] = ""
        self._remember_cursor()
        self._current = name
        self.name_edit.clear()
        self._refresh()
        self.changed.emit()
        return ""

    def rename_file(self, new: str) -> str:
        """Rename the open file. Returns the error shown ('' on success)."""
        new, old = (new or "").strip(), self._current
        files = self._tpl.get("files") or {}
        renamed = {(new if k == old else k): v for k, v in files.items()}
        error = ("main.typ is the entry file and can't be renamed." if old == ENTRY
                 else f"{new} already exists." if new in files
                 else self._try(renamed))
        if not self._set_name_error(error):
            return error
        self._remember_cursor()
        files.clear()
        files.update(renamed)
        self._cursors[new] = self._cursors.pop(old, (0, 0))
        self._current = new
        self.name_edit.clear()
        self._refresh()
        self.changed.emit()
        return ""

    def delete_file(self) -> str:
        """Delete the open file (not main.typ). Returns the error shown."""
        name = self._current
        error = ("main.typ is the entry file and can't be deleted." if name == ENTRY
                 else "" if self.customized() else "Customize the source first.")
        if not self._set_name_error(error):
            return error
        del self._tpl["files"][name]
        self._cursors.pop(name, None)
        self._current = ENTRY
        self._refresh()
        self.changed.emit()
        return ""

    def _set_name_error(self, error: str) -> bool:
        """Show (or hide) the inline error; True when there is none."""
        self.name_error.setText(error)
        self.name_error.setVisible(bool(error))
        return not error

    # ── errors ────────────────────────────────────────────────────────

    def show_error(self, text: str) -> None:
        """Show a failed render: message, hints and the first error's file:line
        (a link when that file is in the selector)."""
        info = parse_error(text)
        parts = [f"<b>Error:</b> {html.escape(info.message)}"]
        parts += [f"hint: {html.escape(h)}" for h in info.hints]
        if info.file is not None:
            where = html.escape(f"{info.file}:{info.line}")
            if info.file in self.files():
                where = (f'<a href="goto:{html.escape(info.file)}:{info.line}:{info.column}"'
                         f' style="color: #89b4fa;">{where}</a>')
            parts.append(f"at {where}")
        self.error_strip.setText("<br>".join(parts))
        self.error_strip.show()

    def clear_error(self) -> None:
        self.error_strip.clear()
        self.error_strip.hide()

    def error_text(self) -> str:
        return self.error_strip.text() if self.error_strip.isVisibleTo(self) else ""

    def _on_link(self, href: str) -> None:
        _scheme, file, line, column = href.rsplit(":", 3)
        self.goto(file, int(line), int(column))

    def goto(self, file: str, line: int, column: int = 0) -> None:
        """Open ``file`` with the cursor on ``line`` (1-based), ``column`` (0-based)."""
        self.select_file(file)
        block = self.editor.document().findBlockByNumber(max(0, line - 1))
        cursor = QTextCursor(block)
        cursor.movePosition(QTextCursor.MoveOperation.Right, n=min(column, block.length() - 1))
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)
