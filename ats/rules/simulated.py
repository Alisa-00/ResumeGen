"""
ats/rules/simulated.py
Field-level correctness: what a basic ATS parser (ats/simparse.py) would read
from the extracted text, compared with the resume (ats/truth.py,
ats/parsed.py). Settled tier, scope ``template``: the result depends on how
the template prints the resume.
"""

from __future__ import annotations

from collections.abc import Iterator

from ats.facts import CheckInput
from ats.rules._base import Issue, rule
from ats.rules.parse import extractable


def _area(inp: CheckInput, area: str) -> Iterator[Issue]:
    if extractable(inp):
        yield from getattr(inp.comparison, area)


@rule("parsed-contact", "template", "warn", "A parser reads the contact details",
      tier="settled")
def parsed_contact(inp: CheckInput) -> Iterator[Issue]:
    yield from _area(inp, "contact")


@rule("parsed-jobs", "template", "warn", "A parser reads each job's title, employer and dates",
      tier="settled")
def parsed_jobs(inp: CheckInput) -> Iterator[Issue]:
    yield from _area(inp, "jobs")


@rule("parsed-education", "template", "warn", "A parser files education under Education",
      tier="settled")
def parsed_education(inp: CheckInput) -> Iterator[Issue]:
    yield from _area(inp, "education")


@rule("parsed-skills", "template", "warn", "A parser reads each skill separately",
      tier="settled")
def parsed_skills(inp: CheckInput) -> Iterator[Issue]:
    yield from _area(inp, "skills")


RULES = [parsed_contact, parsed_jobs, parsed_education, parsed_skills]
