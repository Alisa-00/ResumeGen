"""
tests/test_ats_online.py
The online ATS checks without the UI (docs/plans/ats-online.md §9):
network-import scan, config, strategies, de-anonymizing, the leak scan on real
PDFs, and the transport against a LOOPBACK server only (tools/fake_ats_server.py,
127.0.0.1). No test reaches any other host: the non-loopback cases run with
sockets patched to raise.

Run:  QT_QPA_PLATFORM=offscreen uv run python tests/test_ats_online.py
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import random
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from ats_online import config as C, leak, run  # noqa: E402
from ats_online import transport as T  # noqa: E402
from ats_online.accounts import ACCOUNTS  # noqa: E402
from ats_online.compare import EXTRA, OK, WRONG, compare_read, skill_read  # noqa: E402
from ats_online.config import OnlineConfig, Provider  # noqa: E402
from ats_online.providers import affinda, edenai  # noqa: E402
from ats_online.anonymize import anonymize, fold  # noqa: E402
from ats_online.deanonymize import deanonymize_text, is_artifact, to_report  # noqa: E402
from ats_online.outgoing import Outgoing  # noqa: E402
from ats_online.strategies import (  # noqa: E402
    STRATEGIES, HttpRequest, HttpResponse, Payload, RemoteIssue, StrategyError,
)
from ats_online.strategies._base import MULTIPART_FILE_NAME  # noqa: E402
from pdf.extract import pdf_facts  # noqa: E402
from resume.doc import find_section  # noqa: E402
from resume.render import render_full  # noqa: E402
from resume.sample import sample_main  # noqa: E402
from test_ats import NETWORK_MODULES, NoNetwork  # noqa: E402
from test_anonymize import EDGE_CASES, edge_main, typical_main  # noqa: E402
from tools.fake_ats_server import (  # noqa: E402
    FakeAts, affinda_parser_body, edenai_parser_body, edenai_reply,
)

_app = QGuiApplication.instance() or QGuiApplication(sys.argv)
AFFINDA = STRATEGIES["affinda"]
# Every module that may import a network module (§2): the sync client, the
# online checks' transport, and test-only code.
NETWORK_ALLOWED = {"sync/client.py", "ats_online/transport.py", "tools/fake_ats_server.py"}
SKIP_DIRS = {".venv", "venv", ".git", "__pycache__", "node_modules", "server", "tests",
             ".claude"}


def provider(**kw) -> Provider:
    """The Affinda provider a ready account gives (OnlineConfig.builtin_providers)."""
    base = dict(id="affinda", name="Affinda", strategy="affinda",
                url="https://resume-parser.eu1.affinda.com/v1/resumes/parse",
                api_key="aff-secret-0123456789", options={"region": "api.eu1.affinda.com"})
    return Provider(**(base | kw))


_RENDERED: dict[str, tuple] = {}


def outgoing_for(name: str, seed: int = 1) -> tuple[Outgoing, bytes, str, Payload]:
    """(outgoing copy, its PDF, its text, payload) of a resume, anonymized."""
    key = f"{name}:{seed}"
    if key not in _RENDERED:
        builders = {"sample": sample_main, "typical": typical_main,
                    **{f"edge-{i}": (lambda i=i: edge_main(i)) for i in range(len(EDGE_CASES))}}
        main = builders.get(name, lambda: None)()
        if main is None:
            from tools.perf_fixtures import build_fixture

            with tempfile.TemporaryDirectory() as tmp:
                main = build_fixture(Path(tmp) / "f.db", name).doc["main"]
        out = run.prepare(main, rng=random.Random(seed))
        pdf = render_full(out.main_json()).pdf
        text = "\n".join(pdf_facts(pdf).pages)
        _RENDERED[key] = (out, pdf, text, run.build_payload(out.main, pdf, text))
    return _RENDERED[key]


def expect(exc: type, fn, *args, **kw) -> Exception:
    try:
        fn(*args, **kw)
    except exc as e:
        return e
    raise AssertionError(f"expected {exc.__name__}")


# ── §2 the network boundary ──────────────────────────────────────────────


def test_only_the_allowed_modules_import_network_modules() -> None:
    offenders = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if set(rel.parts[:-1]) & SKIP_DIRS or rel.as_posix() in NETWORK_ALLOWED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
                names = [a.value for a in node.args[:1] if isinstance(a, ast.Constant)]
            offenders += [f"{rel}:{node.lineno} {n}" for n in names
                          if str(n).split(".")[0] in NETWORK_MODULES]
    assert not offenders, offenders


def test_transport_is_imported_by_the_dialog_only_at_send() -> None:
    """Nothing but the dialog's Send path names ats_online.transport."""
    users = []
    for path in [*ROOT.glob("ats_online/**/*.py"), *ROOT.glob("ui/**/*.py"), ROOT / "main.py"]:
        text = path.read_text(encoding="utf-8")
        if "transport" in text and path.name != "transport.py":
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "ats_online" and any(
                        a.name == "transport" for a in node.names) or isinstance(
                        node, ast.ImportFrom) and node.module == "ats_online.transport":
                    users.append((path.relative_to(ROOT).as_posix(), node.col_offset))
    assert users == [("ui/ats/online_dialog.py", 4)], users  # inside network_send()


# ── §6 config ────────────────────────────────────────────────────────────


