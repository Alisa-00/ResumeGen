"""
ui/ats/online_settings.py
Settings → "Online checker" (docs/plans/ats-online.md §7.2): the master toggle
(off by default), the account settings of each built-in provider
(ats_online/accounts.py: Affinda, Eden AI) and the Anonymizer's rule per
resume field (ats_online/anonymize.py FIELD_RULES; only changes are saved),
saved to the per-machine ~/.resumegen_ats_online.json (ats_online/config.py, mode
0600), never to app_settings (synced) and never sent anywhere but to the
provider's own host.

No "test connection" button: nothing here touches the network. API keys are
entered in password fields and never shown in full.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from ats_online.accounts import ACCOUNTS, CHOICE, SECRET, AccountSpec, masked
from ats_online.anonymize import FIELD_RULES, RULES, field_rules, rule_changes
from ats_online.config import CONFIG_PATH, OnlineConfig
from ats_online.outgoing import KEY_LABELS
from resume.sections import REGISTRY
from ui.widgets import check_box, primary_btn, section_title

__all__ = ["AccountBox", "AnonymizerBox", "OnlineSettings", "masked"]
GREY = "color: #a6adc8;"


def _grey(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet(GREY)
    return label


class AccountBox(QGroupBox):
    """One built-in provider's account: enabled + the fields its spec lists."""

    def __init__(self, spec: AccountSpec, values: dict, parent=None):
        super().__init__(spec.name, parent)
        self.spec = spec
        lay = QVBoxLayout(self)
        self.enabled = check_box(f"Use {spec.name}")
        self.enabled.setChecked(bool(values.get("enabled")))
        lay.addWidget(self.enabled)
        form = QFormLayout()
        self.inputs: dict[str, QLineEdit | QComboBox] = {}
        for f in spec.fields:
            widget: QLineEdit | QComboBox
            if f.kind == CHOICE:
                widget = QComboBox()
                widget.setEditable(f.editable)
                for value, label in f.choices:
                    widget.addItem(label, value)
                current = values.get(f.key, f.default)
                index = widget.findData(current)
                if index >= 0:
                    widget.setCurrentIndex(index)
                elif f.editable:
                    widget.setEditText(current)
            else:
                widget = QLineEdit(values.get(f.key, ""))
                if f.kind == SECRET:
                    widget.setEchoMode(QLineEdit.EchoMode.Password)
                    widget.setPlaceholderText("stored only on this computer")
            widget.setToolTip(f.help)
            self.inputs[f.key] = widget
            box = QVBoxLayout()
            box.addWidget(widget)
            if f.help:
                box.addWidget(_grey(f.help))
            form.addRow(f.label + ("" if f.required else " (optional)"), box)
        lay.addLayout(form)
        signup = QLabel(f'Account: <a href="{spec.signup_url}">{spec.signup_url}</a>')
        signup.setOpenExternalLinks(True)  # opens the browser; the app sends nothing
        lay.addWidget(signup)
        lay.addWidget(_grey(spec.notes))
        self.key_status = _grey("")
        lay.addWidget(self.key_status)
        self._show_key_status(values)

    def _show_key_status(self, values: dict) -> None:
        secrets_ = [f for f in self.spec.fields if f.kind == SECRET]
        self.key_status.setText("Saved: " + " · ".join(masked(values.get(f.key, ""))
                                                      for f in secrets_))

    def values(self) -> dict:
        out: dict = {"enabled": self.enabled.isChecked()}
        for f in self.spec.fields:
            widget = self.inputs[f.key]
            if isinstance(widget, QComboBox):
                data = widget.currentData()
                text = widget.currentText().strip()
                out[f.key] = data if data is not None and widget.itemText(
                    widget.currentIndex()) == text else text
            else:
                out[f.key] = widget.text().strip()
        return out


