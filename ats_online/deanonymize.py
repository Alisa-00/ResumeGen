"""
ats_online/deanonymize.py
A provider's issues, mapped back onto the real resume (docs/plans/ats-online.md
§5.4). Qt-free, no I/O. The result holds real personal text: it lives in
memory only (the editor), never on disk.

- Artifact filter: spelling / unknown-word / "company not recognized" issues
  whose words are anonymized tokens (plus kept generic words such as "Corp" or
  "University", at least one anonymized) are expected false positives of
  anonymizing and dropped.
- Text: anonymized tokens (stand-in words included) are replaced by their
  originals with the occurrence's case, and replaced TLDs restored after a
  anonymized domain label. Dates were sent as typed: nothing to map.
- Location: kept (the outgoing copy has the resume's uids, which never left
  the machine).
"""

from __future__ import annotations

import re

from ats.model import Finding, Report
from ats_online.anonymize import TOKEN, Anonymized, fold
from ats_online.standins import ORG_KEEP, PLACE_KEEP
from ats_online.strategies._base import RemoteIssue

ARTIFACT = re.compile(
    r"spell|typo|misspel|unknown word|not (a )?(real|known|english) word|"
    r"unrecogni[sz]ed|not recogni[sz]ed|unknown (company|employer|school|university|"
    r"organi[sz]ation|location|city|place|name)|invalid (company|employer|school|location)",
    re.I)
_QUOTED = re.compile(r"[\"'‘“«]([^\"'’”»]{2,80})[\"'’”»]")
def is_artifact(issue: RemoteIssue, anonymized: Anonymized) -> bool:
    """A spelling / unknown-name issue about anonymized words (and generic ones) only."""
    if not ARTIFACT.search(f"{issue.code} {issue.title} {issue.message}"):
        return False
    words = issue.tokens or tuple(_QUOTED.findall(issue.message))
    tokens = [t for w in words for t in TOKEN.findall(w)]
    generic = ORG_KEEP | PLACE_KEEP
    return (any(fold(t) in anonymized.reverse for t in tokens)
            and all(fold(t) in anonymized.reverse or t.isdigit() or fold(t) in generic
                    for t in tokens))


def _tokens_back(text: str, anonymized: Anonymized) -> str:
    def token(m: re.Match) -> str:
        original = anonymized.reverse.get(fold(m.group()))
        if original is None or len(original) != len(m.group()):
            return m.group()
        return "".join(o.upper() if g.isupper() and len(o.upper()) == 1 else o
                       for g, o in zip(m.group(), original, strict=True))

    text = TOKEN.sub(token, text)

    def tld(m: re.Match) -> str:  # "alex@example.net" -> "alex@example.com"
        back = anonymized.tld_reverse.get(m.group(2).lower())
        if back is None or len(m.group(2)) != len(back):
            return m.group()
        return m.group(1) + (back.upper() if m.group(2).isupper() else back)

    known = {fold(v) for v in anonymized.reverse.values()}
    return re.sub(r"(\b[\w-]+\.)([A-Za-z]{2,6})\b",
                  lambda m: tld(m) if fold(m.group(1)[:-1]) in known else m.group(), text)


def deanonymize_text(text: str, anonymized: Anonymized) -> str:
    """``text`` with our anonymized words mapped back."""
    return _tokens_back(text, anonymized)


def to_report(provider_id: str, issues: list[RemoteIssue], anonymized: Anonymized) -> Report:
    """One provider's issues as a Report of findings on the real resume."""
    findings = []
    for issue in issues:
        if is_artifact(issue, anonymized):
            continue
        findings.append(Finding(
            rule_id=f"online:{provider_id}:{issue.code}",
            severity=issue.severity if issue.severity in ("fail", "warn") else "warn",
            scope="content",
            title=deanonymize_text(issue.title, anonymized),
            message=deanonymize_text(issue.message, anonymized),
            hint=deanonymize_text(issue.hint, anonymized),
            location=issue.location,
        ))
    findings.sort(key=lambda f: f.severity != "fail")
    return Report(tuple(findings), ())
