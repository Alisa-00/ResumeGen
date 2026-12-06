"""
ats/rules
The rule registry, in run (and report) order. Like resume/sections/__init__.py:
a rule module exposes RULES; add a new rule to its module's list.
"""

from __future__ import annotations

from ats.rules import content, parse, template
from ats.rules._base import Issue, Rule, rule

RULES: list[Rule] = [*parse.RULES, *template.RULES, *content.RULES]

BY_ID: dict[str, Rule] = {r.id: r for r in RULES}
assert len(BY_ID) == len(RULES), "duplicate ATS rule id"

__all__ = ["BY_ID", "RULES", "Issue", "Rule", "rule"]
