"""
resume/sections
Section-kind registry: one Qt-free module per resume section.

Adding a section is a code-only change (no schema change, no migration):
  1. a resume/sections/<kind>.py module defining KIND (and its item types),
  2. an editor widget in ui/wizard/sections/<kind>.py,
  3. a block in templates/typst/default/sections.typ (placed by main.typ),
  4. an entry in REGISTRY below (and the editor registry).
"""

from __future__ import annotations

from resume.sections import (
    contact,
    education,
    experience,
    keywords,
    languages,
    projects,
    summary,
)
from resume.sections._base import ItemRef, ItemType, SectionKind, diff, new_uid, reset

REGISTRY: dict[str, SectionKind] = {
    m.KIND.kind: m.KIND
    for m in (contact, summary, experience, education, languages, projects, keywords)
}

SECTION_ORDER_DEFAULT: list[str] = list(REGISTRY)

__all__ = [
    "REGISTRY",
    "SECTION_ORDER_DEFAULT",
    "ItemRef",
    "ItemType",
    "SectionKind",
    "diff",
    "new_uid",
    "reset",
]
