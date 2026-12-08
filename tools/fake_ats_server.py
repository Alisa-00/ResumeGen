"""
tools/fake_ats_server.py
A fake online ATS provider for the tests of the online ATS checks
(docs/plans/ats-online.md). Binds to 127.0.0.1 ONLY; it never makes a
network call itself. It records every request it receives and answers with
the reply function it is given (default: a small JSON object);
``affinda_parser_body`` builds what Affinda's Resume Parser would answer,
``edenai_reply`` what Eden AI's upload / parse / delete calls would.

Used in-process by the tests: ``FakeAts(...)`` as a context manager.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"  # loopback only, never configurable



def affinda_parser_body(truth, *, org_suffix: dict[int, str] | None = None,
                        links: int | None = None) -> dict:
    """An Affinda Resume Parser (v1) response that read ``truth`` (an
    ats.truth.Truth: what was sent) correctly, except: job i's employer gets
    ``org_suffix[i]`` appended, and only the first ``links`` links are read.
    The shape is that of a real response to the synthetic sample."""
    def point(ym) -> dict:
        return {"date": f"{ym[0]:04d}-{ym[1] or 1:02d}-01",
                "precision": "month" if ym[1] else "year"}

    given, _, family = (truth.name.text if truth.name else "").partition(" ")
    jobs = []
    for i, job in enumerate(truth.jobs):
        jobs.append({
            "jobTitle": job.title.text if job.title else None,
            "organization": (job.org.text if job.org else "") + (org_suffix or {}).get(i, ""),
            "dateRange": {"start": point(job.start_ym) if job.start_ym else {},
                          "end": {"current": True} if job.ongoing else
                          point(job.end_ym) if job.end_ym else {}}})
    urls = [u.text for u in truth.urls][:links]
    return {"data": {
        "person": {"name": {"given": given, "family": family}},
        "contact": {"emails": [truth.email.text] if truth.email else [],
                    "phoneNumbers": [{"raw": truth.phone.text}] if truth.phone else [],
                    "websites": [{"url": u} for u in urls]},
        "workExperience": jobs,
        "education": [{"qualification": e.degree.text if e.degree else "",
                       "institution": e.school.text if e.school else "",
                       "fieldsOfStudy": []} for e in truth.education],
        "skills": [{"text": s.text, "name": s.text} for s in truth.skills]},
        "meta": {"schemaVersion": "1.0"}}


def edenai_parser_body(truth, *, org_suffix: dict[int, str] | None = None,
                       links: int | None = None, provider: str = "affinda") -> dict:
    """An Eden AI universal-ai resume-parser response (its standard schema)
    that read ``truth`` correctly, with the same exceptions as
    ``affinda_parser_body``. Current jobs end on "Present" (other parsers:
    empty, or Affinda's day of the parse). The shape is that of real
    responses to the synthetic sample."""
    def day(ym) -> str | None:
        return f"{ym[0]:04d}-{ym[1] or 1:02d}-01" if ym else None

    first, _, last = (truth.name.text if truth.name else "").partition(" ")
    jobs = [{"title": job.title.text if job.title else None,
             "company": (job.org.text if job.org else "") + (org_suffix or {}).get(i, ""),
             "start_date": day(job.start_ym),
             "end_date": "Present" if job.ongoing else day(job.end_ym),
             "location": {"formatted_location": None}, "description": None}
            for i, job in enumerate(truth.jobs)]
    return {
        "status": "success", "cost": "0.070000000", "provider": provider, "feature": "ocr",
        "subfeature": "resume_parser", "output_format": "full", "error": None,
        "original_response": None,
        "output": {"extracted_data": {
            "personal_infos": {
                "name": {"first_name": first, "last_name": last,
                         "raw_name": truth.name.text if truth.name else None},
                "mails": [truth.email.text] if truth.email else [],
                "phones": [truth.phone.text] if truth.phone else [],
                "urls": [u.text for u in truth.urls][:links]},
            "education": {"entries": [
                {"title": e.degree.text if e.degree else None,
                 "establishment": e.school.text if e.school else None,
                 "accreditation": None} for e in truth.education]},
            "work_experience": {"entries": jobs},
            "skills": [{"name": s.text, "type": "Specialized Skill"} for s in truth.skills]}}}


def edenai_reply(parse_body: dict | None = None, *, upload: int = 200, parse: int = 200,
                 delete: int = 200, file_id: str = "file-eden-test"):
    """A reply function for FakeAts answering Eden AI's three calls."""
    def reply(got: "Received") -> tuple[int, list, bytes]:
        if got.path == "/v3/upload":
            status, body = upload, ({"file_id": file_id} if upload == 200 else
                                    {"detail": "Invalid API key"})
        elif got.path == "/v3/universal-ai":
            status, body = parse, (parse_body if parse == 200 else
                                   {"detail": "Insufficient AI credit. Please top up your "
                                              "balance."})
        elif got.path == "/v3/upload/delete":
            status, body = delete, {"deleted_count": 1} if delete == 200 else {"detail": "x"}
        else:
            status, body = 404, {"detail": "Not Found"}
        return status, [("Content-Type", "application/json")], json.dumps(body).encode()

    return reply


@dataclass
class Received:
    method: str
    path: str
    headers: dict
    body: bytes


@dataclass
class FakeAts:
    """A loopback server. ``reply(received) -> (status, headers, body bytes)``."""

    reply: object = None
    port: int = 0
    received: list[Received] = field(default_factory=list)
    connections: int = 0

    def __enter__(self) -> FakeAts:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                fake.connections += 1
                super().setup()

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                got = Received(self.command, self.path, dict(self.headers.items()),
                               self.rfile.read(length))
                fake.received.append(got)
                status, headers, body = (fake.reply or default_reply)(got)
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client stopped reading (the size-cap test)
                self.close_connection = True

            do_POST = do_PUT = do_GET = _handle

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer((HOST, self.port), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/check"


def default_reply(got: Received) -> tuple[int, list, bytes]:
    issues = [{"code": "length", "severity": "warning", "title": "Resume length",
               "message": f"The upload was {len(got.body)} bytes.", "hint": "Nothing to do."}]
    return 200, [("Content-Type", "application/json")], json.dumps({"issues": issues}).encode()
