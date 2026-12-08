"""
ats/simparse.py
A simulated ATS parser: reads the extracted text lines (PDFium's order, what
most extractors give) the way a basic ATS does, and returns a ParsedResume
(ats/parsed.py). It never looks at the resume document; the checker compares
its result with the ground truth (ats/truth.py) to report what a parser would
likely get wrong.

Heuristics (kept simple and explainable, like the parsers they stand for):
  1. Headings: a line that is a standard section name (ats/headings.py).
  2. Contact block: the lines before the first heading. The name is its first
     line that holds no email, phone or URL. Email, phone and URLs are found by
     pattern in the block (then anywhere, as many ATSs fall back to).
  3. Sections: every line belongs to the last heading above it.
  4. Jobs (Experience): each date range ("Mar 2020 – Present", "03/2020 -
     2021", "2019 to 2020") on a non-bullet line starts a job. Its header is
     that line without the dates, joined with the non-bullet line above it
     (a wrapped header), or the two lines above when the dates stand on their
     own line. Title and employer are the header split at the first separator
     (" | ", " · ", " — ", " at ", ", "). A job runs to the next one.
  5. Skills: the Skills section split on commas, semicolons, bars, bullets and
     line breaks after a separator.
Qt-free, no I/O.
"""

from __future__ import annotations

import re
import unicodedata

from ats.headings import kind_for
from ats.parsed import ParsedJob, ParsedResume
from ats.truth import YearMonth

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
           "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
          r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DATE = rf"(?:{_MONTH}\.?\s+\d{{4}}|\d{{1,2}}/\d{{4}}|\d{{4}}-\d{{1,2}}(?!\d)|\d{{4}})"
_NOW = r"(?:present|current|now|today|ongoing)"
DATE_RANGE = re.compile(
    rf"(?<![\w/])(?P<start>{_DATE})\s*(?:–|—|-|to|until)\s*(?P<end>{_DATE}|{_NOW})?(?![\w/])",
    re.I)
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")  # anchored: linear on long runs
PHONE = re.compile(r"\+?\(?\d[\d\s().-]{5,}\d")
URL = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|net|org|io|dev|me|co)(?:/\S*)?",
                 re.I)
_YEAR_RANGE = re.compile(r"^\d{4}\s*-\s*\d{4}$")
_SEPARATORS = (" | ", " · ", " — ", " – ", " at ", ", ")
_SKILL_SPLIT = re.compile(r"\s*[,;|•·▪◦]\s*")
_BULLETS = "•◦▪‣-–*·"
_FOLD = str.maketrans({"￾": "-", "\xad": "", "​": ""})


