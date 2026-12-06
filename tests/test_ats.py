"""
tests/test_ats.py
The ATS checker's rules, report and offline guarantees (no pytest / Qt needed).

Run:  uv run python tests/test_ats.py

Each rule gets a hand-built CheckInput that passes and one that fails. The
"PDF text" is synthesized from the resume's own strings, so no PDF is needed
here (tests/test_ats_pdf.py checks real PDFs).
"""

from __future__ import annotations

import ast
import socket
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ats  # noqa: E402
from ats import CheckInput, Location, PdfFacts, TypstFacts  # noqa: E402
from ats.facts import normalize, required_strings  # noqa: E402
from ats.headings import kind_for  # noqa: E402
from ats.rules import RULES, Rule  # noqa: E402
from ats.rules.template import contrast_ratio  # noqa: E402
from resume.doc import find_section  # noqa: E402
from resume.render import view_model  # noqa: E402
from resume.sample import sample_main  # noqa: E402

TODAY = date(2026, 6, 1)
HEADINGS = ("ALEX EXAMPLE", "SUMMARY", "EXPERIENCE", "EDUCATION", "LANGUAGES", "PROJECTS",
            "SKILLS")
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "requests", "httpx", "ftplib"}
# Modules that must never reach the network (§4.1 of the plan).
OFFLINE_PATHS = ["ats", "resume/sample.py", "pdf/extract.py", "templates/files.py",
                 "ui/ats", "ui/render_loop.py", "ui/editor_frame.py", "ui/template_editor"]


# ── helpers ──────────────────────────────────────────────────────────────


def _pdf_text(view: dict, main: dict) -> str:
    """A "PDF" holding every resume string in print order, with headings."""
    lines = [e.text for e in required_strings(view, main)]
    return "\n".join(["Section headings:", *HEADINGS, *lines])


def make(main: dict | None = None, *, pages: tuple[str, ...] | None = None,
         headings: tuple[str, ...] = HEADINGS, warnings: tuple[str, ...] = (),
         images: int = 0, scope: str = "all", view_edit: Callable[[dict], None] | None = None,
         ) -> CheckInput:
    main = main if main is not None else sample_main()
    view = view_model(main)
    if view_edit:
        view_edit(view)
    if pages is None:
        pages = (_pdf_text(view, main),)
    return CheckInput(main, view, PdfFacts(pages, (595.0, 842.0)),
                      TypstFacts(headings, images, warnings), scope, TODAY)


def _sec(main: dict, kind: str) -> dict:
    return find_section(main, kind)


def _job(main: dict, i: int = 0) -> dict:
    return _sec(main, "experience")["items"][i]


def _edited(edit: Callable[[dict], None]) -> dict:
    main = sample_main()
    edit(main)
    return main


def findings(inp: CheckInput, rule_id: str) -> list[ats.Finding]:
    return [f for f in ats.check(inp).findings if f.rule_id == rule_id]


def expect(inp: CheckInput, rule_id: str, severity: str, location: Location | None = None,
           text: str | None = None) -> ats.Finding:
    found = findings(inp, rule_id)
    assert found, f"{rule_id}: no finding (report: {ats.check(inp).to_json()['findings']})"
    match = [f for f in found if f.severity == severity
             and (location is None or f.location == location)
             and (text is None or text in f.message)]
    assert match, f"{rule_id}: want {severity} {location} {text!r}, got {found}"
    return match[0]


# ── report ───────────────────────────────────────────────────────────────


def test_sample_passes_every_rule() -> None:
    report = ats.check(make())
    assert report.findings == (), report.to_json()["findings"]
    assert report.passed
    assert list(report.passed_rules) == [r.id for r in RULES]


