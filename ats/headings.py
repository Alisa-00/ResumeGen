"""
ats/headings.py
Section heading names ATS parsers recognise, per resume section kind.

Headings are compared after ``facts.normalize`` with a trailing ':' removed and
'&' read as 'and', so "Work Experience:" and "EDUCATION & TRAINING" match.
The contact block needs no heading.
"""

from __future__ import annotations

import re

from ats.facts import normalize

SYNONYMS: dict[str, tuple[str, ...]] = {
    "experience": (
        "experience", "work experience", "professional experience", "employment",
        "employment history", "work history", "career history", "relevant experience",
    ),
    "education": ("education", "academic background", "education and training",
                  "qualifications"),
    "keywords": (
        "skills", "technical skills", "key skills", "core skills", "core competencies",
        "competencies", "areas of expertise", "expertise", "technologies",
    ),
    "projects": ("projects", "personal projects", "selected projects", "key projects"),
    "languages": ("languages", "language skills"),
    "summary": (
        "summary", "professional summary", "profile", "professional profile", "about",
        "about me", "objective", "career objective",
    ),
}

# Section kinds whose heading the checker requires, and how strictly.
REQUIRED_HEADINGS: dict[str, str] = {
    "experience": "fail",
    "education": "fail",
    "keywords": "fail",
    "projects": "warn",
    "languages": "warn",
}

_AND = re.compile(r"\s*&\s*")


def heading_key(text: str) -> str:
    """The comparable form of a heading."""
    key = normalize(text).rstrip(": ").strip()
    return normalize(_AND.sub(" and ", key))


_BY_KEY: dict[str, str] = {heading_key(name): kind
                           for kind, names in SYNONYMS.items() for name in names}


def kind_for(heading: str) -> str | None:
    """The section kind a heading names, or None when it is not a standard name."""
    return _BY_KEY.get(heading_key(heading))
