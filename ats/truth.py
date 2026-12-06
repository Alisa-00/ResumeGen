"""
ats/truth.py
What a parser should extract from a resume, field by field: the ground truth
the simulated parser (ats/simparse.py) and any parsed result are compared with
(ats/parsed.py). Built from the view model (what is printed) and ``main``
(locations, ISO dates). Qt-free, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ats.model import Location

YearMonth = tuple[int, "int | None"]

_ISO = re.compile(r"^(\d{4})(?:-(\d{1,2}))?")


@dataclass(frozen=True)
class Value:
    text: str
    location: Location


@dataclass(frozen=True)
class JobTruth:
    uid: str | None
    title: Value | None
    org: Value | None
    start: str  # as printed ("Mar 2022"), "" when not printed
    end: str  # as printed, "" for none / ongoing
    ongoing: bool
    start_ym: YearMonth | None  # from the ISO value
    end_ym: YearMonth | None  # None: ongoing or empty


@dataclass(frozen=True)
class EduTruth:
    uid: str | None
    degree: Value | None
    school: Value | None


@dataclass(frozen=True)
class Truth:
    name: Value | None
    email: Value | None
    phone: Value | None
    urls: tuple[Value, ...]
    jobs: tuple[JobTruth, ...]
    education: tuple[EduTruth, ...]
    skills: tuple[Value, ...]
    sections: tuple[str, ...]  # enabled kinds with content, in print order


def year_month(value: object) -> YearMonth | None:
    """(year, month or None) of an ISO-ish date string, or None."""
    if not isinstance(value, str):
        return None
    match = _ISO.match(value.strip())
    if not match:
        return None
    month = int(match.group(2)) if match.group(2) else None
    return int(match.group(1)), month if month and 1 <= month <= 12 else None


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _value(text: object, kind: str, uid: str | None = None,
           field: str | None = None) -> Value | None:
    text = _text(text)
    return Value(text, Location(kind, uid, field)) if text else None


def _sections(main: dict | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for section in (main or {}).get("sections") or []:
        if isinstance(section, dict) and isinstance(section.get("kind"), str):
            out[section["kind"]] = section
    return out


def _pairs(views: object, nodes: object) -> Iterable[tuple[dict, dict]]:
    nodes = nodes if isinstance(nodes, list) else []
    for i, view in enumerate(views if isinstance(views, list) else []):
        node = nodes[i] if i < len(nodes) and isinstance(nodes[i], dict) else {}
        yield (view if isinstance(view, dict) else {}), node


def _jobs(view: dict, section: dict | None) -> tuple[JobTruth, ...]:
    jobs = []
    for job, node in _pairs(view.get("experiences"), (section or {}).get("items")):
        uid = node.get("uid")
        ongoing = bool(job.get("ongoing"))
        jobs.append(JobTruth(
            uid=uid,
            title=_value(job.get("position"), "experience", uid, "position_name"),
            org=_value(job.get("org"), "experience", uid, "organization_name"),
            start=_text(job.get("start")),
            end="" if ongoing else _text(job.get("end")),
            ongoing=ongoing,
            start_ym=year_month(node.get("start_date")),
            end_ym=None if ongoing else year_month(node.get("end_date")),
        ))
    return tuple(jobs)


def _education(view: dict, section: dict | None) -> tuple[EduTruth, ...]:
    return tuple(
        EduTruth(node.get("uid"),
                 _value(edu.get("degree"), "education", node.get("uid"), "degree"),
                 _value(edu.get("school"), "education", node.get("uid"), "school"))
        for edu, node in _pairs(view.get("education"), (section or {}).get("items"))
    )


def _has_content(view: dict, kind: str) -> bool:
    key = {"experience": "experiences", "keywords": "keywords", "education": "education",
           "projects": "projects", "languages": "languages", "summary": "summary"}.get(kind)
    return bool(view.get(key)) if key else False


def truth_from(view: dict, main: dict | None = None) -> Truth:
    """The ground truth of a rendered resume. Disabled sections contribute
    nothing (they are not printed)."""
    enabled = view.get("sections_enabled") or {}
    sections = _sections(main)
    contact = (view.get("contact") or {}) if enabled.get("contact") else {}
    sites = ((sections.get("contact") or {}).get("data") or {}).get("websites")
    urls = tuple(
        v for site, node in _pairs(contact.get("websites"), sites)
        if (v := _value(site.get("url"), "contact", node.get("uid"), "url"))
    )
    order = [k for k in dict.fromkeys(view.get("section_order") or [])
             if enabled.get(k) and _has_content(view, k)]
    skills = tuple(
        v for name in (view.get("keywords") or []) if enabled.get("keywords")
        if (v := _value(name, "keywords", field="name"))
    )
    return Truth(
        name=_value(contact.get("name"), "contact", field="name"),
        email=_value(contact.get("email"), "contact", field="email"),
        phone=_value(contact.get("phone"), "contact", field="phone"),
        urls=urls,
        jobs=_jobs(view, sections.get("experience")) if enabled.get("experience") else (),
        education=(_education(view, sections.get("education"))
                   if enabled.get("education") else ()),
        skills=skills,
        sections=tuple(order),
    )