def test_report_ordering_and_json() -> None:
    main = _edited(lambda m: (_sec(m, "contact")["data"].update(phone=""),
                              _sec(m, "contact")["data"].update(email="")))
    report = ats.check(make(main))
    severities = [f.severity for f in report.findings]
    assert severities == sorted(severities, key=lambda s: s != "fail"), severities
    assert not report.passed
    assert report.findings[0].rule_id == "contact-email"
    data = report.to_json()
    assert data["passed"] is False
    assert data["findings"][0]["location"] == {"kind": "contact", "uid": None, "field": "email"}
    assert "contact-email" not in data["passed_rules"]
    warn_only = ats.check(make(_edited(lambda m: _sec(m, "contact")["data"].update(phone=""))))
    assert warn_only.passed and warn_only.warnings and not warn_only.fails


def test_checker_error_is_isolated() -> None:
    def broken(inp):
        raise KeyError("boom")
        yield  # pragma: no cover

    bad = Rule("broken-rule", "content", "warn", "Broken", broken)
    RULES.insert(0, bad)
    try:
        report = ats.check(make())
    finally:
        RULES.remove(bad)
    errors = [f for f in report.findings if f.rule_id == ats.CHECKER_ERROR]
    assert len(errors) == 1 and errors[0].severity == "fail", report.findings
    assert "broken-rule" in errors[0].message and "boom" in errors[0].message
    assert len(report.passed_rules) == len(RULES), "the other rules still ran"


def test_template_scope_runs_only_template_rules() -> None:
    main = _edited(lambda m: _sec(m, "contact")["data"].update(email=""))
    report = ats.check(make(main, scope="template"))
    assert report.passed, report.findings
    template_ids = [r.id for r in RULES if r.scope == "template"]
    assert list(report.passed_rules) == template_ids
    assert ats.check(make(main)).rule_ids() == {"contact-email"}


def test_check_is_deterministic() -> None:
    inp = make(_edited(lambda m: _job(m)["bullets"][0].update(text="x" * 400)))
    assert ats.check(inp).to_json() == ats.check(inp).to_json()


# ── facts ────────────────────────────────────────────────────────────────


def test_normalize() -> None:
    assert normalize("  Proﬁle\r\n  ") == "profile"
    assert normalize("It’s “quoted” – done — ok") == "it's \"quoted\" - done - ok"
    assert normalize("soft­hy​phen﻿") == "softhyphen"
    assert normalize("ALEX   EXAMPLE") == "alex example"
    assert normalize("on￾call") == "on-call", "PDFium's line-end hyphen"
    assert normalize("Straße") == normalize("STRASSE")


def test_required_strings() -> None:
    main = sample_main()
    _sec(main, "projects")["enabled"] = False
    main["sections"].reverse()  # contact is still read first
    view = view_model(main)
    expected = required_strings(view, main)
    assert expected[0].text == "Alex Example" and expected[0].anchor
    assert not any(e.location.kind == "projects" for e in expected), "disabled section"
    bullet = _job(main)["bullets"][1]
    match = [e for e in expected if e.location.uid == bullet["uid"]]
    assert match and match[0].location == Location("experience", bullet["uid"], "text")
    assert match[0].required and match[0].anchor
    kinds = list(dict.fromkeys(e.location.kind for e in expected))
    assert kinds == ["contact", "keywords", "languages", "education", "experience", "summary"]
    summary = next(e for e in expected if e.location.kind == "summary")
    assert len(summary.text) == 80
    assert not any(e.text == "" for e in expected)


def test_heading_synonyms() -> None:
    assert kind_for("WORK EXPERIENCE:") == "experience"
    assert kind_for("Education & Training") == "education"
    assert kind_for("Core Competencies") == "keywords"
    assert kind_for("My Journey") is None


# ── parse rules ──────────────────────────────────────────────────────────


def test_text_extractable() -> None:
    expect(make(pages=("",)), "text-extractable", "fail")
    expect(make(pages=("  \n ",)), "text-extractable", "fail")
    assert not findings(make(pages=("",)), "content-roundtrip"), "no noise when unreadable"
    empty = sample_main()
    for section in empty["sections"]:
        section["enabled"] = False
    assert not findings(make(empty, pages=("",)), "text-extractable"), "nothing expected"


def _text_without(main: dict, drop: str) -> tuple[str, ...]:
    view = view_model(main)
    return ("\n".join(e.text for e in required_strings(view, main) if e.text != drop),)


