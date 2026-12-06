"""
ui/wizard/sections/contact.py
Contact editor: four fields and the website links.
"""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from resume.sections import contact as kind
from ui.widgets import flat_link_btn, small_danger_btn
from ui.wizard.sections._common import (
    EditorContext,
    nothing_to_add,
    pick,
    row_label,
    set_text_quietly,
)
from ui.wizard.sections._controls import ItemControls

FIELDS = [
    ("name", "Name", "Full name"),
    ("email", "Email", "email@example.com"),
    ("phone", "Phone", "+1 555 000 0000"),
    ("location", "Location", "City, Country"),
]


class _WebsiteRow(QWidget):
    def __init__(self, node: dict, data: dict, ctx: EditorContext, on_remove, parent=None):
        super().__init__(parent)
        self.node = node
        self._ctx = ctx
        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        hl.addWidget(row_label(f"{node.get('label') or ''}:"))
        self._url = QLineEdit(node.get("url") or "")
        self._url.textChanged.connect(self._on_edit)
        hl.addWidget(self._url, 1)
        self._controls = ItemControls(ctx, kind.WEBSITE, node, data, self._show)
        hl.addWidget(self._controls)
        rm = small_danger_btn()
        rm.clicked.connect(lambda: on_remove(self))
        hl.addWidget(rm)

    def _show(self) -> None:
        set_text_quietly(self._url, self.node.get("url") or "")

    def _on_edit(self, text: str) -> None:
        self.node["url"] = text.strip()
        self._controls.update_state()
        self._ctx.changed()


class ContactEditor(QWidget):
    def __init__(self, section: dict, ctx: EditorContext, parent=None):
        super().__init__(parent)
        self._ctx = ctx
        self._data = section.setdefault("data", {})
        self._data.setdefault("websites", [])
        self._rows: list[_WebsiteRow] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self._fields: dict[str, QLineEdit] = {}
        for key, label, placeholder in FIELDS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(12)
            field = QLineEdit(self._data.get(key) or "")
            field.setPlaceholderText(placeholder)
            field.textChanged.connect(lambda text, k=key: self._on_edit(k, text))
            self._fields[key] = field
            row.addWidget(row_label(label))
            row.addWidget(field, 1)
            root.addLayout(row)
        self._controls = ItemControls(ctx, kind.CONTACT, self._data, None, self._show)
        ctl_row = QHBoxLayout()
        ctl_row.addStretch()
        ctl_row.addWidget(self._controls)
        root.addLayout(ctl_row)

        lbl_sites = QLabel("Websites")
        lbl_sites.setStyleSheet(
            "color: #a6adc8; font-size: 18px; font-weight: bold; margin-top: 4px; border: none;"
        )
        root.addWidget(lbl_sites)
        self._sites_layout = QVBoxLayout()
        self._sites_layout.setContentsMargins(0, 0, 0, 0)
        self._sites_layout.setSpacing(4)
        root.addLayout(self._sites_layout)
        for node in self._data["websites"]:
            self._add_row(node)

        add_btn = flat_link_btn("+ Add website")
        add_btn.clicked.connect(self._pick_site)
        root.addWidget(add_btn)

    def _show(self) -> None:
        for key, field in self._fields.items():
            set_text_quietly(field, self._data.get(key) or "")

    def _on_edit(self, key: str, text: str) -> None:
        self._data[key] = text.strip()
        self._controls.update_state()
        self._ctx.changed()

    def _add_row(self, node: dict) -> None:
        row = _WebsiteRow(node, self._data, self._ctx, self._remove_row)
        self._rows.append(row)
        self._sites_layout.addWidget(row)

    def _remove_row(self, row: _WebsiteRow) -> None:
        self._rows.remove(row)
        self._data["websites"][:] = [r.node for r in self._rows]
        self._sites_layout.removeWidget(row)
        row.deleteLater()
        self._ctx.changed()

    def _pick_site(self) -> None:
        active = {n.get("origin_id") for n in self._data["websites"]}
        pool = (self._ctx.origin.get("contact") or {}).get("websites") or []
        available = [
            (w["origin_id"], f"{w.get('label') or ''} — {w.get('url') or ''}")
            for w in pool if w["origin_id"] not in active
        ]
        if not available:
            nothing_to_add(self, "All saved websites are already included. "
                                 "Add more in the Contact section.")
            return
        site_id = pick(self, "Add Website", available)
        site = next((w for w in pool if w["origin_id"] == site_id), None)
        if site is not None:
            node = kind.website_node(site)
            self._data["websites"].append(node)
            self._add_row(node)
            self._ctx.changed()
