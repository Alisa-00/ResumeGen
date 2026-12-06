"""
ui/template_editor/layout_form.py
The Layout tab: the template's font, size, margins and bullet range, then the
layout options of the built-in template (pdf/typst_engine.py:LAYOUT_DEFAULTS).
Every edit writes into the editor's in-memory template dict and emits
``changed``; nothing is written to the database here.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pdf.typst_engine import HEADING_LABEL_MAX, LAYOUT_DEFAULTS, SEPARATOR_MAX, layout_view
from ui.template_editor.model import FONT_OPTIONS
from ui.widgets import check_box, scrollable

CUSTOM_SOURCE_NOTE = ("This template's source is customized; these options apply only "
                      "where its source reads data.style.layout.")
LABEL_KINDS = (("experience", "Experience heading"), ("education", "Education heading"),
               ("languages", "Languages heading"), ("projects", "Projects heading"),
               ("keywords", "Skills heading"), ("summary", "Summary heading"))
MARGINS = (("margin_top", "Margin top (mm)"), ("margin_bottom", "Margin bottom (mm)"),
           ("margin_left", "Margin left (mm)"), ("margin_right", "Margin right (mm)"))
CHOICES = {
    "paper": (("A4", "a4"), ("US Letter", "us-letter")),
    "contact_align": (("Centered", "center"), ("Left", "left")),
    "date_position": (("Right of the title", "right"), ("Below the title", "below")),
    "skills_style": (("Inline: a | b | c", "inline"), ("One per line", "list")),
    "bullet": tuple((b, b) for b in ("•", "–", "▪", "◦")),
}


def _double(low: float, high: float, step: float, decimals: int = 1) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(low, high)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    box.setFixedWidth(140)
    return box


def _int(low: int, high: int) -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    box.setFixedWidth(140)
    return box


def _combo(pairs) -> QComboBox:
    combo = QComboBox()
    for label, value in pairs:
        combo.addItem(label, userData=value)
    return combo


class LayoutForm(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tpl: dict = {}
        self._loading = False
        self.fields: dict[str, QWidget] = {}  # key -> input ("label:<kind>" for headings)

        inner = QWidget()
        root = QVBoxLayout(inner)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        self.banner = QLabel(CUSTOM_SOURCE_NOTE)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("color: #f9e2af; font-size: 18px; border: 1px solid #f9e2af;"
                                  " border-radius: 4px; padding: 6px;")
        self.banner.hide()
        root.addWidget(self.banner)
        root.addLayout(self._style_form())
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(line)
        root.addLayout(self._options_form())
        root.addStretch()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._scroll = scrollable(inner)
        outer.addWidget(self._scroll)

    # ── build ─────────────────────────────────────────────────────────

    def _style_form(self) -> QFormLayout:
        form = QFormLayout()
        font = QComboBox()
        font.addItems(FONT_OPTIONS)
        font.setFixedWidth(280)
        font.currentTextChanged.connect(lambda text: self._set("font_family", text))
        self._add(form, "Font family", "font_family", font)
        size = _double(6, 24, 0.5)
        size.valueChanged.connect(lambda v: self._set("font_size", v))
        self._add(form, "Font size (pt)", "font_size", size)
        for key, label in MARGINS:
            box = _double(0, 60, 1.0)
            box.valueChanged.connect(lambda v, k=key: self._set(k, v))
            self._add(form, label, key, box)
        for key, label in (("min_bullet_points_per_job", "Min bullets/job"),
                           ("max_bullet_points_per_job", "Max bullets/job")):
            box = _int(0, 20)
            box.valueChanged.connect(lambda v, k=key: self._set(k, v))
            self._add(form, label, key, box)
        return form

    def _options_form(self) -> QFormLayout:
        form = QFormLayout()
        self._add_choice(form, "Paper", "paper")
        for kind, label in LABEL_KINDS:
            edit = QLineEdit()
            edit.setMaxLength(HEADING_LABEL_MAX)
            default = LAYOUT_DEFAULTS["heading_labels"][kind]
            edit.setPlaceholderText(default or "(no heading)")
            edit.textChanged.connect(lambda text, k=kind: self._set_label(k, text))
            self._add(form, label, f"label:{kind}", edit)
        for key, label in (("heading_upper", "Headings in capitals"),
                           ("heading_rule", "Line under headings")):
            box = check_box(label)
            box.toggled.connect(lambda on, k=key: self._set_option(k, on))
            self._add(form, "", key, box)
        accent = QPushButton()
        accent.setFixedWidth(200)
        accent.clicked.connect(self._pick_accent)
        self._add(form, "Link colour", "accent", accent)
        scale = _double(1.0, 2.5, 0.1)
        scale.valueChanged.connect(lambda v: self._set_option("name_scale", round(v, 2)))
        self._add(form, "Name size (×)", "name_scale", scale)
        self._add_choice(form, "Contact line", "contact_align")
        sep = QLineEdit()
        sep.setMaxLength(SEPARATOR_MAX)
        sep.setFixedWidth(140)
        sep.setPlaceholderText("(gap)")
        sep.textChanged.connect(lambda text: self._set_option("contact_separator", text))
        self._add(form, "Contact separator", "contact_separator", sep)
        for key, label in (("date_position", "Dates"), ("skills_style", "Skills"),
                           ("bullet", "Bullet")):
            self._add_choice(form, label, key)
        return form

    def _add(self, form: QFormLayout, label: str, key: str, widget: QWidget) -> None:
        self.fields[key] = widget
        form.addRow(label, widget)

    def _add_choice(self, form: QFormLayout, label: str, key: str) -> None:
        combo = _combo(CHOICES[key])
        combo.setFixedWidth(320)
        combo.currentIndexChanged.connect(
            lambda _i, k=key, c=combo: self._set_option(k, c.currentData()))
        self._add(form, label, key, combo)

    # ── load ──────────────────────────────────────────────────────────

    def set_template(self, tpl: dict) -> None:
        """Show ``tpl`` (the editor's dict, edited in place from now on)."""
        self._tpl = tpl
        self._loading = True
        try:
            self._load_style(tpl)
            self._load_options(layout_view(tpl.get("layout")))
        finally:
            self._loading = False
        self.update_banner()

    def _load_style(self, tpl: dict) -> None:
        font = self.fields["font_family"]
        if font.findText(tpl["font_family"]) < 0:
            font.addItem(tpl["font_family"])
        font.setCurrentText(tpl["font_family"])
        for key in ("font_size", *(k for k, _ in MARGINS), "min_bullet_points_per_job",
                    "max_bullet_points_per_job"):
            self.fields[key].setValue(tpl[key])

    def _load_options(self, view: dict) -> None:
        for key in CHOICES:
            combo = self.fields[key]
            combo.setCurrentIndex(max(0, combo.findData(view[key])))
        for kind, _label in LABEL_KINDS:
            self.fields[f"label:{kind}"].setText(view["heading_labels"][kind])
        for key in ("heading_upper", "heading_rule"):
            self.fields[key].setChecked(view[key])
        self.fields["name_scale"].setValue(view["name_scale"])
        self.fields["contact_separator"].setText(view["contact_separator"])
        self._show_accent(view["accent"])

    def update_banner(self) -> None:
        self.banner.setVisible(bool(self._tpl.get("files")))

    # ── edits ─────────────────────────────────────────────────────────

    def _set(self, key: str, value) -> None:
        if self._loading or not self._tpl:
            return
        self._tpl[key] = value
        self.changed.emit()

    def _layout(self) -> dict:
        if not isinstance(self._tpl.get("layout"), dict):
            self._tpl["layout"] = {}
        return self._tpl["layout"]

    def _set_option(self, key: str, value) -> None:
        if self._loading or not self._tpl:
            return
        self._layout()[key] = value
        self.changed.emit()

    def _set_label(self, kind: str, text: str) -> None:
        if self._loading or not self._tpl:
            return
        labels = self._layout().setdefault("heading_labels", {})
        labels[kind] = text
        self.changed.emit()

    def set_accent(self, color: str) -> None:
        """Set the link colour ("#rrggbb")."""
        self._show_accent(color)
        self._set_option("accent", color)

    def _pick_accent(self) -> None:
        current = layout_view(self._tpl.get("layout"))["accent"]
        color = QColorDialog.getColor(QColor(current), self, "Link colour")
        if color.isValid():
            self.set_accent(color.name())

    def _show_accent(self, color: str) -> None:
        button = self.fields["accent"]
        button.setText(color)
        text = "#1e1e2e" if QColor(color).lightness() > 128 else "#ffffff"
        button.setStyleSheet(f"QPushButton {{ background: {color}; color: {text}; }}")

    # ── Show ──────────────────────────────────────────────────────────

    def focus_field(self, key: str) -> bool:
        """Focus the input for ``key`` (a field name or "label:<kind>")."""
        widget = self.fields.get(key)
        if widget is None:
            return False
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        self._scroll.ensureWidgetVisible(widget, 40, 40)
        return True