def test_content_roundtrip() -> None:
    main = sample_main()
    inp = make(main, pages=_text_without(main, "alex@example.com"))
    expect(inp, "content-roundtrip", "fail", Location("contact", None, "email"), "alex@example")
    inp = make(main, pages=_text_without(main, "Lisbon, PT"))
    found = findings(inp, "content-roundtrip")
    assert {f.severity for f in found} == {"warn"}, "optional strings only warn"
    many = make(main, pages=("\n".join(["Alex Example"] + ["filler text"] * 10),))
    found = findings(many, "content-roundtrip")
    assert len(found) == 11, [f.title for f in found]
    assert [f.title for f in found if f.title.startswith("+")] == ["+32 more missing"]
    assert all(f.severity == "fail" for f in found[:10]), "required strings are listed first"


def test_reading_order() -> None:
    main = sample_main()
    view = view_model(main)
    lines = [e.text for e in required_strings(view, main)]
    second = lines.index("Software Engineer")
    first = lines.index("Senior Software Engineer")
    lines.insert(first, lines.pop(second))  # job 2's title before job 1's
    found = expect(make(main, pages=("\n".join(lines),)), "reading-order", "fail")
    assert found.location is not None and found.location.kind == "experience", found
    assert len(findings(make(main, pages=("\n".join(lines),)), "reading-order")) == 1


def test_glyph_mapping() -> None:
    main = sample_main()
    text = _pdf_text(view_model(main), main)
    expect(make(main, pages=(text + "\n�",)), "glyph-mapping", "fail", text="U+FFFD")
    expect(make(main, pages=(text + "",)), "glyph-mapping", "fail", text="U+E001")
    _job(main)["bullets"][0]["text"] += " "  # the user typed it: special-chars' job
    inp = make(main)
    assert not findings(inp, "glyph-mapping")
    expect(inp, "special-chars", "warn")


def test_ligatures() -> None:
    main = sample_main()
    text = _pdf_text(view_model(main), main)
    inp = make(main, pages=(text + "\nproﬁle",))
    expect(inp, "ligatures", "warn")
    assert not findings(make(main, pages=(text.replace("fi", "ﬁ"),)), "content-roundtrip")


def test_standard_headings() -> None:
    renamed = tuple("MY JOURNEY" if h == "EXPERIENCE" else h for h in HEADINGS)
    found = expect(make(headings=renamed), "standard-headings", "fail", Location("experience"))
    assert "'MY JOURNEY'" in found.message and "ALEX" not in found.message
    no_projects = tuple(h for h in HEADINGS if h != "PROJECTS")
    expect(make(headings=no_projects), "standard-headings", "warn", Location("projects"))
    main = _edited(lambda m: _sec(m, "experience").update(enabled=False))
    assert not [f for f in findings(make(main, headings=renamed), "standard-headings")
                if f.location == Location("experience")], "hidden section needs no heading"


def test_headings_tagged() -> None:
    inp = make(headings=())
    expect(inp, "headings-tagged", "warn")
    assert not findings(inp, "standard-headings"), "plain-text headings still count"
    assert not findings(make(), "headings-tagged")


def test_images() -> None:
    expect(make(images=2), "images", "warn", text="2 images")


# ── template rules ───────────────────────────────────────────────────────


def _style(**values) -> dict:
    return _edited(lambda m: m["style"].update(values))


def test_font_size() -> None:
    expect(make(_style(font_size=9.5)), "font-size", "warn")
    expect(make(_style(font_size=7)), "font-size", "fail")
    assert not findings(make(_style(font_size=10)), "font-size")


def test_margins() -> None:
    found = expect(make(_style(margin_left=3, margin_bottom=0)), "margins", "warn")
    assert "left 3 mm" in found.message and "bottom 0 mm" in found.message
    assert found.location == Location("style", None, "margin_bottom")
    assert not findings(make(_style(margin_left=5)), "margins")


