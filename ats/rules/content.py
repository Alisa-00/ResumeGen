"""
ats/rules/content.py
Rules over what the user wrote: ``main`` (raw values and uids) and the view.
Scope ``content``. They skip disabled sections unless stated otherwise.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

from ats.facts import CheckInput
from ats.model import Location
from ats.rules._base import (
    Issue,
    codepoint,
    enabled_section,
    items,
    quote,
    rule,
    text_of,
)

MAX_PAGES = 2
MAX_BULLET_CHARS = 300
PHONE_DIGITS = (7, 15)  # E.164 allows at most 15
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ALLOWED_SYMBOLS = frozenset("•◦▪–—’‘“”…©®™€£¥°±×÷→✓")
_DATE = re.compile(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?$")
_SKIP_KEYS = frozenset({"uid", "kind"})

FIELD_LABELS: dict[str, str] = {
    "name": "Name", "email": "Email", "phone": "Phone", "location": "Location",
    "label": "Website label", "url": "Website URL", "text": "Text",
    "position_name": "Job title", "organization_name": "Employer",
    "organization_description": "Company description",
    "organization_website": "Company website", "start_date": "Start date",
    "end_date": "End date", "degree": "Degree", "school": "School",
    "school_url": "School website", "field": "Field of study", "gpa": "GPA",
    "link": "Project link", "proficiency_level": "Level",
}


def _label(field: str) -> str:
    return FIELD_LABELS.get(field, field.replace("_", " ").capitalize())


def _job_name(job: dict) -> str:
    title = " — ".join(t for t in (text_of(job.get("position_name")).strip(),
                                   text_of(job.get("organization_name")).strip()) if t)
    return f"'{quote(title)}'" if title else "A job"


def _contact_data(inp: CheckInput) -> dict | None:
    """The contact fields when the contact section is shown, else None."""
    contact = enabled_section(inp.main, "contact")
    if contact is None:
        return None
    data = contact.get("data")
    return data if isinstance(data, dict) else {}


@rule("page-count", "content", "warn", "At most two pages")
def page_count(inp: CheckInput) -> Iterator[Issue]:
    pages = len(inp.pdf.pages)
    if pages > MAX_PAGES:
        yield Issue(
            "Long resume",
            f"The resume is {pages} pages long.",
            f"Recruiters and many ATS ranking steps favour one or two pages. Remove "
            f"older jobs or bullets to fit {MAX_PAGES} pages.",
        )


@rule("contact-name", "content", "fail", "Name present")
def contact_name(inp: CheckInput) -> Iterator[Issue]:
    data = _contact_data(inp)
    if data is None:
        yield Issue(
            "Contact section hidden",
            "The contact section is disabled, so the resume has no name, email or phone.",
            "An ATS creates the candidate record from the contact block. Enable the "
            "Contact section.",
            Location("contact"),
        )
    elif not text_of(data.get("name")).strip():
        yield Issue(
            "Name missing",
            "The resume has no name.",
            "An ATS files the resume under the candidate's name. Fill in Name in Contact.",
            Location("contact", field="name"),
        )


@rule("contact-email", "content", "fail", "Valid email address")
def contact_email(inp: CheckInput) -> Iterator[Issue]:
    data = _contact_data(inp)
    if data is None:
        return  # contact-name reports the hidden section
    email = text_of(data.get("email")).strip()
    where = Location("contact", field="email")
    if not email:
        yield Issue("Email missing", "The resume has no email address.",
                    "Recruiters contact candidates by email, and an ATS rejects or "
                    "de-duplicates records by it. Fill in Email in Contact.", where)
    elif not EMAIL.match(email):
        yield Issue("Email looks invalid", f"'{quote(email)}' is not an email address.",
                    "An ATS can't parse a malformed email, so the record has none. "
                    "Use the form name@example.com.", where)


@rule("contact-phone", "content", "warn", "Phone number present")
def contact_phone(inp: CheckInput) -> Iterator[Issue]:
    data = _contact_data(inp)
    if data is None:
        return
    phone = text_of(data.get("phone")).strip()
    digits = len(re.sub(r"\D", "", phone))
    where = Location("contact", field="phone")
    if not phone:
        yield Issue("Phone missing", "The resume has no phone number.",
                    "Most ATS forms expect a phone number. Fill in Phone in Contact.", where)
    elif not PHONE_DIGITS[0] <= digits <= PHONE_DIGITS[1]:
        yield Issue("Phone number looks wrong",
                    f"'{quote(phone)}' has {digits} digits.",
                    f"Phone parsers expect {PHONE_DIGITS[0]}–{PHONE_DIGITS[1]} digits. "
                    "Include the country code, e.g. +1 555 0100 123.", where)


@rule("experience-present", "content", "warn", "Work experience listed")
def experience_present(inp: CheckInput) -> Iterator[Issue]:
    if not items(enabled_section(inp.main, "experience")):
        yield Issue(
            "No work experience",
            "The resume lists no work experience.",
            "ATS ranking is built around job titles and dates. Enable the Experience "
            "section and add your jobs.",
            Location("experience"),
        )


@rule("job-fields", "content", "fail", "Every job has a title, employer and dates")
def job_fields(inp: CheckInput) -> Iterator[Issue]:
    for job in items(enabled_section(inp.main, "experience")):
        needed = ["position_name", "organization_name", "start_date"]
        if not job.get("is_ongoing"):
            needed.append("end_date")
        for field in needed:
            if not text_of(job.get(field)).strip("_- "):
                yield Issue(
                    f"{_label(field)} missing",
                    f"{_job_name(job)} has no {_label(field).lower()}.",
                    "An ATS reads each job as title, employer and date range; a missing "
                    "part drops the job or miscounts your experience. Fill it in, or "
                    "mark the job as ongoing.",
                    Location("experience", job.get("uid"), field),
                )


def _parse_date(value: object) -> tuple[int, ...] | None:
    """(year[, month[, day]]) of an ISO-ish date, or None."""
    if not isinstance(value, str):
        return None
    match = _DATE.match(value.strip().strip("_").rstrip("-_"))
    if not match:
        return None
    parts = [int(p) for p in match.groups() if p is not None]
    if len(parts) > 1 and not 1 <= parts[1] <= 12:
        parts = parts[:1]
    return tuple(parts)


def _before(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    """a is earlier than b, compared at their common precision."""
    n = min(len(a), len(b))
    return a[:n] < b[:n]


_DATED = (
    ("experience", lambda n: _job_name(n)),
    ("education", lambda n: f"'{quote(text_of(n.get('degree')) or text_of(n.get('school')))}'"),
    ("projects", lambda n: f"'{quote(text_of(n.get('name')))}'"),
)


@rule("date-sanity", "content", "warn", "Dates are in order and not in the future")
def date_sanity(inp: CheckInput) -> Iterator[Issue]:
    today = (inp.today.year, inp.today.month, inp.today.day)
    for kind, name in _DATED:
        for node in items(enabled_section(inp.main, kind)):
            start, end = _parse_date(node.get("start_date")), _parse_date(node.get("end_date"))
            if start and end and not node.get("is_ongoing") and _before(end, start):
                yield Issue("End date before start date",
                            f"{name(node)} ends before it starts.",
                            "An ATS computes years of experience from these dates; a "
                            "reversed range counts as zero or is rejected. Fix the dates.",
                            Location(kind, node.get("uid"), "end_date"))
            if start and _before(today[:len(start)], start):
                yield Issue("Start date in the future",
                            f"{name(node)} starts in the future.",
                            "A future start date reads as a typo to an ATS and a "
                            "recruiter. Check the year.",
                            Location(kind, node.get("uid"), "start_date"))


@rule("date-format", "content", "warn", "Dates include the month")
def date_format(inp: CheckInput) -> Iterator[Issue]:
    style = inp.main.get("style") if isinstance(inp.main.get("style"), dict) else {}
    fmt = text_of(style.get("date_format")) or "YYYY"
    if "MM" not in fmt:
        yield Issue(
            "Dates without months",
            f"Dates are printed as '{fmt}', with years only.",
            "With years alone an ATS can't compute months of experience (2019–2020 "
            "may be 1 or 23 months). Choose a format with the month in Settings → "
            "Date format, e.g. MMM YYYY.",
        )


@rule("education-fields", "content", "warn", "Education entries are complete")
def education_fields(inp: CheckInput) -> Iterator[Issue]:
    for node in items(enabled_section(inp.main, "education")):
        for field in ("degree", "school"):
            if not text_of(node.get(field)).strip():
                yield Issue(f"{_label(field)} missing",
                            f"An education entry has no {_label(field).lower()}.",
                            "An ATS reads education as degree + school; fill in both.",
                            Location("education", node.get("uid"), field))


@rule("skills-present", "content", "warn", "Skills listed")
def skills_present(inp: CheckInput) -> Iterator[Issue]:
    if not items(enabled_section(inp.main, "keywords")):
        yield Issue(
            "No skills section",
            "The resume lists no skills.",
            "Recruiters search an ATS by skill keywords. Enable Skills / Keywords and "
            "add the skills the job asks for.",
            Location("keywords"),
        )


@rule("bullets", "content", "warn", "Jobs have concise bullet points")
def bullets(inp: CheckInput) -> Iterator[Issue]:
    for job in items(enabled_section(inp.main, "experience")):
        nodes = [b for b in job.get("bullets") or [] if isinstance(b, dict)]
        if not nodes:
            yield Issue("Job without bullet points", f"{_job_name(job)} has no bullet points.",
                        "Bullet points carry the keywords an ATS ranks on. Add a few.",
                        Location("experience", job.get("uid")))
        for bullet in nodes:
            text = text_of(bullet.get("text")).strip()
            where = Location("experience", bullet.get("uid"), "text")
            if not text:
                yield Issue("Empty bullet point", f"{_job_name(job)} has an empty bullet point.",
                            "An empty bullet prints a stray marker. Write it or remove it.",
                            where)
            elif len(text) > MAX_BULLET_CHARS:
                yield Issue("Long bullet point",
                            f"A bullet point of {_job_name(job)} has {len(text)} characters.",
                            f"Bullets over {MAX_BULLET_CHARS} characters get truncated by "
                            "some parsers and skimmed by recruiters. Split it.", where)


def _bad_chars(text: str) -> list[str]:
    bad = []
    for char in dict.fromkeys(text):
        category = unicodedata.category(char)
        if (category in ("Co", "Cs") or (category == "Cc" and not char.isspace())
                or (category == "So" and char not in ALLOWED_SYMBOLS)
                or 0x2500 <= ord(char) <= 0x257F):
            bad.append(char)
    return bad


def _text_nodes(main: dict) -> Iterator[tuple[str, dict, str | None]]:
    """(kind, node, uid) of every node of every enabled section."""
    for sec in main.get("sections") or []:
        if not isinstance(sec, dict) or not sec.get("enabled"):
            continue
        kind = text_of(sec.get("kind"))
        data = sec.get("data")
        if isinstance(data, dict):
            yield kind, data, None
            for site in data.get("websites") or []:
                if isinstance(site, dict):
                    yield kind, site, site.get("uid")
        for node in items(sec):
            yield kind, node, node.get("uid")
            for bullet in node.get("bullets") or []:
                if isinstance(bullet, dict):
                    yield kind, bullet, bullet.get("uid")


def _describe(chars: list[str]) -> str:
    shown = ", ".join(f"'{c}' ({codepoint(c)})" if c.isprintable() else codepoint(c)
                      for c in chars[:5])
    return shown + (f" and {len(chars) - 5} more" if len(chars) > 5 else "")


@rule("special-chars", "content", "warn", "No emoji or unusual characters")
def special_chars(inp: CheckInput) -> Iterator[Issue]:
    for kind, node, uid in _text_nodes(inp.main):
        for field, value in node.items():
            if field in _SKIP_KEYS or not isinstance(value, str):
                continue
            bad = _bad_chars(value)
            if bad:
                yield Issue(
                    "Unusual characters",
                    f"{_label(field)} contains characters an ATS may not read: "
                    f"{_describe(bad)}.",
                    "Emoji, icons, private-use and box-drawing characters often extract "
                    "as '?' or vanish, breaking the words around them. Use plain text.",
                    Location(kind, uid, field),
                )


_LINK_FIELDS = (("contact", "url"), ("experience", "organization_website"),
                ("education", "school_url"), ("projects", "link"))


def _link_nodes(main: dict, kind: str) -> list[dict]:
    sec = enabled_section(main, kind)
    if kind == "contact":
        data = (sec or {}).get("data")
        sites = data.get("websites") if isinstance(data, dict) else None
        return [s for s in sites or [] if isinstance(s, dict)]
    return items(sec)


@rule("links", "content", "warn", "Links are full web addresses")
def links(inp: CheckInput) -> Iterator[Issue]:
    for kind, field in _LINK_FIELDS:
        for node in _link_nodes(inp.main, kind):
            url = text_of(node.get(field)).strip()
            if url and not url.lower().startswith(("http://", "https://")):
                yield Issue("Link without http(s)://",
                            f"'{quote(url)}' is not a full web address.",
                            "Without http:// or https:// the link isn't clickable and "
                            "parsers may not recognise it as a URL. Add https://.",
                            Location(kind, node.get("uid"), field))
            if kind == "contact" and url and not text_of(node.get("label")).strip():
                yield Issue("Website without a label", f"The link '{quote(url)}' has no label.",
                            "An empty label prints nothing, so the link is invisible to "
                            "an ATS. Give it a label such as 'GitHub'.",
                            Location(kind, node.get("uid"), "label"))


RULES = [page_count, contact_name, contact_email, contact_phone, experience_present,
         job_fields, date_sanity, date_format, education_fields, skills_present, bullets,
         special_chars, links]
