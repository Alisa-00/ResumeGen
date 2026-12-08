"""
ats/model.py
The checker's result types: Location, Finding, Report.

They are frozen, JSON-serializable dataclasses. Keep them stable: a later
online provider will express its results as Findings (see ats/__init__.py).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

Severity = Literal["fail", "warn"]
Scope = Literal["template", "content"]
Tier = Literal["fast", "settled", "deep"]

TIERS: tuple[str, ...] = ("fast", "settled", "deep")

SEVERITIES: tuple[str, ...] = ("fail", "warn")  # display / sort order


@dataclass(frozen=True)
class Location:
    """Where a finding points in the resume document's ``main``."""

    kind: str  # section kind ("contact", "experience", ...)
    uid: str | None = None  # main node uid (item / bullet / website)
    field: str | None = None  # node field ("email", "start_date", ...)


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: Severity
    scope: Scope
    title: str  # short, shown in the bar ("Email missing")
    message: str  # what is wrong, concretely
    hint: str  # why it matters to an ATS + how to fix
    location: Location | None = None

    def to_json(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Report:
    """Every finding of one check, plus the ids of the rules that passed."""

    findings: tuple[Finding, ...]
    passed_rules: tuple[str, ...]

    @property
    def passed(self) -> bool:
        """No ``fail`` finding (warnings still pass)."""
        return not any(f.severity == "fail" for f in self.findings)

    @property
    def fails(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "fail")

    @property
    def warnings(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "warn")

    def rule_ids(self) -> set[str]:
        """Ids of the rules that produced a finding."""
        return {f.rule_id for f in self.findings}

    def merge(self, other: Report) -> Report:
        """This report plus ``other``'s findings and passed rules (another
        tier's): fails first, each report's order kept within a severity."""
        findings = sorted((*self.findings, *other.findings),
                          key=lambda f: f.severity != "fail")
        passed = tuple(dict.fromkeys((*self.passed_rules, *other.passed_rules)))
        return Report(tuple(findings), passed)

    def to_json(self) -> dict:
        """A stable, JSON-safe form (tests and future providers)."""
        return {
            "passed": self.passed,
            "findings": [f.to_json() for f in self.findings],
            "passed_rules": list(self.passed_rules),
        }