def test_font_family() -> None:
    expect(make(_style(font_family="Comic Sans MS")), "font-family", "warn", text="common")
    inp = make(_style(font_family="Arial"), warnings=("unknown font family: arial",))
    found = expect(inp, "font-family", "warn", text="isn't installed")
    assert "the PDF uses" in found.message


def test_contrast() -> None:
    def accent(color: str) -> Callable[[dict], None]:
        return lambda view: view["style"].update(layout={"accent": color})

    expect(make(view_edit=accent("#ffff00")), "contrast", "warn", Location("style", None, "accent"))
    assert not findings(make(view_edit=accent("#1a5fb4")), "contrast")
    assert abs(contrast_ratio("#000000") - 21.0) < 0.01
    assert abs(contrast_ratio("#ffffff") - 1.0) < 0.01


# ── content rules ────────────────────────────────────────────────────────


def test_page_count() -> None:
    main = sample_main()
    text = _pdf_text(view_model(main), main)
    expect(make(main, pages=(text, "page 2", "page 3")), "page-count", "warn", text="3 pages")
    assert not findings(make(main, pages=(text, "page 2")), "page-count")


def _contact(**values) -> dict:
    return _edited(lambda m: _sec(m, "contact")["data"].update(values))


def test_contact_name() -> None:
    expect(make(_contact(name="")), "contact-name", "fail", Location("contact", None, "name"))
    hidden = _edited(lambda m: _sec(m, "contact").update(enabled=False))
    expect(make(hidden), "contact-name", "fail", Location("contact"))
    assert not findings(make(hidden), "contact-email"), "one finding for a hidden contact"


def test_contact_email() -> None:
    expect(make(_contact(email="")), "contact-email", "fail", text="no email")
    expect(make(_contact(email="alex@example")), "contact-email", "fail", text="not an email")
    assert not findings(make(_contact(email="a.b+c@mail.example.org")), "contact-email")


def test_contact_phone() -> None:
    expect(make(_contact(phone="")), "contact-phone", "warn")
    expect(make(_contact(phone="555-12")), "contact-phone", "warn", text="5 digits")
    expect(make(_contact(phone="+" + "1" * 16)), "contact-phone", "warn")
    assert not findings(make(_contact(phone="(555) 010-0123")), "contact-phone")


def test_experience_present() -> None:
    expect(make(_edited(lambda m: _sec(m, "experience").update(enabled=False))),
           "experience-present", "warn", Location("experience"))
    expect(make(_edited(lambda m: _sec(m, "experience").update(items=[]))),
           "experience-present", "warn")


def test_job_fields() -> None:
    main = sample_main()
    job = _job(main, 1)
    job.update(end_date="", position_name="")
    inp = make(main)
    expect(inp, "job-fields", "fail", Location("experience", job["uid"], "end_date"))
    expect(inp, "job-fields", "fail", Location("experience", job["uid"], "position_name"))
    ongoing = _edited(lambda m: _job(m, 0).update(end_date="", is_ongoing=True))
    assert not findings(make(ongoing), "job-fields")
    masked = _edited(lambda m: _job(m, 1).update(start_date="____-__"))
    expect(make(masked), "job-fields", "fail", text="start date")


def test_date_sanity() -> None:
    main = sample_main()
    job = _job(main, 1)
    job.update(start_date="2020-05", end_date="2019-01-31")
    expect(make(main), "date-sanity", "warn", Location("experience", job["uid"], "end_date"))
    future = _edited(lambda m: _sec(m, "projects")["items"][0].update(start_date="2027"))
    expect(make(future), "date-sanity", "warn", text="future")
    same_year = _edited(lambda m: _job(m, 1).update(start_date="2020", end_date="2020-01"))
    assert not findings(make(same_year), "date-sanity"), "compared at common precision"
    this_month = _edited(lambda m: _job(m, 1).update(start_date="2026-06", end_date="",
                                                      is_ongoing=True))
    assert not findings(make(this_month), "date-sanity")


def test_date_format() -> None:
    expect(make(_style(date_format="YYYY")), "date-format", "warn")
    assert not findings(make(_style(date_format="MM/YYYY")), "date-format")


