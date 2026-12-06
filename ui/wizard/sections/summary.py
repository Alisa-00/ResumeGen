"""
ui/wizard/sections/summary.py
Summary editor: pick a profile's summary (radio), then edit the text.
"""

from __future__ import annotations

import html

from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from resume.sections import summary as kind
from ui.wizard.sections._common import TEXT_STYLE, EditorContext, set_text_quietly
from ui.wizard.sections._controls import ItemControls

_RADIO_STYLE = """
    QRadioButton { border: none; background: transparent; }
    QRadioButton::indicator { width: 16px; height: 16px;
        border: 2px solid #89b4fa; border-radius: 8px; background: transparent; }
    QRadioButton::indicator:checked { background: #89b4fa; }
    QRadioButton::indicator:hover { border-color: #cdd6f4; }
"""


class SummaryEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        self._data = section.setdefault("data", {"source_profile_id": None, "text": ""})
        self._group = QButtonGroup(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        profiles = kind.pool(ctx.origin)
        if profiles:
            root.addWidget(self._radio_box(profiles))
            sep = QFrame()
            sep.setFrameShape(QFrame.Shape.HLine)
            sep.setStyleSheet("color: #313244;")
            root.addWidget(sep)
        else:
            root.addWidget(QLabel("No summaries saved. Add one in the Summary section."))

        self._edit = QTextEdit()
        self._edit.setFixedHeight(120)
        self._edit.setStyleSheet(TEXT_STYLE)
        self._edit.setPlainText(self._data.get("text") or "")
        self._edit.textChanged.connect(self._on_edit)
        root.addWidget(self._edit)

        self._controls = ItemControls(ctx, kind.SUMMARY, self._data, None, self._show)
        ctl_row = QHBoxLayout()
        ctl_row.addStretch()
        ctl_row.addWidget(self._controls)
        root.addLayout(ctl_row)
        self._group.buttonToggled.connect(self._on_radio_toggled)

    def _radio_box(self, profiles: list[dict]) -> QWidget:
        box = QWidget()
        box.setObjectName("radioContainer")
        box.setStyleSheet(
            "QWidget#radioContainer { border: 1px solid #6c7086;"
            " border-radius: 4px; background: transparent; }"
        )
        layout = QVBoxLayout(box)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)
        for profile in profiles:
            text = (profile.get("summary") or "").strip()
            row = QWidget()
            row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(4, 2, 4, 2)
            rl.setSpacing(8)
            rb = QRadioButton()
            rb.setStyleSheet(_RADIO_STYLE)
            rb.setProperty("profile_id", profile["origin_id"])
            rb.setChecked(profile["origin_id"] == self._data.get("source_profile_id"))
            self._group.addButton(rb)
            lbl = QLabel(f"<b>{html.escape(profile.get('name') or '')}</b>  —  "
                         f"{html.escape(text)}")
            lbl.setStyleSheet("QLabel { font-size: 15px; color: #a6adc8;"
                              " border: none; background: transparent; }")
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            lbl.mousePressEvent = lambda _e, r=rb: r.setChecked(True)
            rl.addWidget(rb)
            rl.addWidget(lbl, 1)
            layout.addWidget(row)
        return box

    def _show(self) -> None:
        set_text_quietly(self._edit, self._data.get("text") or "")

    def _on_radio_toggled(self, button, checked: bool) -> None:
        if not checked:
            return
        profile_id = button.property("profile_id")
        profile = next((p for p in kind.pool(self._ctx.origin)
                        if p["origin_id"] == profile_id), None)
        self._data["source_profile_id"] = profile_id
        self._data["text"] = (profile.get("summary") or "").strip() if profile else ""
        self._show()
        self._controls.update_state()
        self._ctx.changed()

    def _on_edit(self) -> None:
        self._data["text"] = self._edit.toPlainText().strip()
        self._controls.update_state()
        self._ctx.changed()
