"""
ui/ats/bar.py
AtsBar: the one-line ATS verdict under an editor's header (pass / warn / fail).
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
)

from ats import Report

COLORS = {
    "pass": "#a6e3a1",
    "warn": "#f9e2af",
    "fail": "#f38ba8",
    "unknown": "#6c7086",
}
DIMMED = 0.55  # opacity of the previous result while a new one is computed
UNKNOWN_TEXT = "Not checked: preview failed"
DEEP_TEXT = "Deep check"


def summary(report: Report) -> tuple[str, str]:
    """(state, text) for a report."""
    fails, warnings = report.fails, report.warnings
    if fails:
        titles = " · ".join(dict.fromkeys(f.title for f in fails[:2]))
        noun = "problem" if len(fails) == 1 else "problems"
        return "fail", f"✕ Not passing: {len(fails)} {noun} · {titles}"
    if warnings:
        noun = "warning" if len(warnings) == 1 else "warnings"
        return "warn", f"⚠ Passes with {len(warnings)} {noun}"
    count = len(report.passed_rules)
    return "pass", f"✓ ATS check passed · {count} check{'s' if count != 1 else ''}"


class AtsBar(QFrame):
    toggled = Signal(bool)  # Details shown / hidden
    deep_requested = Signal()  # the user asked for the deep tier (ui/render_loop.py)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AtsBar")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(36)
        self.setStyleSheet("#AtsBar { background: #1e1e2e; border-bottom: 1px solid #313244; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 2, 8, 2)
        layout.setSpacing(8)

        self._label = QLabel()
        self._label.setMinimumWidth(1)  # clip instead of widening the window
        self._effect = QGraphicsOpacityEffect(self._label)
        self._effect.setOpacity(1.0)
        self._label.setGraphicsEffect(self._effect)
        layout.addWidget(self._label, 1)

        self._details = QPushButton()
        self._details.setFlat(True)
        self._details.setCheckable(True)
        self._details.setStyleSheet(
            "QPushButton { color: #89b4fa; font-size: 20px; padding: 0 8px; border: none;"
            " background: transparent; min-height: 0; }"
            "QPushButton:hover { color: #74c7ec; }"
        )
        self._details.toggled.connect(self._on_toggled)
        self._deep = QPushButton(DEEP_TEXT)
        self._deep.setFlat(True)
        self._deep.setToolTip("Also render the template with stress-test variants and check "
                              "the rendered pages (takes a moment). Results last until the "
                              "next change.")
        self._deep.setStyleSheet(
            "QPushButton { color: #a6adc8; font-size: 18px; padding: 0 8px; border: none;"
            " background: transparent; min-height: 0; }"
            "QPushButton:hover { color: #cdd6f4; }"
            "QPushButton:disabled { color: #6c7086; }"
        )
        self._deep.clicked.connect(self.deep_requested.emit)
        layout.addWidget(self._deep)
        layout.addWidget(self._details)
        self._on_toggled(False, notify=False)

        self._state = "unknown"
        self._text = ""
        self._show("unknown", "Checking…", checking=False)

    # ── public ────────────────────────────────────────────────────────

    def set_report(self, report: Report | None, checking: bool = False) -> None:
        """Show ``report`` (None: not checked). ``checking``: a newer report is
        being computed, so the result is dimmed."""
        if report is None:
            self._show("unknown", UNKNOWN_TEXT, checking)
        else:
            self._show(*summary(report), checking)

    def set_unknown(self, text: str = UNKNOWN_TEXT) -> None:
        self._show("unknown", text, checking=False)

    def set_checking(self, checking: bool) -> None:
        """Dim (or restore) the current result while a new one is computed."""
        self._show(self._state, self._text, checking)

    def state(self) -> str:
        """"pass", "warn", "fail" or "unknown"."""
        return self._state

    def text(self) -> str:
        return self._label.text()

    def is_checking(self) -> bool:
        return self._effect.opacity() < 1.0

    def set_deep_running(self, running: bool) -> None:
        self._deep.setEnabled(not running)
        self._deep.setText("Deep check running…" if running else DEEP_TEXT)

    def deep_button(self) -> QPushButton:
        return self._deep

    def set_details_open(self, show: bool) -> None:
        self._details.setChecked(show)

    def details_open(self) -> bool:
        return self._details.isChecked()

    # ── internal ──────────────────────────────────────────────────────

    def _show(self, state: str, text: str, checking: bool) -> None:
        """Update only what changed: this runs on every keystroke (dimming),
        and a style sheet change re-polishes the label."""
        if state != self._state or not self._label.styleSheet():
            self._label.setStyleSheet(f"color: {COLORS[state]}; font-size: 20px; border: none;")
        if text != self._text:
            self._label.setToolTip(text)
        self._state, self._text = state, text
        shown = text + (" · checking…" if checking else "")
        if shown != self._label.text():
            self._label.setText(shown)
        opacity = DIMMED if checking else 1.0
        if opacity != self._effect.opacity():
            self._effect.setOpacity(opacity)

    def _on_toggled(self, shown: bool, notify: bool = True) -> None:
        self._details.setText("Hide ▴" if shown else "Details ▾")
        if notify:
            self.toggled.emit(shown)
