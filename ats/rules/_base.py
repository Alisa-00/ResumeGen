"""
ats/rules/_base.py
The Rule type and the helpers rules share.

A rule is a function ``CheckInput -> Iterable[Issue]``; ``ats.check`` turns
each Issue into a Finding with the rule's id, scope and default severity.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ats.facts import CheckInput
from ats.model import Finding, Location, Scope, Severity, Tier


@dataclass(frozen=True)
class Issue:
    """One problem a rule found (a Finding without the rule's identity)."""

    title: str
    message: str
    hint: str
    location: Location | None = None
    severity: Severity | None = None  # None: the rule's default


@dataclass(frozen=True)
class Rule:
    id: str
    scope: Scope
    severity: Severity  # default severity of its findings
    title: str  # what it checks, for the "Passed checks" list
    check: Callable[[CheckInput], Iterable[Issue]]
    tier: Tier = "fast"  # when it runs (see ats/__init__.py)

    def finding(self, issue: Issue) -> Finding:
        return Finding(
            rule_id=self.id,
            severity=issue.severity or self.severity,
            scope=self.scope,
            title=issue.title,
            message=issue.message,
            hint=issue.hint,
            location=issue.location,
        )


def rule(rule_id: str, scope: Scope, severity: Severity, title: str, tier: Tier = "fast"
         ) -> Callable[[Callable[[CheckInput], Iterable[Issue]]], Rule]:
    """Decorator: turn a check function into a Rule."""

    def make(fn: Callable[[CheckInput], Iterable[Issue]]) -> Rule:
        return Rule(rule_id, scope, severity, title, fn, tier)

    return make


def quote(text: str, limit: int = 40) -> str:
    """A short, single-line excerpt of user text for messages."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def codepoint(char: str) -> str:
    return f"U+{ord(char):04X}"


def section(main: dict, kind: str) -> dict | None:
    """The section of ``kind`` the view model was built from (the last one)."""
    found = None
    for candidate in main.get("sections") or []:
        if isinstance(candidate, dict) and candidate.get("kind") == kind:
            found = candidate
    return found


def enabled_section(main: dict, kind: str) -> dict | None:
    found = section(main, kind)
    return found if found is not None and found.get("enabled") else None


def items(section_: dict | None) -> list[dict]:
    nodes = (section_ or {}).get("items")
    return [n for n in nodes if isinstance(n, dict)] if isinstance(nodes, list) else []


def text_of(value: object) -> str:
    """A node field as text ('' for None; numbers etc. as their text)."""
    return "" if value is None else str(value)
