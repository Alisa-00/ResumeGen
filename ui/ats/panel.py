"""
ui/ats/panel.py
AtsPanel: the ATS findings, one row each (fail first), with what is wrong,
how to fix it and a Show button that jumps to the field. The checks that
passed are listed, collapsed, at the bottom.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ats import Finding, Report
from ats.rules import BY_ID
from ui.ats.bar import COLORS
from ui.widgets import CollapsiblePanel

GLYPHS = {"fail": "✕", "warn": "⚠"}
_TAG_STYLE = ("color: #a6adc8; font-size: 16px; border: 1px solid #45475a;"
              " border-radius: 3px; padding: 0 6px;")


class FindingRow(QFrame):
    """One finding: glyph, title, scope tag; message; how to fix; [Show]."""

    def __init__(self, finding: Finding, tag: str, hint: str, parent=None):
        super().__init__(parent)
        self.finding = finding
        self.setObjectName("FindingRow")
        color = COLORS[finding.severity]
        self.setStyleSheet(
            f"#FindingRow {{ background: #181825; border: 1px solid #313244;"
            f" border-left: 4px solid {color}; border-radius: 4px; }}"
            " QLabel { border: none; background: transparent; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(2)

        head = QHBoxLayout()
        head.setSpacing(8)
        glyph = QLabel(GLYPHS[finding.severity])
        glyph.setStyleSheet(f"color: {color}; font-size: 20px;")
        head.addWidget(glyph)
        title = QLabel(f"<b>{_escape(finding.title)}</b>")
        title.setStyleSheet("color: #cdd6f4; font-size: 20px;")
        head.addWidget(title, 1)
        self.tag = QLabel(tag)
        self.tag.setStyleSheet(_TAG_STYLE)
        head.addWidget(self.tag)
        self.show_btn = QPushButton("Show")
        self.show_btn.setVisible(finding.location is not None)
        self.show_btn.setStyleSheet("QPushButton { font-size: 18px; padding: 2px 12px;"
                                    " min-height: 0; }")
        head.addWidget(self.show_btn)
        root.addLayout(head)

        message = QLabel(finding.message)
        message.setWordWrap(True)
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setStyleSheet("color: #cdd6f4; font-size: 18px;")
        root.addWidget(message)
        self.hint = QLabel(f"How to fix: {hint}")
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setStyleSheet("color: #a6adc8; font-size: 16px;")
        root.addWidget(self.hint)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class AtsPanel(QWidget):
    show_requested = Signal(object)  # ats.Location

    def __init__(self, template_hint: str = "", parent=None):
        """``template_hint``: appended to template findings' hints (the resume
        editor says where to change the template)."""
        super().__init__(parent)
        self._template_hint = template_hint
        self._rows: list[FindingRow] = []
        self._passed: CollapsiblePanel | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll)

        self._body = QWidget()
        self._layout = QVBoxLayout(self._body)
        self._layout.setContentsMargins(12, 8, 12, 8)
        self._layout.setSpacing(6)
        self._scroll.setWidget(self._body)
        self._status = QLabel("Checking…")
        self._status.setStyleSheet("color: #a6adc8; font-size: 18px;")
        self._layout.addWidget(self._status)
        self._layout.addStretch()

    # ── public ────────────────────────────────────────────────────────

    def set_report(self, report: Report, template_name: str | None = None) -> None:
        """Rebuild the rows (there are few), keeping the scroll position."""
        scroll = self._scroll.verticalScrollBar().value()
        self._clear()
        if report.passed and not report.findings:
            self._status.setText("No problems found.")
        elif report.passed:
            self._status.setText("Passes. Warnings are worth a look:")
        else:
            self._status.setText("Not passing. Fix the problems marked ✕:")
        insert_at = self._layout.indexOf(self._status) + 1
        for finding in report.findings:
            row = FindingRow(finding, self._tag(finding, template_name), self._hint(finding))
            if finding.location is not None:
                row.show_btn.clicked.connect(
                    lambda _=False, loc=finding.location: self.show_requested.emit(loc))
            self._layout.insertWidget(insert_at, row)
            insert_at += 1
            self._rows.append(row)
        self._add_passed(report.passed_rules, insert_at)
        self._scroll.verticalScrollBar().setValue(scroll)

    def set_unknown(self, text: str) -> None:
        self._clear()
        self._status.setText(text)

    def rows(self) -> list[FindingRow]:
        return list(self._rows)

    def status_text(self) -> str:
        return self._status.text()

    # ── internal ──────────────────────────────────────────────────────

    @staticmethod
    def _tag(finding: Finding, template_name: str | None) -> str:
        if finding.scope == "content":
            return "Resume"
        return f"Template '{template_name}'" if template_name else "Template"

    def _hint(self, finding: Finding) -> str:
        if finding.scope == "template" and self._template_hint:
            return f"{finding.hint} {self._template_hint}"
        return finding.hint

    def _add_passed(self, rule_ids: tuple[str, ...], index: int) -> None:
        titles = [BY_ID[r].title if r in BY_ID else r for r in rule_ids]
        self._passed = CollapsiblePanel(f"Passed checks ({len(titles)})", collapsed=True)
        listing = QLabel("\n".join(f"✓ {t}" for t in titles) or "None")
        listing.setStyleSheet("color: #a6e3a1; font-size: 16px;")
        self._passed.set_content(listing)
        self._layout.insertWidget(index, self._passed)

    def _clear(self) -> None:
        for row in self._rows:
            self._layout.removeWidget(row)
            row.deleteLater()
        self._rows = []
        if self._passed is not None:
            self._layout.removeWidget(self._passed)
            self._passed.deleteLater()
            self._passed = None
