"""
Affinda Resume Parser: ONE call per check.

  POST https://resume-parser.<region>/v1/resumes/parse   (multipart: only the PDF)

No workspace, no document type, nothing to set up in the Affinda app; the
response carries no document id. ``read(body)`` turns the response into an
ats/parsed.py ParsedResume, which ats_online/compare.py compares with what
was sent. Shape: tools/online_trial.py runs of the synthetic sample
(2026-12-07). No I/O.
"""

from __future__ import annotations

from ats.parsed import ParsedJob, ParsedResume
from ats.truth import YearMonth, year_month
from ats_online.providers._http import JSON_HEADERS, Step, bearer, multipart
from ats_online.strategies._base import HttpRequest

# The account's region (its API instance) -> the Resume Parser's host. All three
# answer on /v1/resumes/parse (401 without a key, 2026-12-08); EU parsed resumes.
PARSER_HOSTS = {
    "api.affinda.com": "resume-parser.affinda.com",
    "api.us1.affinda.com": "resume-parser.us1.affinda.com",
    "api.eu1.affinda.com": "resume-parser.eu1.affinda.com",
}
PATH = "/v1/resumes/parse"


def endpoint(account: dict) -> str:
    """The https URL the account's parser is called at."""
    return f"https://{PARSER_HOSTS[account['region']]}{PATH}"


def upload_request(account: dict, pdf: bytes, base: str | None = None,
                   url: str | None = None) -> HttpRequest:
    """The one request. ``url`` replaces the endpoint, ``base`` only its
    scheme + host (loopback tests)."""
    url = url or (base + PATH if base else endpoint(account))
    body, parts, content_type = multipart({}, pdf)
    return HttpRequest("POST", url, (*JSON_HEADERS, bearer(account["api_key"]),
                                     ("Content-Type", content_type)), body, parts)


def steps(account: dict, pdf: bytes, base: str | None = None) -> list[Step]:
    return [Step("parse (Resume Parser)", upload_request(account, pdf, base),
                 sends_resume=True)]


# ── reading a response ───────────────────────────────────────────────────


def _str(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _join(*parts: object) -> str:
    return " ".join(p for p in (_str(x) for x in parts) if p)


def _ym(point: dict) -> YearMonth | None:
    """(year, month) of a date point; month None at year precision."""
    ym = year_month(point.get("date"))
    return (ym[0], None) if ym and point.get("precision") == "year" else ym


def _job(job: dict) -> ParsedJob:
    dates = _dict(job.get("dateRange"))
    start, end = _dict(dates.get("start")), _dict(dates.get("end"))
    current = bool(end.get("current"))
    return ParsedJob(
        title=_str(job.get("jobTitle")), org=_str(job.get("organization")),
        start=_ym(start), end=None if current else _ym(end), ongoing=current,
        raw=_join(job.get("jobTitle"), job.get("organization"),
                  _dict(job.get("location")).get("raw"), job.get("description")),
        date_text=_join(start.get("date"), "current" if current else end.get("date")))


def read(body: object) -> ParsedResume:
    """What Affinda read, from its JSON response."""
    data = _dict(_dict(body).get("data"))
    if not data:
        raise ValueError("Affinda returned no parsed data.")
    person, contact = _dict(data.get("person")), _dict(data.get("contact"))
    name = _dict(person.get("name"))
    education = " \n".join(
        _join(e.get("qualification"), *_list(e.get("fieldsOfStudy")), e.get("institution"))
        for e in map(_dict, _list(data.get("education"))))
    return ParsedResume(
        name=_join(name.get("given"), name.get("middle"), name.get("family")) or None,
        email=next(iter(_list(contact.get("emails"))), None),
        phone=_str(_dict(next(iter(_list(contact.get("phoneNumbers"))), {})).get("raw")),
        urls=tuple(u for w in map(_dict, _list(contact.get("websites")))
                   if (u := _str(w.get("url")))),
        section_text={"education": education} if education else {},
        jobs=tuple(_job(_dict(j)) for j in _list(data.get("workExperience"))),
        skills=tuple(s for sk in map(_dict, _list(data.get("skills")))
                     for s in (_str(sk.get("text")), _str(sk.get("name"))) if s))
