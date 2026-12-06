"""
ui/editor_frame.py
The layout shared by the resume editor (wizard step 2) and the template
editor: a header, the ATS bar, then a vertical splitter holding the ATS
findings panel (hidden until "Details") above the editor | PDF preview splitter.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSplitter, QVBoxLayout, QWidget

from pdf.display import PdfPreviewWidget
from ui.ats import AtsBar, AtsPanel

PANEL_SHARE = 0.3  # of the height, when the findings panel opens


class EditorFrame(QWidget):
    def __init__(self, header: QWidget, editor: QWidget, template_hint: str = "",
                 parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(header)

        self.bar = AtsBar()
        root.addWidget(self.bar)

        self.panel = AtsPanel(template_hint)
        self.panel.setMinimumHeight(80)
        self.panel.hide()

        self.preview = PdfPreviewWidget()
        self.preview.setMinimumWidth(280)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(editor)
        self.splitter.addWidget(self.preview)
        self.splitter.setSizes([600, 400])

        self.vsplit = QSplitter(Qt.Orientation.Vertical)
        self.vsplit.setChildrenCollapsible(False)
        self.vsplit.addWidget(self.panel)
        self.vsplit.addWidget(self.splitter)
        root.addWidget(self.vsplit, 1)

        self.bar.toggled.connect(self.show_panel)

    def show_panel(self, show: bool = True) -> None:
        """Open (or close) the findings panel at PANEL_SHARE of the height."""
        self.panel.setVisible(show)
        if self.bar.details_open() != show:
            self.bar.set_details_open(show)
        if show:
            total = max(self.vsplit.height(), 400)
            top = int(total * PANEL_SHARE)
            self.vsplit.setSizes([top, total - top])