def test_config_defaults_and_never_written_on_load() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cfg.json"
        cfg = OnlineConfig.load(path)
        assert not cfg.enabled and cfg.accounts == {} and not cfg.is_active()
        assert not path.exists(), "loading never creates the file"
        for junk in ("", "{", "[1, 2]", '"x"', '{"enabled": "yes", "providers": 3}'):
            path.write_text(junk)
            cfg = OnlineConfig.load(path)
            assert not cfg.enabled and cfg.accounts == {}, junk
            assert path.read_text() == junk, "loading never rewrites the file"


def test_config_round_trip_and_mode() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cfg.json"
        cfg = OnlineConfig(True, ["affinda"], {"affinda": {
            "enabled": True, "region": "api.eu1.affinda.com", "api_key": "aff-secret-0123456789"}})
        cfg.save(path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        back = OnlineConfig.load(path)
        assert back == cfg and back.is_active()
        assert not list(Path(tmp).glob("*.tmp"))


def test_url_rules_and_old_custom_providers_ignored() -> None:
    for url in ("http://ats.example.com/check", "https://user:pw@ats.example.com/",
                "ftp://ats.example.com/", "", "https://ats.example.com:99999/"):
        assert C.url_problem(url), url
    for url in ("http://127.0.0.1:8765/x", "http://localhost/x", "http://[::1]:9/x",
                "https://ats.example.com/v1/check?x=1"):
        assert C.url_problem(url) is None, url
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cfg.json"
        old = {"enabled": True, "providers": [{"id": "fake", "name": "Fake", "strategy":
                                               "generic_json", "url": "https://ats.invalid/"}],
               "last_selection": ["fake", "affinda"], "extra": 1}
        path.write_text(json.dumps(old))
        cfg = OnlineConfig.load(path)
        assert cfg.enabled and cfg.enabled_providers() == [] and cfg.problems == []
        assert cfg.last_selection == ["affinda"]
        cfg.save(path)
        assert set(json.loads(path.read_text())) == {"enabled", "accounts", "field_rules",
                                                     "last_selection", "select_all"}
        for value, expected in ((True, True), ("yes", False), (1, False), (None, False)):
            path.write_text(json.dumps({"select_all": value}))
            assert OnlineConfig.load(path).select_all is expected, value


def test_field_rules_saved_locally_as_changes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cfg.json"
        cfg = OnlineConfig(field_rules={"contact": {"location": "keep", "name": "person"}})
        cfg.save(path)
        assert json.loads(path.read_text())["field_rules"] == {"contact": {"location": "keep"}}
        back = OnlineConfig.load(path)
        assert back.field_rules == {"contact": {"location": "keep"}}
        assert back.rules()["contact"]["location"] == "keep"
        assert back.rules()["contact"]["name"] == "person"
        raw = json.loads(path.read_text())
        raw["field_rules"] = {"contact": {"location": "evil", "name": "keep"}, "x": {"y": "z"}}
        path.write_text(json.dumps(raw))
        assert OnlineConfig.load(path).field_rules == {"contact": {"name": "keep"}}
        path.write_text(json.dumps({"field_rules": ["not", "a", "dict"]}))
        assert OnlineConfig.load(path).field_rules == {}


# ── §5 strategies ────────────────────────────────────────────────────────


def test_request_shown_and_hashed() -> None:
    _out, pdf, _text, payload = outgoing_for("sample")
    req = AFFINDA.build_request(provider(), payload)
    assert req.method == "POST" and req.url == provider().url and pdf in req.body
    assert f'filename="{MULTIPART_FILE_NAME}"'.encode() in req.body
    assert ("Authorization", "Bearer aff-secret-0123456789") in req.headers
    shown = dict(req.shown_headers())
    assert "aff-secret" not in json.dumps(shown) and "authorization" in req.secret_names()
    assert dict(req.headers)["Content-Type"].startswith("multipart/form-data; boundary=")
    assert [part.name for part in req.parts] == ["file"]
    assert AFFINDA.sends(provider().options) == {"pdf"} and len(req.short_hash) == 12
    assert "style" not in payload.view and "uid" not in json.dumps(payload.view)


def test_strategy_validation() -> None:
    assert AFFINDA.validate_options({"region": "api.eu1.affinda.com"}) == []
    assert AFFINDA.validate_options({"region": "evil.example.com"})
    _o, _p, _t, payload = outgoing_for("sample")
    expect(StrategyError, AFFINDA.build_request, provider(api_key="a\nb"), payload)
    expect(StrategyError, AFFINDA.parse_response, provider(), payload,
           HttpResponse(401, (), b'{"error": "bad key"}'))
    expect(StrategyError, AFFINDA.parse_response, provider(), payload,
           HttpResponse(200, (), b"<html>"))


# ── §5.4 back to the real resume ─────────────────────────────────────────


def test_deanonymize() -> None:
    g = anonymize(sample_main(), rng=random.Random(5))
    name = find_section(g.main, "contact")["data"]["name"]
    email = find_section(g.main, "contact")["data"]["email"]
    first_upper = name.split()[0].upper()
    start = find_section(g.main, "experience")["items"][0]["start_date"]
    assert start.startswith("2022-03"), "dates are sent as typed"
    city = find_section(g.main, "contact")["data"]["location"].split(",")[0]
    text = (f"{first_upper} at {email}: gap before {start[:7]} and in 2021. "
            f"Contact {name.split()[0]} in {city}.")
    back = deanonymize_text(text, g)
    assert back == ("ALEX at alex@example.com: gap before 2022-03 and in 2021. "
                    "Contact Alex in Lisbon."), back


def test_artifact_filter() -> None:
    g = anonymize(sample_main(), rng=random.Random(6))
    org = find_section(g.main, "experience")["items"][0]["organization_name"]
    spelling = RemoteIssue("spell", "warn", "Spelling", f"Unknown word '{org.split()[0]}'", "")
    company = RemoteIssue("org", "warn", "Unrecognized company", "", "", tokens=(org,))
    real = RemoteIssue("spell", "warn", "Spelling", "Unknown word 'recieve'", "")
    other = RemoteIssue("len", "fail", "Too long", f"'{org}' section is long", "")
    assert is_artifact(spelling, g) and is_artifact(company, g)
    assert not is_artifact(real, g) and not is_artifact(other, g)
    report = to_report("p", [spelling, company, real, other], g)
    assert [f.rule_id for f in report.findings] == ["online:p:len", "online:p:spell"]
    assert "Example Corp" in report.findings[0].message


# ── §4.3 the leak scan ───────────────────────────────────────────────────


def test_leak_scan_clean_on_real_resumes() -> None:
    for name in ("sample", "typical", "large"):
        for seed in (1, 2):
            out, pdf, text, payload = outgoing_for(name, seed)
            req = AFFINDA.build_request(provider(), payload)
            found = leak.needles(out.anonymized, out.manual)
            assert len(found) >= 8, (name, found)
            hits = leak.scan(found, pdf=pdf, text=text, requests=[("Fake", req)])
            assert hits == [], (name, seed, hits)


def test_edge_resumes_clean_and_dates_as_sent() -> None:
    """Name / location shapes and date formats (test_anonymize.EDGE_CASES):
    the leak scan finds nothing, and the PDF shows the same dates."""
    dates = re.compile(r"\b(?:\d{1,2}[/.]){0,2}(?:19|20)\d\d(?:-\d\d)*\b|"
                       r"\b[A-Z][a-z]{2} (?:19|20)\d\d\b")
    for i in range(len(EDGE_CASES)):
        out, pdf, text, _payload = outgoing_for(f"edge-{i}")
        hits = leak.scan(leak.needles(out.anonymized, out.manual), pdf=pdf, text=text)
        assert hits == [], (i, hits)
        real = "\n".join(pdf_facts(render_full(json.dumps(edge_main(i))).pdf).pages)
        assert dates.findall(real) == dates.findall(text), i


def test_leak_scan_finds_originals() -> None:
    out, pdf, text, payload = outgoing_for("typical")
    found = leak.needles(out.anonymized)
    labels = {n.text for n in found}
    for value in ("Zoë", "Müller-Łukasz", "zoe.mueller@corp-mail.de", "Example Corp"):
        assert any(fold(value) in fold(t) for t in labels), (value, labels)
    assert leak.scan_text(found, "Hello ZOË MÜLLER", "x"), "case and accents normalized"
    assert leak.scan_text(found, "call 30-1234 5678 now", "x"), "phone with other separators"
    assert not leak.scan_text(found, "Zoëtrope", "x"), "word boundaries"
    utf16 = "﻿Müller-Łukasz".encode("utf-16-be")
    meta = pdf.replace(b"%%EOF", b"<< /Title <" + utf16.hex().encode() + b"> >>\n%%EOF")
    assert leak.scan_pdf(found, meta), "a UTF-16 hex string in the PDF"
    bad = HttpRequest("POST", "https://x.invalid/?q=Example%20Corp", (("X-Who", "Zoë"),),
                      b'{"t": "zoe.mueller@corp-mail.de"}')
    where = {h.where for h in leak.scan_request(found, bad, "P")}
    assert where == {"request to P: URL", "request to P: headers", "request to P: body"}, where
    quoted = HttpRequest("POST", "https://x.invalid/?q=M%C3%BCller-%C5%81ukasz", (), b"")
    assert leak.scan_request(found, quoted, "P"), "percent-encoded in the URL"
    secret = HttpRequest("POST", "https://x.invalid/", (("Authorization", "Zoë"),), b"",
                         secret_headers=frozenset({"authorization"}))
    assert not leak.scan_request(found, secret, "P"), "secret headers are not scanned"


def test_leak_scan_reports_unreadable_streams() -> None:
    _o, pdf, _t, _p = outgoing_for("sample")
    broken = pdf.replace(b"/Filter /FlateDecode", b"/Filter /LZWDecode", 1)
    if broken == pdf:
        broken = pdf.replace(b"/Filter/FlateDecode", b"/Filter/LZWDecode", 1)
    hits = leak.scan_pdf([], broken)
    assert any(h.label == "unchecked data" for h in hits), hits


def test_payload_and_requests_offline() -> None:
    with NoNetwork() as guard:
        out, _pdf, _text, payload = outgoing_for("sample", 9)
        prepared = run.build_requests(payload, [provider(), provider(id="b", strategy="gone")])
    assert not guard.attempts
    assert prepared[0].request is not None and prepared[1].request is None
    assert "gone" in prepared[1].error


# ── §8 transport, loopback only ──────────────────────────────────────────


def loopback_request(fake: FakeAts, body: bytes = b"%PDF-fake", **kw) -> HttpRequest:
    return HttpRequest("POST", fake.url, (("Content-Type", "application/pdf"),
                                          ("Authorization", "Bearer k")), body, **kw)


def test_transport_one_request() -> None:
    with FakeAts() as fake:
        budget = T.CallBudget(1)
        resp = T.send(loopback_request(fake), budget)
        assert resp.status == 200 and json.loads(resp.body)["issues"]
        assert len(fake.received) == 1 and fake.connections == 1
        got = fake.received[0]
        assert got.body == b"%PDF-fake" and got.headers["User-Agent"] == "ResumeGen"
        assert got.headers["Authorization"] == "Bearer k" and "Cookie" not in got.headers
        err = expect(RuntimeError, T.send, loopback_request(fake), budget)
        assert "budget" in str(err) and len(fake.received) == 1


def test_transport_does_not_follow_redirects() -> None:
    def redirect(_got):
        return 302, [("Location", "http://127.0.0.1:1/elsewhere")], b""

    with FakeAts(redirect) as fake:
        err = expect(T.TransportError, T.send, loopback_request(fake), T.CallBudget(1))
        assert "not followed" in str(err) and len(fake.received) == 1


def test_transport_errors() -> None:
    def big(_got):
        return 200, [], b"x" * (T.MAX_RESPONSE_BYTES + 10)

    def slow(_got):
        time.sleep(1.5)
        return 200, [], b"{}"

    def denied(_got):
        return 403, [], b'{"error": "no"}'

    with FakeAts(big) as fake:
        assert "larger" in str(expect(T.TransportError, T.send, loopback_request(fake),
                                      T.CallBudget(1)))
    with FakeAts(slow) as fake:
        expect(T.TransportError, T.send, loopback_request(fake), T.CallBudget(1), timeout=0.3)
    with FakeAts(denied) as fake:
        resp = T.send(loopback_request(fake), T.CallBudget(1))
        assert resp.status == 403 and b"no" in resp.body


def test_transport_refuses_plain_http_off_loopback() -> None:
    with NoNetwork() as guard:
        for url in ("http://ats.example.com/x", "ftp://ats.example.com/x", "file:///etc/passwd"):
            req = HttpRequest("POST", url, (), b"")
            budget = T.CallBudget(1)
            expect(T.TransportError, T.send, req, budget)
            assert budget.left == 1, "a refused URL spends no call"
    assert not guard.attempts


def test_transport_loopback_ignores_proxy() -> None:
    saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy")}
    os.environ["HTTP_PROXY"] = os.environ["http_proxy"] = "http://127.0.0.1:1"
    try:
        with FakeAts() as fake:
            assert T.send(loopback_request(fake), T.CallBudget(1)).status == 200
        assert "proxy" in C.proxy_note().lower()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ── built-in provider accounts (Affinda, Eden AI) ─────────────────────────


def _accounts_cfg(**over) -> OnlineConfig:
    cfg = OnlineConfig()
    cfg.accounts = {
        "affinda": {"enabled": True, "region": "api.eu1.affinda.com",
                    "api_key": "aff-secret-0123456789"},
        "edenai": {"enabled": True, "api_key": "eden-secret-0123456789", "model": "affinda"},
    } | over
    return cfg


def test_accounts_saved_locally_and_validated() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cfg.json"
        cfg = _accounts_cfg()
        cfg.save(path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        back = OnlineConfig.load(path)
        assert back.account("affinda")["api_key"] == "aff-secret-0123456789"
        assert back.ready_accounts() == ["affinda", "edenai"]
        assert not back.is_active(), "the master switch is off"
        back.enabled = True
        assert back.is_active() and [p.id for p in back.enabled_providers()] == \
            ["affinda", "edenai"]
        assert back.provider("affinda").url == \
            "https://resume-parser.eu1.affinda.com/v1/resumes/parse"
        eden = back.provider("edenai")
        assert eden.url == "https://api.edenai.run/v3/upload" and eden.host == "api.edenai.run"
        assert eden.name == "Eden AI (Affinda)" and eden.options == {"model": "affinda"}
        assert C.url_problem(back.provider("affinda").url) is None
        # region and key are all it needs
        assert ACCOUNTS["affinda"].problems({"enabled": True, "region": "api.eu1.affinda.com",
                                             "api_key": "k"}) == []
        # an enabled account needs its required fields
        bad = _accounts_cfg(affinda={"enabled": True, "region": "api.affinda.com",
                                     "api_key": ""})
        assert "API key is required" in str(expect(ValueError, bad.save, path))
        # a damaged file: the account is turned off, the problem listed, nothing else lost
        raw = json.loads(path.read_text())
        raw["accounts"]["affinda"]["region"] = "api.elsewhere.example.com"
        raw["accounts"]["affinda"]["workspace"] = "old key, dropped"
        raw["accounts"]["nope"] = {"enabled": True}
        raw["accounts"]["edenai"]["extra"] = "dropped"
        path.write_text(json.dumps(raw))
        back = OnlineConfig.load(path)
        assert back.account("affinda")["enabled"] is False
        assert any("Affinda turned off" in p for p in back.problems)
        assert "nope" not in back.accounts and "extra" not in back.account("edenai")
        assert "workspace" not in back.account("affinda")
        assert back.ready_accounts() == ["edenai"]
        # a disabled account may be incomplete
        OnlineConfig(accounts={"affinda": {"enabled": False}}).save(path)
        # an unknown Eden AI parser name is allowed if it looks like one
        assert not ACCOUNTS["edenai"].problems({"enabled": True, "api_key": "k",
                                                "model": "newparser/v2"})
        assert ACCOUNTS["edenai"].problems({"enabled": True, "api_key": "k",
                                            "model": "../etc"})


def test_affinda_request() -> None:
    """The Resume Parser: its own host, only the file."""
    account = _accounts_cfg().account("affinda")
    pdf = b"%PDF-1.7 sample"
    r = affinda.upload_request(account, pdf)
    assert r.method == "POST" and r.url == "https://resume-parser.eu1.affinda.com/v1/resumes/parse"
    assert [p.name for p in r.parts] == ["file"]
    assert b'filename="resume.pdf"' in r.body and pdf in r.body
    assert ("Authorization", "Bearer aff-secret-0123456789") in r.headers
    assert all("aff-secret" not in v for _, v in r.shown_headers())
    assert b"aff-secret" not in r.body
    assert [s.sends_resume for s in affinda.steps(account, pdf)] == [True]
    assert affinda.upload_request(account, pdf, base="http://127.0.0.1:9").url == \
        "http://127.0.0.1:9/v1/resumes/parse"
    for region, _label in ACCOUNTS["affinda"].field("region").choices:
        assert affinda.endpoint({"region": region}).startswith("https://resume-parser.")


def _sample_truth():
    from ats.truth import truth_from
    from resume.render import view_model

    main = sample_main()
    return truth_from(view_model(main), main)


# Trimmed from real responses to the synthetic sample (2026-12-07).
AFFINDA_V1 = {"data": {
    "person": {"name": {"given": "Alex", "family": "Example"}},
    "contact": {"emails": ["alex@example.com"], "phoneNumbers": [{"raw": "+1 555 0100 123"}],
                "websites": [{"url": "https://github.com/example", "type": "github"}]},
    "workExperience": [
        {"jobTitle": "Senior Software Engineer", "organization": "Example Corp",
         "location": {"raw": "Lisbon, PT"},
         "dateRange": {"start": {"date": "2022-03-01", "precision": "month"},
                       "end": {"current": True}}},
        {"jobTitle": "Software Engineer", "organization": "Sample Labs",
         "location": {"raw": "Remote"},
         "dateRange": {"start": {"date": "2018-09-01", "precision": "month"},
                       "end": {"date": "2022-02-01", "precision": "month"}}}],
    "education": [{"qualification": "MSc in Computer Science",
                   "fieldsOfStudy": ["Computer Science"], "institution": "University of Example"},
                  {"qualification": "BSc", "fieldsOfStudy": ["Software Engineering"],
                   "institution": "Example Institute of Technology"}],
    "skills": [{"text": t, "name": n} for t, n in (
        ("Kafka", "Apache Kafka"), ("Python", "Python"), ("Go", "Go"),
        ("PostgreSQL", "PostgreSQL"), ("Kubernetes", "Kubernetes"), ("Terraform", "Terraform"),
        ("System design", "System design"), ("Observability", "Observability"))]},
    "meta": {"schemaVersion": "1.0"}}


def test_affinda_read_and_compare() -> None:
    """Affinda's response compared with what was sent: harmless differences
    (case, dates at month precision, taxonomy skill names, phone spacing)
    pass; a location merged into the employer and unread links don't."""
    truth = _sample_truth()
    v1 = compare_read(affinda.read(AFFINDA_V1), truth, "Affinda")
    assert [i.code for i in v1.issues] == ["link-not-read"]
    assert "Affinda did not read the link 'https://example.com'" in v1.issues[0].message
    assert all(r.status == OK for r in v1.rows if r.area != "Links")
    assert [(r.label, r.sent, r.read) for r in v1.rows[:3]] == [
        ("Name", "Alex Example", "Alex Example"), ("Email", "alex@example.com",
                                                    "alex@example.com"),
        ("Phone", "+1 555 0100 123", "+1 555 0100 123")]
    starts = [(r.sent, r.read) for r in v1.rows if r.label == "Start"]
    assert starts == [("Mar 2022", "Mar 2022"), ("Sep 2018", "Sep 2018")]

    merged = json.loads(json.dumps(AFFINDA_V1))
    merged["data"]["workExperience"][1]["organization"] = "SAMPLE LABS Remote"
    merged["data"]["contact"]["websites"] = []
    merged["data"]["person"]["name"] = {"given": "ALEX", "family": "EXAMPLE"}
    merged["data"]["skills"] = [{"text": None, "name": n} for n in (
        "Python (Programming Language)", "Go (Programming Language)", "PostgreSQL",
        "Kubernetes", "Terraform", "Apache Kafka", "Systems Design", "Observability")]
    got = compare_read(affinda.read(merged), truth, "Affinda")
    assert sorted(i.code for i in got.issues) == [
        "employer-read-with-extra-text", "link-not-read", "link-not-read"]
    employer = next(r for r in got.rows if r.label == "Employer" and r.sent == "Sample Labs")
    assert (employer.status, employer.read) == (EXTRA, "SAMPLE LABS Remote")
    assert employer.location.field == "organization_name"
    assert next(r for r in got.rows if r.area == "Skills").read == "8 of 8"
    assert next(r for r in got.rows if r.label == "Name").status == OK
    # what is really wrong is still reported
    broken = json.loads(json.dumps(AFFINDA_V1))
    jobs = broken["data"]["workExperience"]
    jobs[0]["dateRange"]["end"] = {"date": "2023-01-01", "precision": "month"}
    jobs[1]["jobTitle"] = "Engineer"
    broken["data"]["skills"] = broken["data"]["skills"][:2]
    broken["data"]["person"]["name"] = {"given": "Alex"}
    got = compare_read(affinda.read(broken), truth, "Affinda")
    assert {i.code for i in got.issues} >= {
        "name-read-wrongly", "current-job-not-recognised", "job-title-read-wrongly",
        "skills-not-read"}, [i.code for i in got.issues]
    assert all(r.status == WRONG for r in got.rows if r.label == "Name")
    # skill matching: parenthesis, plural, words of a longer name; not a prefix
    read = [frozenset({"apache", "kafka"}), frozenset({"system", "design"})]
    assert skill_read("Kafka", read) and skill_read("Systems design", read)
    assert not skill_read("Go", [frozenset({"google"})])
    expect(ValueError, affinda.read, {"data": {}, "meta": {}})


def test_affinda_builtin_end_to_end_loopback() -> None:
    """A ready Affinda account is a "Check online…" provider: the anonymized
    PDF is its one request, its reading is compared with what was sent, and
    findings and table come back with the real names."""
    out, pdf, text, payload = outgoing_for("sample", 3)
    cfg = _accounts_cfg()
    cfg.enabled = True
    provider = cfg.provider("affinda")
    assert provider.url == "https://resume-parser.eu1.affinda.com/v1/resumes/parse"
    body = json.dumps(affinda_parser_body(payload.truth, org_suffix={1: " Remote"},
                                          links=1)).encode()
    with FakeAts(lambda _got: (200, [("Content-Type", "application/json")], body)) as fake:
        local = dataclasses.replace(provider, url=fake.url)
        prepared = run.build_requests(payload, [local])
        assert prepared[0].error == "" and [p.name for p in prepared[0].request.parts] == ["file"]
        checked = run.check_provider(prepared[0], payload, out.anonymized,
                                     lambda r: T.send(r, T.CallBudget(1)))
        assert len(fake.received) == 1 and pdf in fake.received[0].body
        assert fake.received[0].body == prepared[0].request.body, "sent == reviewed"
        assert fake.received[0].headers.get("Authorization") == "Bearer aff-secret-0123456789"
        found = leak.needles(out.anonymized)
        assert leak.scan_request(found, prepared[0].request, "Affinda", pdf) == []
    assert {f.rule_id for f in checked.report.findings} == {
        "online:affinda:employer-read-with-extra-text", "online:affinda:link-not-read"}
    messages = " ".join(f.message for f in checked.report.findings)
    assert "'Sample Labs' as 'Sample Labs Remote'" in messages, messages
    assert "https://example.com" in messages
    rows = {(r.area, r.label, r.sent): r for r in checked.rows}
    assert rows["Contact", "Name", "Alex Example"].read == "Alex Example"
    assert rows["Experience", "Start", "Sep 2018"].read == "Sep 2018", "dates as sent"
    assert rows["Experience", "Employer", "Sample Labs"].status == EXTRA
    anonymized_words = {w for w in out.anonymized.reverse}
    for r in checked.rows:
        for word in re.findall(r"[^\W\d_]+", f"{r.sent} {r.read}"):
            assert fold(word) not in anonymized_words, (word, r)


def test_edenai_requests() -> None:
    account = _accounts_cfg().account("edenai")
    steps = edenai.steps(account, b"%PDF-1.7 sample")
    assert [s.cleanup for s in steps] == [False, False, True]
    upload = steps[0].request
    assert upload.url == "https://api.edenai.run/v3/upload" and b"%PDF-1.7 sample" in upload.body
    assert {p.name: p.preview for p in upload.parts}["expires_in_days"] == "1"
    ok = HttpResponse(200, (), b'{"file_id": "file-eden-abc"}')
    parse = steps[1].request([ok])
    assert parse.url == "https://api.edenai.run/v3/universal-ai"
    assert json.loads(parse.body) == {"model": "ocr/resume_parser/affinda",
                                      "input": {"file": "file-eden-abc"}}
    delete = steps[2].request([ok])
    assert json.loads(delete.body) == {"file_ids": ["file-eden-abc"]}
    assert all("eden-secret" not in v for _, v in parse.shown_headers())
    for bad in (HttpResponse(401, (), b'{"detail": "no"}'), HttpResponse(200, (), b"{}"),
                HttpResponse(200, (), b"<html>")):
        expect(StrategyError, steps[1].request, [bad])


def test_edenai_read() -> None:
    """Eden AI's standard resume schema -> ParsedResume; a failed parse raises."""
    from datetime import date

    _out, _pdf, _text, payload = outgoing_for("sample", 3)
    body = edenai_parser_body(payload.truth)
    parsed = edenai.read(body)
    assert parsed.name == payload.truth.name.text and parsed.email == payload.truth.email.text
    assert [j.ongoing for j in parsed.jobs] == [j.ongoing for j in payload.truth.jobs]
    assert [j.start for j in parsed.jobs] == [j.start_ym for j in payload.truth.jobs]
    # how parsers write a current job's end: "Present", nothing, the day of the parse
    job = body["output"]["extracted_data"]["work_experience"]["entries"][0]
    today = date(2026, 12, 8)
    for end, ongoing in (("Present", True), (None, True), ("2026-12-08", True),
                         ("2026-12-01T00:00:00", True), ("2022-02-01", False)):
        job["end_date"] = end
        assert edenai.read(body, today=today).jobs[0].ongoing is ongoing, end
    job["start_date"] = None
    job["end_date"] = None
    assert edenai.read(body, today=today).jobs[0].ongoing is False, "no dates at all"
    for bad in ({"detail": "Insufficient AI credit."}, {"status": "fail", "error": "x"},
                {"status": "success", "output": {}}, [], None):
        expect(ValueError, edenai.read, bad)
    # damaged values are skipped, never a crash
    damaged = {"status": "success", "output": {"extracted_data": {
        "personal_infos": {"name": "x", "mails": [None, 3, " a@b.co "], "phones": "nope"},
        "work_experience": {"entries": [None, {"start_date": 5, "title": ["x"]}]},
        "education": [], "skills": [None, {"name": 7}, {"name": "Go"}]}}}
    parsed = edenai.read(damaged)
    assert parsed.email == "a@b.co" and parsed.phone is None and parsed.skills == ("Go",)
    assert len(parsed.jobs) == 2 and parsed.jobs[1].title is None


def _eden_provider(base: str) -> Provider:
    cfg = _accounts_cfg()
    cfg.enabled = True
    return dataclasses.replace(cfg.provider("edenai"), url=base + edenai.UPLOAD_PATH)


def test_edenai_builtin_end_to_end_loopback() -> None:
    """A ready Eden AI account is a "Check online…" provider: three calls to
    its host, only the upload carries the PDF (the one reviewed), the parse
    and delete use the upload's file id; findings and table come back with
    the real names."""
    out, pdf, _text, payload = outgoing_for("sample", 3)
    body = edenai_parser_body(payload.truth, org_suffix={1: " Remote"}, links=1)
    with FakeAts(edenai_reply(body, file_id="file-eden-42")) as fake:
        provider = _eden_provider(f"http://127.0.0.1:{fake.port}")
        prepared = run.build_requests(payload, [provider])[0]
        assert prepared.error == "", prepared.error
        shown = prepared.shown()
        assert [label for label, _r in shown] == ["upload the PDF (expires in 1 day)",
                                                  "parse it", "delete the upload"]
        assert shown[0][1] is prepared.request and pdf in prepared.request.body
        assert edenai.PREVIEW_ID in shown[1][1].body.decode()
        assert all(pdf not in r.body for _l, r in shown[1:]), "only the upload has the PDF"
        found = leak.needles(out.anonymized)
        for label, request in shown:
            assert leak.scan_request(found, request, label, pdf) == [], label
        checked = run.check_provider(prepared, payload, out.anonymized,
                                     lambda r: T.send(r, T.CallBudget(1)))
        got = fake.received
        assert [g.path for g in got] == ["/v3/upload", "/v3/universal-ai", "/v3/upload/delete"]
        assert got[0].body == prepared.request.body, "sent == reviewed"
        assert json.loads(got[1].body) == {"model": "ocr/resume_parser/affinda",
                                           "input": {"file": "file-eden-42"}}
        assert json.loads(got[2].body) == {"file_ids": ["file-eden-42"]}
        assert all(g.headers.get("Authorization") == "Bearer eden-secret-0123456789"
                   for g in got)
    assert checked.notes == ()
    assert {f.rule_id for f in checked.report.findings} == {
        "online:edenai:employer-read-with-extra-text", "online:edenai:link-not-read"}
    messages = " ".join(f.message for f in checked.report.findings)
    assert "'Sample Labs' as 'Sample Labs Remote'" in messages, messages
    assert "Eden AI (Affinda) read" in messages, messages
    rows = {(r.area, r.label, r.sent): r for r in checked.rows}
    assert rows["Contact", "Name", "Alex Example"].read == "Alex Example"
    assert rows["Experience", "Employer", "Sample Labs"].status == EXTRA


def test_edenai_failures_delete_the_upload() -> None:
    """A failed parse: the upload is still deleted, the error names the
    status. A failed upload: nothing else is sent. A failed delete: the
    result stands, with a note."""
    out, _pdf, _text, payload = outgoing_for("sample", 3)
    body = edenai_parser_body(payload.truth)
    send = lambda r: T.send(r, T.CallBudget(1))  # noqa: E731
    cases = (({"parse": 402}, ["/v3/upload", "/v3/universal-ai", "/v3/upload/delete"],
              "HTTP 402"),
             ({"upload": 401}, ["/v3/upload"], "HTTP 401"),
             ({"delete": 500}, ["/v3/upload", "/v3/universal-ai", "/v3/upload/delete"], None))
    for kw, paths, error in cases:
        with FakeAts(edenai_reply(body, **kw)) as fake:
            prepared = run.build_requests(payload, [_eden_provider(
                f"http://127.0.0.1:{fake.port}")])[0]
            if error:
                e = expect(StrategyError, run.check_provider, prepared, payload,
                           out.anonymized, send)
                assert error in str(e), (kw, e)
            else:
                checked = run.check_provider(prepared, payload, out.anonymized, send)
                assert checked.notes == ("delete the upload: HTTP 500",), checked.notes
            assert [g.path for g in fake.received] == paths, (kw, fake.received)


def test_calls_stay_on_the_provider_host() -> None:
    """Every call of a check goes to the provider's host: a step elsewhere
    disables the provider before the review; a request built later for
    another host is refused, never sent."""
    _out, _pdf, _text, payload = outgoing_for("sample", 3)
    base = "https://api.edenai.run"
    provider = _eden_provider(base)
    prepared = run.build_requests(payload, [provider])[0]
    assert prepared.error == "" and len(prepared.steps) == 3
    elsewhere = dataclasses.replace(prepared.steps[1], preview=dataclasses.replace(
        prepared.steps[1].preview, url="https://evil.example/v3/universal-ai"))
    strategy = STRATEGIES["edenai"]
    original = strategy.build_steps
    try:
        strategy.build_steps = lambda p, pl: [prepared.steps[0], elsewhere, prepared.steps[2]]
        bad = run.build_requests(payload, [provider])[0]
        assert bad.request is None and "evil.example is not api.edenai.run" in bad.error, bad
    finally:
        strategy.build_steps = original
    sent = []
    later = dataclasses.replace(prepared.steps[1], request=lambda done: dataclasses.replace(
        prepared.steps[1].preview, url="https://evil.example/x"))
    rigged = dataclasses.replace(prepared, steps=(prepared.steps[0], later, prepared.steps[2]))
    ok = HttpResponse(200, (), b'{"file_id": "f"}')
    e = expect(StrategyError, run.check_provider, rigged, payload, _out.anonymized,
               lambda r: sent.append(r.url) or ok)
    assert "refusing https://evil.example/x" in str(e)
    assert sent == [f"{base}/v3/upload", f"{base}/v3/upload/delete"], sent


def _trial_reply(got) -> tuple[int, list, bytes]:
    replies = {"/v3/upload": {"file_id": "file-eden-1"},
               "/v3/universal-ai": {"status": "success", "output": {"extracted_data": {}}},
               "/v3/upload/delete": {"deleted": 1},
               "/v1/resumes/parse": {"data": {"person": {"name": {"given": "Alex"}}}}}
    body = replies.get(got.path)
    return (200, [("Content-Type", "application/json")], json.dumps(body).encode()) if body \
        else (404, [], b"{}")


def test_online_trial_tool_loopback() -> None:
    """The trial tool: sample only, nothing before "send", the provider's
    calls in order, the upload deleted, no key in any file it writes."""
    from tools import online_trial

    cfg = _accounts_cfg()
    with FakeAts(_trial_reply) as fake, tempfile.TemporaryDirectory() as tmp:
        base = {pid: f"http://127.0.0.1:{fake.port}" for pid in ("affinda", "edenai")}
        send = lambda r: T.send(r, T.CallBudget(1))  # noqa: E731
        run_tool = lambda argv, answer: online_trial.main(  # noqa: E731
            argv, send=send, base=base, answer=answer, config=cfg)
        out = Path(tmp)
        assert run_tool(["--provider", "edenai", "--out", str(out / "dry"), "--dry-run"],
                        answer=lambda _q: "send") == 0
        assert run_tool(["--provider", "edenai", "--out", str(out / "no")],
                        answer=lambda _q: "") == 0
        assert fake.received == [], "nothing before 'send'"
        asked = []
        assert run_tool(["--provider", "edenai", "--provider", "affinda", "--variant", "both",
                         "--out", str(out / "yes")],
                        answer=lambda q: asked.append(q) or "send") == 0
        assert len(asked) == 4
        paths = [g.path for g in fake.received]
        assert paths == ["/v3/upload", "/v3/universal-ai", "/v3/upload/delete"] * 2 + \
            ["/v1/resumes/parse"] * 2, paths
        sample = (out / "yes" / "sample-plain.pdf").read_bytes()
        assert sample in fake.received[0].body
        anonymized_text = (out / "yes" / "sample-anonymized.txt").read_text()
        assert "Alex" not in anonymized_text and "Example Corp" not in anonymized_text
        for f in (out / "yes").iterdir():
            assert b"secret-0123456789" not in f.read_bytes(), f.name
        log = json.loads((out / "yes" / "trial-log.json").read_text())
        assert [s["status"] for s in log[0]["steps"]] == [200, 200, 200]

    # not set up: stops before rendering or sending anything
    off = OnlineConfig()
    assert online_trial.main(["--provider", "affinda"], config=off,
                             send=lambda r: (_ for _ in ()).throw(AssertionError)) == 2


def test_online_trial_deletes_after_a_failed_parse() -> None:
    from tools import online_trial

    def reply(got):
        if got.path == "/v3/universal-ai":
            return 500, [], b'{"error": "boom"}'
        return _trial_reply(got)

    with FakeAts(reply) as fake, tempfile.TemporaryDirectory() as tmp:
        online_trial.main(["--provider", "edenai", "--out", tmp], config=_accounts_cfg(),
                          send=lambda r: T.send(r, T.CallBudget(1)), answer=lambda _q: "send",
                          base={"edenai": f"http://127.0.0.1:{fake.port}"})
        assert [g.path for g in fake.received] == ["/v3/upload", "/v3/universal-ai",
                                                   "/v3/upload/delete"]


# ── runner ───────────────────────────────────────────────────────────────


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            import traceback
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
