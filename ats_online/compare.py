"""
ats_online/compare.py
What a provider's parser read (an ats/parsed.py ParsedResume, from
ats_online/providers/<id>.py:read) against what was sent (Payload.truth, the
anonymized resume's ground truth). Not a JSON diff: the two sides differ in
harmless ways that must not be reported, and in real ways that must.

- Lines up jobs by title / employer / start (ats.parsed.match_jobs), not by
  position: parsers reorder and split.
- Normalizes before comparing: case, quotes and dashes (ats.facts.normalize),
  phone digits only, URLs without scheme / www / trailing slash, dates at the
  precision both sides have (Affinda gives "2022-03-01" with precision month,
  or the month's last day; the resume printed "Mar 2022").
- Lenient where ats.parsed is (the value is contained in what was read), but a
  value read with extra text ("Sample Labs Remote" for "Sample Labs") is
  reported too: it is what the ATS record would show.
- Skills: matched against both the text the parser saw and its taxonomy name,
  ignoring a parenthesis and plural s: "Go" is read by "Go (Programming
  Language)", "Kafka" by "Apache Kafka", "System design" by "Systems Design".

Result: RemoteIssues (findings, mapped back by ats_online/deanonymize.py) and
Rows, the field-by-field table of the results page. Both still hold anonymized
text: ats_online/run.py maps the rows back. Qt-free, no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ats.facts import normalize
from ats.model import Location
from ats.parsed import ParsedResume, Voice, compare, contains, match_jobs
from ats.rules._base import Issue, quote
from ats.truth import Truth, YearMonth
from ats_online.strategies._base import RemoteIssue

OK, EXTRA, WRONG = "ok", "extra", "wrong"  # Row.status
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Row:
    area: str  # "Contact", "Links", "Experience", "Education", "Skills"
    label: str
    sent: str  # what the resume says (the outgoing copy's text)
    read: str  # what the parser read ("" = nothing)
    status: str  # OK, EXTRA (read, with more text around it) or WRONG
    location: Location | None = None


@dataclass(frozen=True)
class Compared:
    issues: tuple[RemoteIssue, ...]
    rows: tuple[Row, ...]


def _status(read: str | None, sent: str) -> str:
    if not contains(read, sent):
        return WRONG
    return OK if normalize(read or "") == normalize(sent) else EXTRA


def _digits(text: str | None) -> str:
    return re.sub(r"\D", "", text or "")


def url_key(url: str) -> str:
    """A URL without scheme, www. and trailing slash, case folded."""
    url = re.sub(r"^[a-z][a-z0-9+.-]*://", "", url.strip(), flags=re.I)
    return re.sub(r"^www\.", "", url, flags=re.I).rstrip("/").casefold()


def ym_text(ym: YearMonth | None) -> str:
    if ym is None:
        return ""
    return f"{_MONTHS[ym[1] - 1]} {ym[0]}" if ym[1] else str(ym[0])


def _same_ym(read: YearMonth | None, sent: YearMonth | None) -> bool:
    if read is None or sent is None:
        return read is None and sent is None
    return read[0] == sent[0] and (read[1] is None or sent[1] is None or read[1] == sent[1])


# ── rows ─────────────────────────────────────────────────────────────────


def _contact_rows(parsed: ParsedResume, truth: Truth) -> list[Row]:
    rows = []
    if truth.name:
        rows.append(Row("Contact", "Name", truth.name.text, parsed.name or "",
                        _status(parsed.name, truth.name.text), truth.name.location))
    if truth.email:
        ok = normalize(parsed.email or "") == normalize(truth.email.text)
        rows.append(Row("Contact", "Email", truth.email.text, parsed.email or "",
                        OK if ok else WRONG, truth.email.location))
    if truth.phone and _digits(truth.phone.text):
        ok = _digits(parsed.phone) == _digits(truth.phone.text)
        rows.append(Row("Contact", "Phone", truth.phone.text, parsed.phone or "",
                        OK if ok else WRONG, truth.phone.location))
    read_urls = {url_key(u): u for u in parsed.urls}
    for url in truth.urls:
        got = read_urls.get(url_key(url.text), "")
        rows.append(Row("Links", "Link", url.text, got, OK if got else WRONG, url.location))
    return rows


def _job_rows(parsed: ParsedResume, truth: Truth) -> list[Row]:
    dated = [j for j in truth.jobs if j.start and j.start_ym]
    if not dated or len(dated) != len(truth.jobs):
        return []
    rows = []
    for job, read in match_jobs(dated, parsed.jobs):
        name = " at ".join(v.text for v in (job.title, job.org) if v) or "Job"
        loc = Location("experience", job.uid)
        if read is None:
            rows.append(Row("Experience", "Job", name, "", WRONG, loc))
            continue
        if job.title:
            rows.append(Row("Experience", "Title", job.title.text, read.title or "",
                            _status(read.title, job.title.text), job.title.location))
        if job.org:
            rows.append(Row("Experience", "Employer", job.org.text, read.org or "",
                            _status(read.org, job.org.text), job.org.location))
        rows.append(Row("Experience", "Start", job.start, ym_text(read.start),
                        OK if _same_ym(read.start, job.start_ym) else WRONG,
                        Location("experience", job.uid, "start_date")))
        if job.ongoing:
            rows.append(Row("Experience", "End", "Present", "current" if read.ongoing
                            else ym_text(read.end) or "", OK if read.ongoing else WRONG, loc))
        elif job.end_ym:
            ok = not read.ongoing and _same_ym(read.end, job.end_ym)
            rows.append(Row("Experience", "End", job.end,
                            "current" if read.ongoing else ym_text(read.end),
                            OK if ok else WRONG, Location("experience", job.uid, "end_date")))
    return rows


def _education_rows(parsed: ParsedResume, truth: Truth) -> list[Row]:
    lines = [ln for ln in parsed.section_text.get("education", "").split("\n") if ln.strip()]
    rows = []
    for edu in truth.education:
        for label, value in (("Degree", edu.degree), ("School", edu.school)):
            if value:
                line = next((ln for ln in lines if contains(ln, value.text)), "")
                rows.append(Row("Education", label, value.text, line.strip(),
                                OK if line else WRONG, value.location))
    return rows


def _skill_words(text: str) -> frozenset[str]:
    text = re.sub(r"\([^)]*\)", " ", normalize(text))
    return frozenset(w[:-1] if len(w) > 3 and w.isalpha() and w.endswith("s") else w
                     for w in re.findall(r"[^\W_]+(?:[+#]+|\.[^\W_]+)*", text))


def skill_read(skill: str, read: list[frozenset[str]]) -> bool:
    """``skill`` is one of the read skills, or all its words are in one."""
    words = _skill_words(skill)
    return bool(words) and any(words <= r for r in read)


def _missing_skills(parsed: ParsedResume, truth: Truth) -> list[str]:
    read = [_skill_words(s) for s in parsed.skills]
    return [s.text for s in truth.skills if not skill_read(s.text, read)]


def _skill_rows(parsed: ParsedResume, truth: Truth) -> list[Row]:
    if not truth.skills:
        return []
    missing = _missing_skills(parsed, truth)
    found = len(truth.skills) - len(missing)
    got = f"{found} of {len(truth.skills)}" + (f"; not read: {', '.join(missing)}"
                                               if missing else "")
    sent = ", ".join(s.text for s in truth.skills)
    return [Row("Skills", "Skills", sent, got, OK if not missing else WRONG,
                Location("keywords"))]


# ── issues ───────────────────────────────────────────────────────────────


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _skills_issue(parsed: ParsedResume, truth: Truth, who: str) -> list[Issue]:
    missing = _missing_skills(parsed, truth)
    if not missing:
        return []
    found = len(truth.skills) - len(missing)
    return [Issue(
        "Skills not read",
        f"{who} read {found} of the {len(truth.skills)} listed skills; not "
        f"'{quote(', '.join(missing), 60)}'.",
        "ATSs split a skills list on commas, semicolons, bullets or line breaks. "
        "Separate skills with one of those, not with spaces or slashes, and use "
        "their common names.",
        Location("keywords"))]


def _extra_issues(rows: list[Row], who: str) -> list[Issue]:
    """Values read with more text around them, and links not read: the
    lenient ats.parsed comparison lets both pass."""
    issues = []
    for row in rows:
        if row.status == EXTRA and row.area == "Experience":
            issues.append(Issue(
                f"{row.label} read with extra text",
                f"{who} read the {row.label.lower()} '{quote(row.sent)}' as "
                f"'{quote(row.read, 60)}'.",
                "Text next to it on the same line (often the location or a "
                "separator) was taken as part of it. Put a clear separator such as "
                "' | ' or a line break between the employer, the title and the location.",
                row.location))
        elif row.status == WRONG and row.area == "Links":
            issues.append(Issue(
                "Link not read",
                f"{who} did not read the link '{quote(row.sent, 60)}'.",
                "Many parsers read only the text printed on the page, not where a "
                "link points. Print the address itself (e.g. github.com/you), not "
                "only a label like 'GitHub'.",
                row.location))
    return issues


def compare_read(parsed: ParsedResume, truth: Truth, who: str) -> Compared:
    """``parsed`` (what provider ``who`` read) against ``truth`` (what was sent)."""
    rows = [*_contact_rows(parsed, truth), *_job_rows(parsed, truth),
            *_education_rows(parsed, truth), *_skill_rows(parsed, truth)]
    comparison = compare(parsed, truth, Voice(who, conditional=False))
    issues = [*comparison.contact, *comparison.jobs, *comparison.education,
              *_skills_issue(parsed, truth, who), *_extra_issues(rows, who)]
    remote = tuple(RemoteIssue(_slug(i.title), "warn", i.title, i.message, i.hint, i.location)
                   for i in issues)
    return Compared(remote, tuple(rows))
