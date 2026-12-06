"""
ui/wizard/sections
One editor widget per resume section kind, built from ``(section, ctx)``.
Register a new kind's editor in EDITORS (see resume/sections/__init__.py).
"""

from __future__ import annotations

from ui.wizard.sections.contact import ContactEditor
from ui.wizard.sections.education import EducationEditor
from ui.wizard.sections.experience import ExperienceEditor
from ui.wizard.sections.keywords import KeywordsEditor
from ui.wizard.sections.languages import LanguagesEditor
from ui.wizard.sections.projects import ProjectsEditor
from ui.wizard.sections.summary import SummaryEditor

EDITORS = {
    "contact": ContactEditor,
    "summary": SummaryEditor,
    "experience": ExperienceEditor,
    "education": EducationEditor,
    "languages": LanguagesEditor,
    "projects": ProjectsEditor,
    "keywords": KeywordsEditor,
}