class AnonymizerBox(QWidget):
    """How each resume field is anonymized: one rule per field (RULES), the
    defaults marked; ``changes()`` is what differs from FIELD_RULES."""

    def __init__(self, changes: dict, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.combos: dict[tuple[str, str], QComboBox] = {}
        current = field_rules(changes)
        for kind, fields in FIELD_RULES.items():
            section = REGISTRY.get(kind)
            box = QGroupBox(section.label if section else kind.capitalize())
            form = QFormLayout(box)
            for key, default in fields.items():
                combo = QComboBox()
                for rule, label in RULES.items():
                    combo.addItem(f"{label} (default)" if rule == default else label, rule)
                combo.setCurrentIndex(combo.findData(current[kind][key]))
                self.combos[kind, key] = combo
                form.addRow(KEY_LABELS.get(key, key.replace("_", " ").capitalize()), combo)
            lay.addWidget(box)
        restore = QPushButton("Restore defaults")
        restore.clicked.connect(self.restore_defaults)
        row = QHBoxLayout()
        row.addWidget(restore)
        row.addStretch()
        lay.addLayout(row)

    def rules(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for (kind, key), combo in self.combos.items():
            out.setdefault(kind, {})[key] = combo.currentData()
        return out

    def changes(self) -> dict[str, dict[str, str]]:
        return rule_changes(self.rules())

    def restore_defaults(self) -> None:
        for (kind, key), combo in self.combos.items():
            combo.setCurrentIndex(combo.findData(FIELD_RULES[kind][key]))


class OnlineSettings(QWidget):
    """The Online checker tab; edits a copy, written by Save only."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cfg = OnlineConfig.load()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(section_title("Online ATS checks"))
        lay.addWidget(_grey(
            "Off by default. When on, the resume editor gets a \"Check online…\" button: an "
            "anonymized copy of your resume (names, places, employers and schools replaced "
            "by stand-ins, contact details by look-alikes) is shown to you, and sent only "
            "when you approve it."))
        lay.addWidget(_grey(
            f"Everything on this tab, API keys included, is saved only on this computer "
            f"({CONFIG_PATH}, readable by you only). It is never synced and never sent "
            "anywhere except, at a check, to that provider's own server."))
        self.enabled = check_box("Enable online ATS checks")
        self.enabled.setChecked(self.cfg.enabled)
        lay.addWidget(self.enabled)

        lay.addWidget(section_title("Providers"))
        lay.addWidget(_grey(
            "A ready Affinda account is offered by \"Check online…\". Eden AI can so far "
            "only be tried with the synthetic sample resume (tools/online_trial.py, see "
            "docs/ats-online-trial.md)."))
        self.accounts: dict[str, AccountBox] = {}
        for pid, spec in ACCOUNTS.items():
            box = AccountBox(spec, self.cfg.account(pid))
            self.accounts[pid] = box
            lay.addWidget(box)

        lay.addWidget(section_title("Anonymizer"))
        lay.addWidget(_grey(
            "How each field of the resume is changed before it is sent. Every replaced word "
            "keeps its length and capitals. \"Send as typed\" sends that field as you wrote "
            "it, and its value is then no longer looked for in other fields. You can still "
            "edit, or select and anonymize, any word on the review page."))
        self.anonymizer = AnonymizerBox(self.cfg.field_rules)
        lay.addWidget(self.anonymizer)

        save_row = QHBoxLayout()
        save = primary_btn("Save Online Checker Settings")
        save.clicked.connect(self.save)
        save_row.addWidget(save)
        save_row.addStretch()
        lay.addLayout(save_row)
        self.status = QLabel("\n".join(self.cfg.problems))
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #f9e2af;")
        lay.addWidget(self.status)

    def save(self) -> bool:
        self.cfg.enabled = self.enabled.isChecked()
        self.cfg.accounts = {pid: box.values() for pid, box in self.accounts.items()}
        self.cfg.field_rules = self.anonymizer.changes()
        try:
            self.cfg.save()
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Online ATS checks", f"Not saved: {e}")
            return False
        for pid, box in self.accounts.items():
            box._show_key_status(self.cfg.account(pid))
        self.status.setText("Saved on this computer. The resume editor reads this when it "
                            "is opened.")
        return True