def _clean(line: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", line).translate(_FOLD).split())


def text_lines(raw: str) -> list[str]:
    """The non-empty lines of an extracted text, whitespace collapsed."""
    return [c for c in (_clean(line) for line in re.split(r"[\r\n]+", raw)) if c]


def _is_bullet(line: str) -> bool:
    return line[:1] in _BULLETS and line[1:2] == " "


def parse_date(text: str | None) -> YearMonth | None:
    """(year, month or None) of a printed date, or None."""
    if not text:
        return None
    text = text.strip().lower().rstrip(".")
    m = re.fullmatch(rf"({_MONTH})\.?\s+(\d{{4}})", text, re.I)
    if m:
        return int(m.group(2)), _MONTHS[m.group(1).lower()[:3]]
    m = re.fullmatch(r"(\d{1,2})/(\d{4})", text) or re.fullmatch(r"(\d{4})-(\d{1,2})", text)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        year, month = (b, a) if "/" in text else (a, b)
        return year, month if 1 <= month <= 12 else None
    m = re.fullmatch(r"\d{4}", text)
    return (int(text), None) if m else None


def _phone(text: str) -> str | None:
    for m in PHONE.finditer(text):
        value = m.group(0).strip()
        digits = re.sub(r"\D", "", value)
        if 7 <= len(digits) <= 15 and not _YEAR_RANGE.match(value):
            return value
    return None


def _contact(block: list[str], everything: str) -> tuple[str | None, str | None, str | None,
                                                         tuple[str, ...]]:
    text = "\n".join(block)
    name = next((line for line in block
                 if not EMAIL.search(line) and not _phone(line) and not URL.search(line)
                 and len(line.split()) <= 6), None)
    email = EMAIL.search(text) or EMAIL.search(everything)
    phone = _phone(text) or _phone(everything)
    urls = tuple(m.group(0) for m in URL.finditer(text) if "@" not in m.group(0))
    return name, email.group(0) if email else None, phone, urls


def _split_header(text: str) -> tuple[str | None, str | None]:
    text = text.strip(" |·,-–—")
    for sep in _SEPARATORS:
        if sep in text:
            title, org = text.split(sep, 1)
            return title.strip() or None, org.strip(" |·,") or None
    return text or None, None


def _job_starts(lines: list[str]) -> list[tuple[int, int, re.Match, str]]:
    """(first header line, date line, date match, header text) per job. A
    header that wrapped onto the line before the dates is joined back, as
    parsers join wrapped lines."""
    starts: list[tuple[int, int, re.Match, str]] = []
    for i, line in enumerate(lines):
        if _is_bullet(line):
            continue
        m = DATE_RANGE.search(line)
        if m is None:
            continue
        rest = (line[:m.start()] + " " + line[m.end():]).strip()
        floor = starts[-1][1] if starts else -1  # the previous job's date line
        above: list[int] = []  # wrapped header lines right above the dates
        for j in range(i - 1, max(floor, i - (1 if rest else 2) - 1), -1):
            if _is_bullet(lines[j]) or DATE_RANGE.search(lines[j]):
                break
            above.insert(0, j)
        head = " ".join([*(lines[j] for j in above), rest]).strip()
        starts.append((above[0] if above else i, i, m, head))
    return starts


def _jobs(lines: list[str]) -> tuple[ParsedJob, ...]:
    starts = _job_starts(lines)
    jobs = []
    for n, (header, date_line, m, head) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        title, org = _split_header(head)
        if org is None and date_line + 1 < end and not _is_bullet(lines[date_line + 1]):
            org = lines[date_line + 1]
        finish = m.group("end")
        ongoing = bool(finish and re.fullmatch(_NOW, finish, re.I))
        jobs.append(ParsedJob(
            title=title, org=org,
            start=parse_date(m.group("start")),
            end=None if ongoing else parse_date(finish),
            ongoing=ongoing,
            raw="\n".join(lines[header:end]),
            date_text=m.group(0),
        ))
    return tuple(jobs)


def _skills(lines: list[str]) -> tuple[str, ...]:
    joined = ""
    for line in lines:
        bullet = _is_bullet(line)
        text = line[2:] if bullet else line
        if joined and not re.search(r"[,;|•·▪◦]\s*$", joined):
            joined += ", " if bullet else " "
        joined += text
    return tuple(s.strip() for s in _SKILL_SPLIT.split(joined) if s.strip())


def parse(raw_text: str) -> ParsedResume:
    """Parse an extracted resume text like a basic ATS."""
    lines = text_lines(raw_text)
    sections: dict[str, list[str]] = {}
    order: list[str] = []
    contact: list[str] = []
    current: str | None = None
    for line in lines:
        kind = kind_for(line) if len(line) <= 60 else None
        if kind is not None:
            current = kind
            if kind not in sections:
                order.append(kind)
            sections.setdefault(kind, [])
            continue
        if current is None:
            contact.append(line)
        else:
            sections[current].append(line)
    name, email, phone, urls = _contact(contact, "\n".join(lines))
    return ParsedResume(
        name=name, email=email, phone=phone, urls=urls,
        sections=tuple(order),
        section_text={k: "\n".join(v) for k, v in sections.items()},
        jobs=_jobs(sections.get("experience", [])),
        skills=_skills(sections.get("keywords", [])),
    )
