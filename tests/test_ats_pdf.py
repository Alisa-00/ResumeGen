"""
tests/test_ats_pdf.py
The ATS checker on real rendered PDFs (QtPdf, offscreen; no pytest).

Run:  uv run python tests/test_ats_pdf.py

  - the perf fixtures (built-in template) produce no fail
  - content problems (no email, a private-use character) are found
  - template problems (columns, a field not printed, a non-standard heading,
    a package import) are found
  - every check runs with the network disabled
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from ats import Location, Report  # noqa: E402
from resume.doc import find_section  # noqa: E402
from resume.render import check_rendered, render_full  # noqa: E402
from templates.files import OfflineError, builtin_files  # noqa: E402
from tests.test_ats import NoNetwork  # noqa: E402
from tools.perf_fixtures import SIZES, build_fixture  # noqa: E402

_app = QGuiApplication.instance() or QGuiApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-atspdf-"))
TODAY = date(2026, 6, 1)
_fixtures: dict[str, dict] = {}


# ── helpers ──────────────────────────────────────────────────────────────


def _main(size: str = "typical") -> dict:
    """A fresh copy of the fixture's resume ``main`` (date format MMM YYYY)."""
    if size not in _fixtures:
        _fixtures[size] = build_fixture(_tmp / f"{size}.db", size).doc["main"]
    return copy.deepcopy(_fixtures[size])


def check(main: dict, scope: str = "all") -> Report:
    with NoNetwork():
        return check_rendered(render_full(json.dumps(main, ensure_ascii=False)), scope, TODAY)


def _summary(report: Report) -> list[str]:
    return [f"{f.severity} {f.rule_id}: {f.message}" for f in report.findings]


def _ids(report: Report, severity: str | None = None) -> set[str]:
    return {f.rule_id for f in report.findings if severity in (None, f.severity)}


# ── built-in template ────────────────────────────────────────────────────


def test_fixtures_have_no_fail() -> None:
    for size in SIZES:
        report = check(_main(size))
        assert report.passed, f"{size}: {_summary(report)}"
        assert "content-roundtrip" not in _ids(report), _summary(report)
        assert "reading-order" not in _ids(report), _summary(report)
        assert "standard-headings" not in _ids(report), _summary(report)
    assert _ids(check(_main("large")), "warn") >= {"page-count"}, "4 pages"


def test_cleared_email_fails() -> None:
    main = _main()
    contact = find_section(main, "contact")["data"]
    contact["email"] = ""
    report = check(main)
    assert not report.passed
    found = [f for f in report.findings if f.rule_id == "contact-email"]
    assert found and found[0].location == Location("contact", None, "email"), _summary(report)
    contact["email"] = "alex@example.com"
    assert check(main).passed


def test_private_use_character_in_bullet() -> None:
    main = _main()
    bullet = find_section(main, "experience")["items"][0]["bullets"][0]
    bullet["text"] += " "
    report = check(main)
    special = [f for f in report.findings if f.rule_id == "special-chars"]
    assert special and special[0].location == Location("experience", bullet["uid"], "text"), \
        _summary(report)
    assert "glyph-mapping" not in _ids(report), "the source contains it: not a font problem"


def test_template_scope_ignores_content() -> None:
    main = _main()
    find_section(main, "contact")["data"]["email"] = ""
    report = check(main, scope="template")
    assert report.passed and "contact-email" not in _ids(report), _summary(report)


# ── custom templates ─────────────────────────────────────────────────────

# main.typ's section loop, as shipped.
_LOOP_START = "#for key in data.section_order {"


def _custom(main: dict, edit) -> dict:
    """``main`` using the built-in source with ``edit(files)`` applied."""
    files = builtin_files()
    edit(files)
    main["style"]["files"] = files
    return main


def _sidebar(files: dict) -> None:
    """Two columns: a narrow sidebar (education, languages, skills) left of
    the summary, experience and projects; the sidebar is read first."""
    head, _loop = files["main.typ"].split(_LOOP_START)
    files["main.typ"] = head + """#grid(columns: (1fr, 2fr), column-gutter: 12pt,
  {
    if data.education.len() > 0 { education(data.education) }
    if data.languages.len() > 0 { languages(data.languages) }
    if data.keywords.len() > 0 { skills(data.keywords) }
  },
  {
    summary(data.summary)
    if data.experiences.len() > 0 { experience(data.experiences) }
    if data.projects.len() > 0 { projects(data.projects) }
  },
)
"""


def test_two_column_grid_breaks_reading_order() -> None:
    report = check(_custom(_main(), _sidebar), scope="template")
    found = [f for f in report.findings if f.rule_id == "reading-order"]
    assert found and found[0].severity == "fail", _summary(report)
    assert not report.passed


def test_template_never_printing_email_fails_roundtrip() -> None:
    def drop_email(files: dict) -> None:
        line = '    if c.email != "" { items.push(weblink("mailto:" + c.email, c.email)) }\n'
        assert line in files["sections.typ"]
        files["sections.typ"] = files["sections.typ"].replace(line, "")
    main = _custom(_main(), drop_email)
    email = find_section(main, "contact")["data"]["email"]
    report = check(main, scope="template")
    found = [f for f in report.findings if f.rule_id == "content-roundtrip"]
    assert found and found[0].severity == "fail", _summary(report)
    assert email in found[0].message and found[0].location == Location("contact", None, "email")


def test_heading_label_my_journey_fails_standard_headings() -> None:
    main = _main()
    main["style"]["layout"] = {"heading_labels": {"experience": "My Journey"}}
    report = check(main, scope="template")
    found = [f for f in report.findings if f.rule_id == "standard-headings"]
    assert found and found[0].severity == "fail", _summary(report)
    assert found[0].location == Location("experience")
    assert "my journey" in found[0].message.lower(), found[0].message


def test_package_import_refused_offline() -> None:
    def add_import(files: dict) -> None:
        files["main.typ"] = '#import "@preview/x:0.1.0": *\n' + files["main.typ"]
    main = _custom(_main(), add_import)
    with NoNetwork() as guard:
        try:
            render_full(json.dumps(main))
        except OfflineError as e:
            assert e.file == "main.typ" and e.line == 1, (e.file, e.line)
            assert "internet" in str(e)
        else:
            raise AssertionError("a package import compiled")
    assert not guard.attempts, f"network used: {guard.attempts}"


def test_builtin_source_as_custom_files_matches() -> None:
    """Customize source without edits renders the same text as the built-in."""
    from pdf.extract import pdf_facts

    plain = render_full(json.dumps(_main()))
    custom = render_full(json.dumps(_custom(_main(), lambda files: None)))
    assert pdf_facts(plain.pdf).pages == pdf_facts(custom.pdf).pages
    assert plain.typst.headings == custom.typst.headings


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
