"""
ats_online/outgoing.py
The outgoing copy: the anonymized resume as the user reviews and edits it
(docs/plans/ats-online.md §4.1). Qt-free, no I/O.

Edits change only this copy; the resume document and the database are never
written. Every change bumps ``version``, so the review page knows its PDF,
requests and leak scan belong to an older state.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass

from ats_online.anonymize import (
    TOKEN, Anonymized, FieldPath, Span, get_path, set_path, string_leaves,
)
from resume.sections import REGISTRY

KEY_LABELS = {
    "name": "Name", "email": "Email", "phone": "Phone", "location": "Location",
    "label": "Website label", "url": "Website", "text": "Text",
    "organization_name": "Employer", "position_name": "Job title",
    "organization_description": "Employer description",
    "organization_website": "Employer website", "start_date": "Start", "end_date": "End",
    "degree": "Degree", "school": "School", "school_url": "School website", "field": "Field",
    "gpa": "GPA", "link": "Link", "proficiency_level": "Level",
}
MIN_MANUAL = 3  # shorter words anonymized by hand are not searched by the leak scan


@dataclass(frozen=True)
class OutField:
    path: FieldPath
    kind: str  # section kind
    key: str
    label: str  # "Experience 2 · Bullet 1"
    text: str  # what will be sent
    edited: bool


class Outgoing:
    """The anonymized copy plus the user's edits."""

    def __init__(self, anonymized: Anonymized):
        self.anonymized = anonymized
        self.main: dict = copy.deepcopy(anonymized.main)
        self.edits: dict[FieldPath, str] = {}
        self.manual: list[str] = []  # words the user anonymized by hand (leak-scan needles)
        self.version = 0

    # ── reading ───────────────────────────────────────────────────────

    def main_json(self) -> str:
        return json.dumps(self.main, ensure_ascii=False)

    def text(self, path: FieldPath) -> str:
        return str(get_path(self.main, path))

    def fields(self) -> list[OutField]:
        """Every non-empty text that is part of the resume, in document order."""
        out = []
        for path, kind, key, value in string_leaves(self.main):
            if value.strip() or path in self.edits:
                out.append(OutField(path, kind, key, field_label(self.main, path, kind, key),
                                    value, path in self.edits))
        return out

    def spans(self, path: FieldPath) -> list[Span]:
        """Anonymized / replaced parts and suggestions of an unedited field."""
        if path in self.edits:
            return []
        anon = self.anonymized
        found = [s for s in (*anon.spans, *anon.suggestions) if s.path == path]
        return [s for s in found if s.kind != "suggestion" or self._still_there(s)]

    def _still_there(self, span: Span) -> bool:
        return self.text(span.path)[span.start:span.end] == span.text

    # ── editing ───────────────────────────────────────────────────────

    def set_text(self, path: FieldPath, text: str) -> None:
        if text == self.text(path):
            return
        set_path(self.main, path, text)
        if text == get_path(self.anonymized.main, path):
            self.edits.pop(path, None)
        else:
            self.edits[path] = text
        self.version += 1

    def reset(self, path: FieldPath) -> None:
        """Back to the anonymized value."""
        self.set_text(path, str(get_path(self.anonymized.main, path)))

    def anonymize_field(self, path: FieldPath) -> None:
        """Every word of the field anonymized (a bullet that is all personal detail)."""
        text = self.text(path)
        self._remember(t for t in TOKEN.findall(text) if not self.anonymized.ctx.is_anonymized(t))
        self.set_text(path, self.anonymized.ctx.text(text))

    def anonymize_word(self, word: str) -> int:
        """``word`` (or several words) anonymized wherever it occurs, in every
        field: a suggested name, or a selection on the review page. Each word
        follows the letter rule (same length, case, width class, digits stay
        digits; the same word always gets the same replacement). Returns the
        number of fields changed."""
        if not word.strip():
            return 0
        pattern = re.compile(r"(?<![^\W_])" + re.escape(word) + r"(?![^\W_])", re.I)
        self._remember([word])
        changed = 0
        for item in self.fields():
            new = pattern.sub(lambda m: self.anonymized.ctx.text(m.group()), item.text)
            if new != item.text:
                self.set_text(item.path, new)
                changed += 1
        return changed

    def _remember(self, words) -> None:
        for word in words:
            if len(word) >= MIN_MANUAL and word.lower() not in (w.lower() for w in self.manual):
                self.manual.append(word)


def whole_words(text: str, start: int, end: int) -> str:
    """The selection ``text[start:end]`` widened to whole words and trimmed of
    spaces / punctuation at its ends ("" if it holds no letter or digit):
    selecting "riy" in "Priya" means "Priya"."""
    start, end = sorted((max(0, start), min(len(text), end)))
    tokens = [m for m in TOKEN.finditer(text) if m.start() < end and start < m.end()]
    if not tokens:
        return ""
    return text[tokens[0].start():tokens[-1].end()]


def field_label(main: dict, path: FieldPath, kind: str, key: str) -> str:
    """A readable name for the field at ``path``."""
    section = REGISTRY.get(kind)
    head = section.label if section is not None else (kind or "Section").capitalize()
    parts = [head]
    if len(path) > 4 and path[2] == "items":
        parts[0] = f"{head} {path[3] + 1}"
    if "bullets" in path:
        parts.append(f"Bullet {path[path.index('bullets') + 1] + 1}")
    elif "websites" in path:
        parts.append(f"Website {path[path.index('websites') + 1] + 1}")
    if "bullets" not in path:
        parts.append(KEY_LABELS.get(key, key.replace("_", " ").capitalize()))
    return " · ".join(parts)
