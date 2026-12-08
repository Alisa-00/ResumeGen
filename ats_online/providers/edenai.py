"""
Eden AI (v3): THREE calls to api.edenai.run, all with the account's bearer key.
  1. POST /v3/upload (multipart): the PDF, expires_in_days=1 → file_id
  2. POST /v3/universal-ai {"model": "ocr/resume_parser/<parser>",
                            "input": {"file": file_id}} → the parsed resume
  3. POST /v3/upload/delete {"file_ids": [file_id]}: also after a failed parse
Docs: edenai.co/docs/v3/expert-models/features/ocr/resume-parser,
/docs/api-reference/files-management/upload-file, .../delete-files-by-ids.
"""

from __future__ import annotations

from ats_online.providers._http import (
    JSON_HEADERS, Step, bearer, multipart, post_json, read_json,
)
from ats_online.strategies._base import HttpRequest, HttpResponse, StrategyError

HOST = "https://api.edenai.run"


def upload_request(account: dict, pdf: bytes, base: str | None = None) -> HttpRequest:
    body, parts, content_type = multipart({"expires_in_days": "1"}, pdf)
    return HttpRequest("POST", f"{base or HOST}/v3/upload",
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
        Step("parse it", lambda done: parse_request(account, file_id(done[0]), base)),
        Step("delete the upload", lambda done: delete_request(account, file_id(done[0]), base),
             cleanup=True),
    ]
