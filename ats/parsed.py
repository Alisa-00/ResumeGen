"""
ats/parsed.py
What a parser extracted from a resume (ParsedResume), and its comparison with
the ground truth (ats/truth.py) as field-level issues.

The simulated parser (ats/simparse.py) produces a ParsedResume locally; a
later online provider that returns parsed fields can be compared the same way.
Matching is lenient where real parsers differ harmlessly: a value counts as
read when the truth is contained in what was read ("Example Corp" in
"Example Corp Lisbon, PT"), dates compare at the precision both sides have.
Qt-free, no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ats.facts import normalize
from ats.model import Location
from ats.rules._base import Issue, quote
from ats.truth import JobTruth, Truth, YearMonth

SKILLS_RECALL = 0.8  # fewer skills read as separate items than this is reported


@dataclass(frozen=True)
class Voice:
    """Who read the resume, for messages: the simulated parser speaks in the
    conditional ("A basic ATS would read ..."), a real provider in the past
    ("Affinda read ...")."""

    subject: str = "A basic ATS"
    conditional: bool = True

    def _who(self, start: bool) -> str:
        if start or not self.subject.startswith("A "):
            return self.subject
        return self.subject[0].lower() + self.subject[1:]

    def did(self, base: str, past: str, start: bool = True) -> str:
        return f"{self._who(start)} {'would ' + base if self.conditional else past}"

    def did_not(self, base: str, start: bool = True) -> str:
        return f"{self._who(start)} {'would' if self.conditional else 'did'} not {base}"


BASIC = Voice()


@dataclass(frozen=True)
class ParsedJob:
    title: str | None
    org: str | None
    start: YearMonth | None
    end: YearMonth | None  # None also for "Present"
    ongoing: bool
    raw: str  # the text block the job was read from
    date_text: str = ""  # the date range as printed


@dataclass(frozen=True)
class ParsedResume:
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    urls: tuple[str, ...] = ()
    sections: tuple[str, ...] = ()  # section kinds found, in order
    section_text: dict[str, str] = field(default_factory=dict)  # kind -> its text
    jobs: tuple[ParsedJob, ...] = ()
    skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class Comparison:
    """Issues per area (each simulated-parser rule reports one area)."""

    contact: tuple[Issue, ...] = ()
    jobs: tuple[Issue, ...] = ()
    education: tuple[Issue, ...] = ()
    skills: tuple[Issue, ...] = ()

    def all(self) -> list[Issue]:
        return [*self.contact, *self.jobs, *self.education, *self.skills]


def _norm(text: str | None) -> str:
    return normalize(text or "")


def _digits(text: str | None) -> str:
    return re.sub(r"\D", "", text or "")


def contains(read: str | None, truth: str) -> bool:
    """The truth value is (normalized) part of what was read."""
    return bool(read) and _norm(truth) in _norm(read)


def same_date(read: YearMonth | None, truth: YearMonth | None) -> bool:
    """Equal at the precision both have (a year-only date matches any month)."""
    if read is None or truth is None:
        return read is None and truth is None
    if read[0] != truth[0]:
        return False
    return read[1] is None or truth[1] is None or read[1] == truth[1]


# ── contact ──────────────────────────────────────────────────────────────

_CONTACT_HINT = (
    "An ATS fills the candidate record from the top of the resume: the name on "
    "its own first line, then email and phone as plain text. Keep the contact "
    "block first, in the page body, with nothing before the name."
)


def _contact(parsed: ParsedResume, truth: Truth, v: Voice) -> list[Issue]:
    issues = []
    if truth.name and not contains(parsed.name, truth.name.text):
        read = f"'{quote(parsed.name)}'" if parsed.name else "nothing"
        issues.append(Issue("Name read wrongly",
                            f"{v.did('read', 'read')} the name as {read}, not "
                            f"'{quote(truth.name.text)}'.", _CONTACT_HINT,
                            truth.name.location))
    if truth.email and _norm(parsed.email) != _norm(truth.email.text):
        issues.append(Issue("Email not read",
                            f"{v.did_not('find')} the email "
                            f"'{quote(truth.email.text)}'.", _CONTACT_HINT,
                            truth.email.location))
    if truth.phone and _digits(truth.phone.text) and \
            _digits(parsed.phone) != _digits(truth.phone.text):
        issues.append(Issue("Phone not read",
                            f"{v.did_not('find')} the phone number "
                            f"'{quote(truth.phone.text)}'.", _CONTACT_HINT,
                            truth.phone.location))
    return issues


# ── jobs ─────────────────────────────────────────────────────────────────

_JOBS_HINT = (
    "ATSs split work history into jobs at each date range, and take the title "
    "and employer from the lines around it. Keep one header line per job with "
    "its title, employer and dates, and don't put dates or headings inside "
    "descriptions."
)
_DATE_HINT = (
    "Parsers recognise dates like 'Mar 2020', '03/2020' or '2020', joined by a "
    "dash. Keep the start and end on the job's header line."
)


def _score(job: JobTruth, parsed: ParsedJob) -> int:
    score = 0
    for value in (job.title, job.org):
        if value and contains(parsed.raw, value.text):
            score += 2
    if job.start_ym and same_date(parsed.start, job.start_ym):
        score += 1
    return score


def _match(truth_jobs: list[JobTruth], parsed: tuple[ParsedJob, ...]
           ) -> list[tuple[JobTruth, ParsedJob | None]]:
    """Each truth job with its best parsed job (each parsed job used once)."""
    used: set[int] = set()
    out = []
    for job in truth_jobs:
        best, best_score = None, 0
        for i, candidate in enumerate(parsed):
            score = _score(job, candidate)
            if i not in used and score > best_score:
                best, best_score = i, score
        if best is not None:
            used.add(best)
        out.append((job, parsed[best] if best is not None else None))
    return out


match_jobs = _match  # public: ats_online/compare.py lines jobs up the same way


def _job_name(job: JobTruth) -> str:
    title = job.title.text if job.title else ""
    org = job.org.text if job.org else ""
    return quote(" at ".join(p for p in (title, org) if p) or "a job")


def _job_fields(job: JobTruth, read: ParsedJob, v: Voice) -> list[Issue]:
    issues = []
    name = _job_name(job)
    loc = Location("experience", job.uid)
    if job.title and not contains(read.title, job.title.text):
        got = f"'{quote(read.title)}'" if read.title else "nothing"
        issues.append(Issue("Job title read wrongly",
                            f"{name}: {v.did('read', 'read', False)} the title as {got}.",
                            _JOBS_HINT, job.title.location))
    if job.org and not contains(read.org, job.org.text) and \
            not contains(read.title, job.org.text):
        got = f"'{quote(read.org)}'" if read.org else "nothing"
        issues.append(Issue("Employer read wrongly",
                            f"{name}: {v.did('read', 'read', False)} the employer as "
                            f"{got}.",
                            _JOBS_HINT, job.org.location))
    if job.start_ym and not same_date(read.start, job.start_ym):
        issues.append(Issue("Start date not recognised",
                            f"{name}: the start date '{quote(job.start)}' is not "
                            "recognised.", _DATE_HINT,
                            Location("experience", job.uid, "start_date")))
    elif job.ongoing and not read.ongoing:
        issues.append(Issue("Current job not recognised",
                            f"{name}: {v.did_not('see', False)} that the job is "
                            "current.", _DATE_HINT, loc))
    elif job.end_ym and not read.ongoing and not same_date(read.end, job.end_ym):
        issues.append(Issue("End date not recognised",
                            f"{name}: the end date '{quote(job.end)}' is not "
                            "recognised.", _DATE_HINT,
                            Location("experience", job.uid, "end_date")))
    return issues


def _jobs(parsed: ParsedResume, truth: Truth, v: Voice) -> list[Issue]:
    dated = [j for j in truth.jobs if j.start and j.start_ym]
    if not dated or len(dated) != len(truth.jobs):
        return []  # undated jobs: job-fields reports them; no split to compare
    issues = []
    if len(parsed.jobs) != len(dated):
        issues.append(Issue(
            "Jobs split wrongly",
            f"{v.did('find', 'found')} {len(parsed.jobs)} job"
            f"{'s' if len(parsed.jobs) != 1 else ''}; the resume lists {len(dated)}.",
            _JOBS_HINT, Location("experience")))
    for job, read in _match(dated, parsed.jobs):
        if read is None:
            issues.append(Issue("Job not found",
                                f"{_job_name(job)} is not read as a separate job.",
                                _JOBS_HINT, Location("experience", job.uid)))
        else:
            issues += _job_fields(job, read, v)
    return issues


# ── education, skills ────────────────────────────────────────────────────


def _education(parsed: ParsedResume, truth: Truth) -> list[Issue]:
    if not truth.education:
        return []
    text = parsed.section_text.get("education", "")
    issues = []
    for edu in truth.education:
        missing = [v for v in (edu.degree, edu.school) if v and not contains(text, v.text)]
        if missing:
            issues.append(Issue(
                "Education entry not in Education",
                f"'{quote(missing[0].text)}' is not read under the Education heading.",
                "An ATS files each line under the heading above it. Keep every "
                "education entry directly under the Education heading.",
                missing[0].location))
    return issues


def _skills(parsed: ParsedResume, truth: Truth) -> list[Issue]:
    if not truth.skills:
        return []
    read = {_norm(s) for s in parsed.skills}
    found = sum(1 for s in truth.skills if _norm(s.text) in read)
    if found >= SKILLS_RECALL * len(truth.skills):
        return []
    return [Issue(
        "Skills not separated",
        f"Only {found} of {len(truth.skills)} skills are read as separate items.",
        "ATSs split a skills list on commas, semicolons, bullets or line breaks. "
        "Separate skills with one of those, not with spaces or slashes.",
        Location("keywords"))]


def compare(parsed: ParsedResume, truth: Truth, voice: Voice = BASIC) -> Comparison:
    """Where ``parsed`` differs from ``truth``, as issues with locations."""
    return Comparison(
        contact=tuple(_contact(parsed, truth, voice)),
        jobs=tuple(_jobs(parsed, truth, voice)),
        education=tuple(_education(parsed, truth)),
        skills=tuple(_skills(parsed, truth)),
    )
