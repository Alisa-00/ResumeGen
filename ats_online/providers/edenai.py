"""
Eden AI (v3): THREE calls to api.edenai.run, all with the account's bearer key.
  1. POST /v3/upload (multipart): the PDF, expires_in_days=1 → file_id
  2. POST /v3/universal-ai {"model": "ocr/resume_parser/<parser>",
                            "input": {"file": file_id}} → the parsed resume
  3. POST /v3/upload/delete {"file_ids": [file_id]}: also after a failed parse
Docs: edenai.co/docs/v3/expert-models/features/ocr/resume-parser,
/docs/api-reference/files-management/upload-file, .../delete-files-by-ids.

Only the upload carries the resume (the PDF); the parse and delete calls carry
the upload's file id and the parser's name. Before Send, the review page shows
them with a placeholder id (``Step.preview``). ``read(body)`` turns the parse
response (Eden AI's standard resume schema, the same for every parser) into an
ats/parsed.py ParsedResume. Shapes: tools/online_trial.py runs of the
synthetic sample (2026-12-08; parsers affinda, extracta, klippa, openai).
No I/O.
"""

from __future__ import annotations

from datetime import date

from ats.parsed import ParsedJob, ParsedResume
from ats.truth import YearMonth, year_month
from ats_online.providers._http import (
    JSON_HEADERS, Step, bearer, multipart, post_json, read_json,
)
from ats_online.strategies._base import HttpRequest, HttpResponse, StrategyError

HOST = "https://api.edenai.run"
UPLOAD_PATH = "/v3/upload"
PREVIEW_ID = "<file_id from the upload's response>"


def upload_request(account: dict, pdf: bytes, base: str | None = None) -> HttpRequest:
    body, parts, content_type = multipart({"expires_in_days": "1"}, pdf)
    return HttpRequest("POST", f"{base or HOST}{UPLOAD_PATH}",
                       (*JSON_HEADERS, bearer(account["api_key"]),
                        ("Content-Type", content_type)), body, parts)


def file_id(response: HttpResponse) -> str:
    data = read_json(response, "Eden AI upload")
    fid = data.get("file_id") if isinstance(data, dict) else None
    if not isinstance(fid, str) or not fid:
        raise StrategyError("Eden AI upload: no file_id in the response.")
    return fid


def parse_request(account: dict, fid: str, base: str | None = None) -> HttpRequest:
    return post_json(f"{base or HOST}/v3/universal-ai", account["api_key"],
                     {"model": f"ocr/resume_parser/{account['model']}",
                      "input": {"file": fid}})


def delete_request(account: dict, fid: str, base: str | None = None) -> HttpRequest:
    return post_json(f"{base or HOST}/v3/upload/delete", account["api_key"],
                     {"file_ids": [fid]})


def steps(account: dict, pdf: bytes, base: str | None = None) -> list[Step]:
    return [
        Step("upload the PDF (expires in 1 day)", upload_request(account, pdf, base),
             sends_resume=True),
        Step("parse it", lambda done: parse_request(account, file_id(done[0]), base),
             preview=parse_request(account, PREVIEW_ID, base)),
        Step("delete the upload", lambda done: delete_request(account, file_id(done[0]), base),
             cleanup=True, preview=delete_request(account, PREVIEW_ID, base)),
    ]


# ── reading the parse response ───────────────────────────────────────────

_ONGOING = frozenset({"present", "current", "now", "today", "ongoing"})


def _str(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _join(*parts: object) -> str:
    return " ".join(p for p in (_str(x) for x in parts) if p)


def _end(value: object, start: YearMonth | None, today: date) -> tuple[YearMonth | None, bool]:
    """(end, ongoing). Parsers write a current job's end as "Present", leave it
    empty, or (Affinda via Eden AI) put the day of the parse."""
    text = _str(value)
    if text is None:
        return None, start is not None
    if text.casefold() in _ONGOING:
        return None, True
    ym = year_month(text)
    if ym is not None and ym[1] is not None and (ym[0], ym[1]) >= (today.year, today.month):
        return None, True
    return ym, False


def _job(job: dict, today: date) -> ParsedJob:
    start = year_month(job.get("start_date"))
    end, ongoing = _end(job.get("end_date"), start, today)
    location = _dict(job.get("location"))
    return ParsedJob(
        title=_str(job.get("title")), org=_str(job.get("company")), start=start, end=end,
        ongoing=ongoing,
        raw=_join(job.get("title"), job.get("company"),
                  location.get("formatted_location") or location.get("raw_input_location"),
                  job.get("description")),
        date_text=_join(job.get("start_date"), "present" if ongoing else job.get("end_date")))


def read(body: object, today: date | None = None) -> ParsedResume:
    """What Eden AI's parser read, from the universal-ai response. Raises
    ValueError when the parse failed (``status`` not "success", ``error``)."""
    data = _dict(body)
    if data.get("status") != "success" or data.get("error"):
        error = data.get("error") or data.get("detail") or data.get("status") or "no result"
        raise ValueError(f"Eden AI: the parse failed: {str(error)[:300]}")
    extracted = _dict(_dict(data.get("output")).get("extracted_data"))
    if not extracted:
        raise ValueError("Eden AI returned no parsed data.")
    today = today or date.today()
    person = _dict(extracted.get("personal_infos"))
    name = _dict(person.get("name"))
    education = " \n".join(
        _join(e.get("title"), e.get("accreditation"), e.get("establishment"))
        for e in map(_dict, _list(_dict(extracted.get("education")).get("entries"))))
    return ParsedResume(
        name=_str(name.get("raw_name")) or _join(name.get("first_name"), name.get("middle"),
                                                 name.get("last_name")) or None,
        email=next((m for m in map(_str, _list(person.get("mails"))) if m), None),
        phone=next((p for p in map(_str, _list(person.get("phones"))) if p), None),
        urls=tuple(u for u in map(_str, _list(person.get("urls"))) if u),
        section_text={"education": education} if education else {},
        jobs=tuple(_job(_dict(j), today) for j in
                   _list(_dict(extracted.get("work_experience")).get("entries"))),
        skills=tuple(s for s in (_str(_dict(sk).get("name"))
                                 for sk in _list(extracted.get("skills"))) if s))
