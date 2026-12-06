"""
ui/wizard/sections/_controls.py
ItemControls: the Reset and Save to library buttons of one resume item.

Shown only while the item differs from its origin (library snapshot). Reset is
in memory: the node's own fields come back from origin, the item's widgets are
refreshed with signals blocked, and one change is reported (one render, one
deferred save). Save to library is delegated to the step (EditorContext.promote).
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from resume.sections import ItemType, diff, reset
from ui.wizard.sections._common import EditorContext

BTN_SIZE = 48  # same as the ▲ ▼ reorder buttons
ICON_SIZE = 26
RESET_COLOR = "#f9e2af"
PROMOTE_COLOR = "#a6e3a1"

# Padding is zeroed: the app-wide QPushButton rule (padding 4px 14px) would
# otherwise leave no room for the icon. No QSS min-width/min-height here: they
# would override setFixedSize.
_BTN_STYLE = (
    "QPushButton { background-color: #313244; border: 1px solid #45475a;"
    " border-radius: 6px; padding: 0; }"
    "QPushButton:hover { background-color: #45475a; border-color: #585b70; }"
    "QPushButton:pressed { background-color: #585b70; }"
)


def _icon(draw: Callable[[QPainter, float], None], color: str) -> QIcon:
    """A vector icon painted at the screen's pixel ratio (no font glyphs)."""
    screen = QApplication.primaryScreen()
    ratio = screen.devicePixelRatio() if screen else 1.0
    pixmap = QPixmap(round(ICON_SIZE * ratio), round(ICON_SIZE * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), ICON_SIZE * 0.11)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    draw(painter, ICON_SIZE)
    painter.end()
    return QIcon(pixmap)


def _draw_reset(p: QPainter, s: float) -> None:
    """A counter-clockwise circular arrow (undo / restore)."""
    m = s * 0.16
    rect = QRectF(m, m, s - 2 * m, s - 2 * m)
    p.drawArc(rect, 100 * 16, 280 * 16)  # open gap near the top
    # arrowhead at the arc's start (100°), pointing counter-clockwise
    c, r = rect.center(), rect.width() / 2
    a = math.radians(100)
    tip = QPointF(c.x() + r * math.cos(a), c.y() - r * math.sin(a))
    k = s * 0.2
    path = QPainterPath(QPointF(tip.x() + k, tip.y() - k * 0.9))
    path.lineTo(tip)
    path.lineTo(QPointF(tip.x() + k * 0.9, tip.y() + k))
    p.drawPath(path)


def _draw_promote(p: QPainter, s: float) -> None:
    """An arrow up out of a tray (save this version to the library)."""
    cx = s / 2
    p.drawLine(QPointF(cx, s * 0.14), QPointF(cx, s * 0.62))
    head = QPainterPath(QPointF(cx - s * 0.2, s * 0.34))
    head.lineTo(QPointF(cx, s * 0.14))
    head.lineTo(QPointF(cx + s * 0.2, s * 0.34))
    p.drawPath(head)
    tray = QPainterPath(QPointF(s * 0.14, s * 0.58))
    tray.lineTo(QPointF(s * 0.14, s * 0.86))
    tray.lineTo(QPointF(s * 0.86, s * 0.86))
    tray.lineTo(QPointF(s * 0.86, s * 0.58))
    p.drawPath(tray)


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
        hl.setSpacing(4)
        self.reset_btn = self._button(
            _icon(_draw_reset, RESET_COLOR),
            "Reset: discard this resume's changes and use the library version",
            self.reset,
        )
        self.promote_btn = self._button(
            _icon(_draw_promote, PROMOTE_COLOR),
            "Save to library: make this version the library version",
            self.promote,
        )
        hl.addWidget(self.reset_btn)
        hl.addWidget(self.promote_btn)
        self.promote_btn.setVisible(item_type.can_promote)
        self.update_state()

    def _button(self, icon: QIcon, tip: str, slot) -> QPushButton:
        btn = QPushButton()
        btn.setIcon(icon)
        btn.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        btn.setFixedSize(BTN_SIZE, BTN_SIZE)
        btn.setToolTip(tip)
        btn.setAccessibleName(tip.split(":")[0])
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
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