def test_education_fields() -> None:
    main = sample_main()
    edu = _sec(main, "education")["items"][1]
    edu["school"] = ""
    expect(make(main), "education-fields", "warn", Location("education", edu["uid"], "school"))


def test_skills_present() -> None:
    expect(make(_edited(lambda m: _sec(m, "keywords").update(items=[]))),
           "skills-present", "warn", Location("keywords"))


def test_bullets() -> None:
    main = sample_main()
    first, second = _job(main, 0), _job(main, 1)
    first["bullets"][0]["text"] = "y" * 301
    first["bullets"][1]["text"] = "  "
    second["bullets"] = []
    inp = make(main)
    expect(inp, "bullets", "warn", Location("experience", first["bullets"][0]["uid"], "text"),
           "301 characters")
    expect(inp, "bullets", "warn", Location("experience", first["bullets"][1]["uid"], "text"))
    expect(inp, "bullets", "warn", Location("experience", second["uid"]))


def test_special_chars() -> None:
    main = sample_main()
    bullet = _job(main)["bullets"][0]
    bullet["text"] += " 🚀"
    _sec(main, "contact")["data"]["location"] = "Lisbon ─ PT"
    inp = make(main)
    found = expect(inp, "special-chars", "warn", Location("experience", bullet["uid"], "text"))
    assert "U+1F680" in found.message
    expect(inp, "special-chars", "warn", Location("contact", None, "location"))
    ok = _edited(lambda m: _job(m)["bullets"][0].update(text="Cut cost 40% → €3k ✓ • naïve"))
    assert not findings(make(ok), "special-chars")
    hidden = _edited(lambda m: (_job(m)["bullets"][0].update(text="🚀"),
                                _sec(m, "experience").update(enabled=False)))
    assert not findings(make(hidden), "special-chars"), "disabled sections are skipped"


def test_links() -> None:
    main = sample_main()
    site = _sec(main, "contact")["data"]["websites"][0]
    site["url"] = "github.com/example"
    project = _sec(main, "projects")["items"][1]
    project["link"] = "ftp://example.com"
    second = _sec(main, "contact")["data"]["websites"][1]
    second["label"] = ""
    inp = make(main)
    expect(inp, "links", "warn", Location("contact", site["uid"], "url"))
    expect(inp, "links", "warn", Location("projects", project["uid"], "link"))
    expect(inp, "links", "warn", Location("contact", second["uid"], "label"))


def test_every_rule_has_a_failing_case() -> None:
    tested = {name.removeprefix("test_").replace("_", "-") for name in globals()
              if name.startswith("test_")}
    missing = [r.id for r in RULES if r.id not in tested]
    assert not missing, f"rules without a test: {missing}"


# ── offline guarantees ───────────────────────────────────────────────────


def _python_files() -> list[Path]:
    files: list[Path] = []
    for rel in OFFLINE_PATHS:
        path = ROOT / rel
        assert path.exists(), f"offline-checked path missing: {rel}"
        files += sorted(path.rglob("*.py")) if path.is_dir() else [path]
    return files


def test_no_network_imports() -> None:
    offenders = []
    for path in _python_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in NETWORK_MODULES:
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno} imports {name}")
    assert not offenders, offenders


class NoNetwork:
    """Make every socket entry point raise while active."""

    NAMES = ("socket", "create_connection", "getaddrinfo")

    def __enter__(self):
        self.saved = {n: getattr(socket, n) for n in self.NAMES}
        self.attempts: list[tuple] = []  # recorded even if the caller swallows the error

        def refuse(*args, **_kwargs):
            self.attempts.append(args)
            raise AssertionError("network access attempted")

        for name in self.NAMES:
            setattr(socket, name, refuse)
        return self

    def __exit__(self, *_exc):
        for name, value in self.saved.items():
            setattr(socket, name, value)


def test_full_run_without_network() -> None:
    with NoNetwork():
        report = ats.check(make())
        failing = ats.check(make(_contact(email="")))
    assert report.passed and not failing.passed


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
