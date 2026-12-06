"""
ats
Local ATS (applicant tracking system) parseability checker.

    report = ats.check(CheckInput(main, view, pdf_facts, typst_facts, scope))
    report.passed      # no "fail" finding
    report.findings    # what is wrong, why it matters and how to fix it

Rules run in tiers (Rule.tier), each with the facts it needs:
  - fast: after every preview render (resume/render.py:check_rendered, on a
    worker after the PDF is delivered): the PDF's text (pdf/extract.py), the
    Typst compile (pdf/typst_engine.py) and the resume document.
  - settled: once typing pauses (ui/render_loop.py SETTLE_MS), adds
    CheckInput.doc, the PDF read by pdf/read.py (fonts, runs, positions,
    colours, links, tags) for the structure, geometry and simulated-parser
    rules.
  - deep: right after the settled tier, while nothing changes, adds
    CheckInput.deep: renders of fixture variants (resume/fixtures.py) and
    page rasters.
Qt-free, no I/O, no network: rules see only CheckInput.

Constraints for a future online checker (nothing of it is built yet):
  - Rules see only CheckInput, never the database or the file system. Keep it so.
  - Online providers are opt-in, off by default, and configured per machine
    (like sync/config.py's ~/.resume_orchestrator_sync.json), never in
    app_settings, which is synced.
  - A provider only ever receives a GarbledInput made locally by a garbler: PII
    (name, email, phone, URLs, organization / school / project names, location)
    replaced by consistent placeholders, keeping structure, dates and lengths.
    The reverse map stays local, so remote Finding locations and texts map back.
  - Report.to_json() and Finding stay stable, serializable dataclasses, so
    remote results can be expressed as Findings.
"""

from __future__ import annotations

from ats.cancel import Cancelled, checkpoint
from ats.facts import CheckInput, Expected, PdfFacts, TypstFacts, normalize, required_strings
from ats.model import Finding, Location, Report, Scope, Severity, Tier
from ats.rules import RULES, Rule
from perf import trace

CHECKER_ERROR = "checker-error"


def _rules_for(scope: str, tier: str = "fast") -> list[Rule]:
    """``template`` runs only template rules; ``all`` runs every rule; each
    tier only its own rules."""
    return [r for r in RULES if (scope == "all" or r.scope == scope) and r.tier == tier]


def check(inp: CheckInput, tier: Tier = "fast") -> Report:
    """Run the rules for ``inp.scope`` and ``tier``. Deterministic for a given input.

    A rule that raises becomes a ``checker-error`` fail finding and the other
    rules still run: a checker bug must never break the preview. Findings are
    sorted fail before warn, then by rule order.
    """
    with trace.span("ats_rules" if tier == "fast" else f"ats_{tier}_rules"):
        findings: list[tuple[int, Finding]] = []
        passed: list[str] = []
        for order, rule in enumerate(_rules_for(inp.scope, tier)):
            checkpoint()  # a cancelled (deep-tier) check stops between rules
            try:
                found = [rule.finding(issue) for issue in rule.check(inp)]
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001 - isolate any rule bug
                found = [Finding(
                    rule_id=CHECKER_ERROR, severity="fail", scope=rule.scope,
                    title="Checker error",
                    message=f"Checker error in {rule.id}: {type(e).__name__}: {e}",
                    hint="This is a bug in ResumeGen's ATS checker, not in your resume. "
                         "The other checks still ran.",
                )]
            if found:
                findings += [(order, f) for f in found]
            else:
                passed.append(rule.id)
        findings.sort(key=lambda pair: (pair[1].severity != "fail", pair[0]))
        return Report(tuple(f for _, f in findings), tuple(passed))


__all__ = [
    "CHECKER_ERROR", "RULES", "CheckInput", "Expected", "Finding", "Location", "PdfFacts",
    "Report", "Rule", "Scope", "Severity", "Tier", "TypstFacts", "check", "normalize",
    "required_strings",
]
