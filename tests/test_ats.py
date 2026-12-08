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
import json
import socket
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ats  # noqa: E402
from ats import CheckInput, Location, PdfFacts, TypstFacts  # noqa: E402
from ats import simparse  # noqa: E402
from ats.facts import PageRaster, SectionMark, normalize, required_strings  # noqa: E402
from ats.parsed import compare, same_date  # noqa: E402
from ats.rules._pdf import join_runs, lines  # noqa: E402
from ats.truth import truth_from  # noqa: E402
from ats.headings import kind_for  # noqa: E402
from ats.rules import BY_ID, RULES, Rule  # noqa: E402
from ats.rules.template import contrast_ratio  # noqa: E402
from resume.doc import find_section  # noqa: E402
from pdf.read import Fill, PdfDoc, Run, read_pdf  # noqa: E402
from resume.fixtures import DeepFacts, VariantResult  # noqa: E402
from resume.render import render_full, view_model  # noqa: E402
from resume.sample import sample_main  # noqa: E402

TODAY = date(2026, 6, 1)
FAST = [r for r in RULES if r.tier == "fast"]
HEADINGS = ("ALEX EXAMPLE", "SUMMARY", "EXPERIENCE", "EDUCATION", "LANGUAGES", "PROJECTS",
            "SKILLS")
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "requests", "httpx", "ftplib"}
# Modules that must never reach the network (§4.1 of the plan).
OFFLINE_PATHS = ["ats", "resume/sample.py", "pdf/extract.py", "templates/files.py",
                 "ui/ats", "ui/render_loop.py", "ui/editor_frame.py", "ui/template_editor",
                 "pdf/read.py", "pdf/raster.py", "resume/fixtures.py", "ats_online"]
# The online checks' one network module (docs/plans/ats-online.md §8); every
# other module of ats_online/ is offline. tests/test_ats_online.py scans the
# whole repository for any other network import.
NETWORK_ALLOWED = {"ats_online/transport.py"}


# ── helpers ──────────────────────────────────────────────────────────────


def _pdf_text(view: dict, main: dict) -> str:
    """A "PDF" holding every resume string in print order, with headings."""
    lines = [e.text for e in required_strings(view, main)]
    return "\n".join(["Section headings:", *HEADINGS, *lines])


def make(main: dict | None = None, *, pages: tuple[str, ...] | None = None,
         headings: tuple[str, ...] = HEADINGS, warnings: tuple[str, ...] = (),
         images: int = 0, scope: str = "all", view_edit: Callable[[dict], None] | None = None,
         sections: tuple = (), doc: object = None, deep: object = None) -> CheckInput:
    main = main if main is not None else sample_main()
    view = view_model(main)
    if view_edit:
        view_edit(view)
    if pages is None:
        pages = (_pdf_text(view, main),)
    return CheckInput(main, view, PdfFacts(pages, (595.0, 842.0)),
                      TypstFacts(headings, images, warnings, sections), scope, TODAY,
                      doc=doc, deep=deep)


def _sec(main: dict, kind: str) -> dict:
    return find_section(main, kind)


def _job(main: dict, i: int = 0) -> dict:
    return _sec(main, "experience")["items"][i]


def _edited(edit: Callable[[dict], None]) -> dict:
    main = sample_main()
    edit(main)
    return main


def findings(inp: CheckInput, rule_id: str) -> list[ats.Finding]:
    """The rule's findings (run in the rule's own tier)."""
    tier = BY_ID[rule_id].tier if rule_id in BY_ID else "fast"
    return [f for f in ats.check(inp, tier).findings if f.rule_id == rule_id]


def expect(inp: CheckInput, rule_id: str, severity: str, location: Location | None = None,
           text: str | None = None) -> ats.Finding:
    found = findings(inp, rule_id)
    tier = BY_ID[rule_id].tier if rule_id in BY_ID else "fast"
    assert found, f"{rule_id}: no finding (report: {ats.check(inp, tier).to_json()['findings']})"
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
    assert list(report.passed_rules) == [r.id for r in FAST]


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
    assert len(report.passed_rules) == len(FAST), "the other rules still ran"


def test_template_scope_runs_only_template_rules() -> None:
    main = _edited(lambda m: _sec(m, "contact")["data"].update(email=""))
    report = ats.check(make(main, scope="template"))
    assert report.passed, report.findings
    template_ids = [r.id for r in FAST if r.scope == "template"]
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


def test_hyphenation() -> None:
    main = sample_main()
    text = _pdf_text(view_model(main), main)
    assert not findings(make(main, pages=(text,)), "hyphenation")
    # "Led the migration..." broken by an automatic hyphen at a line end
    broken = text.replace("migration", "migra\ufffetion", 1)
    found = expect(make(main, pages=(broken,)), "hyphenation", "warn")
    assert "'migra-tion'" in found.message and found.location.kind == "experience"
    # the user's own hyphen at a line end ("event-driven") is not a split word
    own = text.replace("event-driven", "event\ufffedriven", 1)
    assert not findings(make(main, pages=(own,)), "hyphenation")


def test_word_boundaries() -> None:
    main = sample_main()
    text = _pdf_text(view_model(main), main)
    assert not findings(make(main, pages=(text,)), "word-boundaries")
    glued = text.replace("Senior Software Engineer", "SeniorSoftware Engineer", 1)
    found = expect(make(main, pages=(glued,)), "word-boundaries", "warn",
                   text="glued")
    assert found.location.field == "position_name", found
    split = text.replace("Kubernetes", "Kuber netes", 1)
    found = expect(make(main, pages=(split,)), "word-boundaries", "warn", text="split")
    assert found.location.kind == "keywords", found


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


# ── section placement (compiler probe) ───────────────────────────────────


def _marks(*kinds_xy: tuple[str, float, float]) -> tuple[SectionMark, ...]:
    return tuple(SectionMark(kind, 1, x, y) for kind, x, y in kinds_xy)


def test_section_order() -> None:
    stacked = _marks(("contact", 20, 20), ("experience", 20, 120), ("keywords", 20, 500))
    assert not findings(make(sections=stacked), "section-order")
    assert not findings(make(sections=()), "section-order"), "no markers: nothing known"
    sidebar = _marks(("contact", 20, 20), ("experience", 200, 120), ("keywords", 20, 120))
    found = expect(make(sections=sidebar), "section-order", "warn", Location("keywords"))
    assert "beside Experience" in found.message, found.message
    above = _marks(("contact", 20, 20), ("experience", 200, 300), ("keywords", 20, 120))
    expect(make(sections=above), "section-order", "warn", text="above")


# ── settled tier: the PDF as pdf/read.py reads it ────────────────────────

_SAMPLE_DOC: list = []


def sample_doc() -> PdfDoc:
    """The sample resume rendered by the built-in template and read back."""
    if not _SAMPLE_DOC:
        _SAMPLE_DOC.append(read_pdf(render_full(json.dumps(sample_main())).pdf))
    return _SAMPLE_DOC[0]


def doc_text(doc: PdfDoc) -> tuple[str, ...]:
    """Page texts made from the runs, line by line (what an extractor gives)."""
    return tuple("\n".join(join_runs(line) for line in lines(page.runs))
                 for page in doc.pages)


def edit_runs(doc: PdfDoc, edit: Callable[[Run], Run | None]) -> PdfDoc:
    pages = tuple(replace(p, runs=tuple(r2 for r in p.runs if (r2 := edit(r)) is not None))
                  for p in doc.pages)
    return replace(doc, pages=pages)


def run_with(text: str) -> Callable[[Run], bool]:
    return lambda r: text in r.text


def settled(doc: PdfDoc | None = None, main: dict | None = None, **kw) -> CheckInput:
    """A CheckInput with ``doc`` (default: the sample's), its text and its
    tagged headings, as one render would give them."""
    doc = doc or sample_doc()
    headings = tuple(n.text for n in sample_doc().structure if n.type in ("H1", "H2"))
    return make(main, pages=kw.pop("pages", doc_text(doc)), doc=doc,
                headings=kw.pop("headings", headings), **kw)


def test_settled_sample_passes() -> None:
    report = ats.check(settled(), "settled")
    assert report.findings == (), report.to_json()["findings"]
    assert list(report.passed_rules) == [r.id for r in RULES if r.tier == "settled"]
    no_doc = ats.check(make(), "settled").rule_ids()
    pdf_rules = {r.id for r in RULES if r.tier == "settled" and not r.id.startswith("parsed-")}
    assert not no_doc & pdf_rules, f"no doc: the PDF-reading rules skip ({no_doc})"


def test_stream_order() -> None:
    first = min(r.order for r in sample_doc().runs)
    moved = edit_runs(sample_doc(), lambda r: replace(r, order=first - 1)
                      if "Kubernetes" in r.text else r)  # the skills line
    found = expect(settled(moved, pages=doc_text(sample_doc())), "stream-order", "warn")
    assert found.location.kind == "keywords", found


def test_hidden_text() -> None:
    white = edit_runs(sample_doc(), lambda r: replace(r, color=(1.0, 1.0, 1.0))
                      if "Kubernetes" in r.text else r)
    expect(settled(white), "hidden-text", "warn", text="colour matches")
    invisible = edit_runs(sample_doc(), lambda r: replace(r, render_mode=3)
                          if "Kubernetes" in r.text else r)
    expect(settled(invisible), "hidden-text", "warn", text="invisible")
    # white text on a dark box is visible
    page = sample_doc().pages[0]
    run = next(r for r in page.runs if "Kubernetes" in r.text)
    box = Fill(0, (0, run.y - 20, page.width, run.y + 5), (0.1, 0.1, 0.2), run.order - 1, True)
    dark = replace(white, pages=(replace(white.pages[0], fills=(*page.fills, box)),
                                 *white.pages[1:]))
    assert not findings(settled(dark), "hidden-text")


def test_font_unicode() -> None:
    doc = sample_doc()
    no_map = replace(doc, fonts=tuple(replace(f, has_tounicode=False) for f in doc.fonts))
    expect(settled(no_map), "font-unicode", "warn", text="no map")
    unmapped = edit_runs(doc, lambda r: replace(r, unmapped=3)
                         if "Kubernetes" in r.text else r)
    expect(settled(unmapped), "font-unicode", "warn", text="3 glyphs")


def test_link_targets() -> None:
    doc = sample_doc()
    page = doc.pages[0]
    wrong_mail = tuple(replace(l, uri="mailto:someone@else.example")
                       if l.uri.startswith("mailto:") else l for l in page.links)
    bad = replace(doc, pages=(replace(page, links=wrong_mail), *doc.pages[1:]))
    expect(settled(bad), "link-targets", "warn", Location("contact"))
    shown = edit_runs(doc, lambda r: replace(r, text="github.com/example")
                      if r.text == "GitHub" else r)
    assert not findings(settled(shown), "link-targets"), "same address"
    page = shown.pages[0]
    other = tuple(replace(l, uri="https://evil.example.org") if "github" in l.uri else l
                  for l in page.links)
    bad = replace(shown, pages=(replace(page, links=other), *shown.pages[1:]))
    expect(settled(bad), "link-targets", "warn", text="evil.example.org")


def test_pdf_metadata() -> None:
    expect(settled(replace(sample_doc(), info={})), "pdf-metadata", "warn",
           text="no meaningful title")
    expect(settled(replace(sample_doc(), info={"Title": "resume.pdf"})), "pdf-metadata",
           "warn", text="resume.pdf")
    expect(settled(replace(sample_doc(), lang=None)), "pdf-metadata", "warn",
           text="language")


def test_structure_tags() -> None:
    doc = sample_doc()
    plain = replace(doc, structure=tuple(replace(n, type="P") for n in doc.structure))
    expect(settled(plain), "structure-tags", "warn", text="no section headings")
    heads = [n for n in doc.structure if n.type == "H2"]
    swapped = {heads[0].text: heads[1].text, heads[1].text: heads[0].text}
    moved = replace(doc, structure=tuple(replace(n, text=swapped.get(n.text, n.text))
                                         if n.type == "H2" else n for n in doc.structure))
    expect(settled(moved), "structure-tags", "warn", text="don't match")


def test_header_footer() -> None:
    doc = edit_runs(sample_doc(), lambda r: replace(r, artifact=True,
                                                    artifact_type="Pagination")
                    if r.text == "alex@example.com" else r)
    expect(settled(doc), "header-footer", "warn", Location("contact", field="email"))


def test_outside_page() -> None:
    doc = edit_runs(sample_doc(), lambda r: replace(r, x=r.x + 500)
                    if "Kubernetes" in r.text else r)
    expect(settled(doc), "outside-page", "warn", text="outside page 1")


def test_columns() -> None:
    doc = sample_doc()
    page = doc.pages[0]
    skills = ["Kubernetes", "Terraform", "Observability", "PostgreSQL"]
    bullets = [b for b in view_model(sample_main())["experiences"][0]["bullets"]]
    template = page.runs[0]
    runs = []
    for i, (left, right) in enumerate(zip(skills, bullets + bullets, strict=False)):
        y = 200 + 14 * i
        runs.append(replace(template, text=left, x=20, y=y, width=60, size=9, order=2 * i))
        runs.append(replace(template, text=right[:40], x=180, y=y, width=300, size=9,
                            order=2 * i + 1))
    two = replace(doc, pages=(replace(page, runs=(*page.runs, *runs)),))
    expect(settled(two, pages=doc_text(doc)), "columns", "warn", text="lines sit beside")


def test_rotated_text() -> None:
    doc = edit_runs(sample_doc(), lambda r: replace(r, angle=90.0)
                    if "Kubernetes" in r.text else r)
    expect(settled(doc), "rotated-text", "warn", text="90°")


def test_tiny_text() -> None:
    doc = edit_runs(sample_doc(), lambda r: replace(r, size=4.0)
                    if "Kubernetes" in r.text else r)
    expect(settled(doc), "tiny-text", "warn", text="4.0 pt")


def test_overlap() -> None:
    doc = sample_doc()
    page = doc.pages[0]
    target = next(r for r in page.runs if "Kubernetes" in r.text)
    over = replace(target, text="Hidden keywords stuffed here", order=target.order + 1)
    bad = replace(doc, pages=(replace(page, runs=(*page.runs, over)),))
    expect(settled(bad, pages=doc_text(doc)), "overlap", "warn", text="on top of")


def test_simulated_parser_reads_the_sample() -> None:
    parsed = simparse.parse("\n".join(doc_text(sample_doc())))
    assert parsed.name == "ALEX EXAMPLE" and parsed.email == "alex@example.com", parsed
    assert [(j.title, j.start, j.ongoing) for j in parsed.jobs] == [
        ("Senior Software Engineer", (2022, 3), True),
        ("Software Engineer", (2018, 9), False)], parsed.jobs
    assert parsed.jobs[1].end == (2022, 2)
    assert "Kubernetes" in parsed.skills and len(parsed.skills) == 8, parsed.skills
    assert simparse.parse_date("Sept 2020") == (2020, 9)
    assert simparse.parse_date("03/2020") == (2020, 3)
    assert simparse.parse_date("2019") == (2019, None)
    assert simparse.parse_date("Spring 2020") is None


def test_truth_and_compare() -> None:
    main = sample_main()
    truth = truth_from(view_model(main), main)
    assert truth.name.text == "Alex Example" and len(truth.jobs) == 2
    assert truth.jobs[0].start_ym == (2022, 3) and truth.jobs[0].ongoing
    assert truth.jobs[1].end_ym == (2022, 2)
    perfect = simparse.parse("\n".join(doc_text(sample_doc())))
    assert compare(perfect, truth).all() == []
    assert same_date((2022, None), (2022, 3)) and not same_date((2021, 3), (2022, 3))
    wrong = replace(perfect, email=None, jobs=perfect.jobs[:1])
    issues = compare(wrong, truth)
    assert [i.title for i in issues.contact] == ["Email not read"], issues
    assert {i.title for i in issues.jobs} == {"Jobs split wrongly", "Job not found"}, issues


def _text_edit(old: str, new: str) -> tuple[str, ...]:
    pages = doc_text(sample_doc())
    assert old in pages[0], old
    return (pages[0].replace(old, new, 1), *pages[1:])


def test_parsed_contact() -> None:
    assert not findings(settled(), "parsed-contact")
    pages = _text_edit("ALEX EXAMPLE", "Curriculum Vitae\nALEX EXAMPLE")
    found = expect(settled(pages=pages), "parsed-contact", "warn",
                   Location("contact", field="name"))
    assert "Curriculum Vitae" in found.message


def test_parsed_jobs() -> None:
    assert not findings(settled(), "parsed-jobs")
    pages = _text_edit("Sep 2018 – Feb 2022", "since the autumn after graduating")
    expect(settled(pages=pages), "parsed-jobs", "warn", Location("experience"),
           text="find 1 job")
    pages = _text_edit("Senior Software Engineer | Example Corp",
                       "Example Corp | Senior Software Engineer")
    found = findings(settled(pages=pages), "parsed-jobs")
    assert {f.title for f in found} == {"Job title read wrongly"}, found
    main = sample_main()
    current, past = (job["uid"] for job in _sec(main, "experience")["items"][:2])
    for old, new, title, location in (
            ("Mar 2022 – Present", "Mar 2021 – Present", "Start date not recognised",
             Location("experience", current, "start_date")),
            ("Mar 2022 – Present", "Mar 2022 – 2023", "Current job not recognised",
             Location("experience", current)),
            ("Sep 2018 – Feb 2022", "Sep 2018 – Feb 2021", "End date not recognised",
             Location("experience", past, "end_date"))):
        found = findings(settled(main=main, pages=_text_edit(old, new)), "parsed-jobs")
        assert [(f.title, f.location) for f in found] == [(title, location)], (new, found)
    # a job without a start date: job-fields reports it, the comparison is skipped
    undated = _edited(lambda m: _job(m, 1).update(start_date=""))
    assert not findings(settled(main=undated, pages=_text_edit("Sep 2018 – Feb 2022", "")),
                        "parsed-jobs")


def test_parsed_education() -> None:
    assert not findings(settled(), "parsed-education")
    pages = _text_edit("EDUCATION\n", "")
    found = expect(settled(pages=pages), "parsed-education", "warn")
    assert found.location.kind == "education", found


def test_parsed_skills() -> None:
    assert not findings(settled(), "parsed-skills")
    pages = doc_text(sample_doc())
    skills_line = next(line for line in pages[0].splitlines() if "Kubernetes" in line)
    pages = _text_edit(skills_line, skills_line.replace(" | ", " / "))
    expect(settled(pages=pages), "parsed-skills", "warn", Location("keywords"))


# ── deep tier ────────────────────────────────────────────────────────────


def test_template_robustness() -> None:
    ok = DeepFacts((VariantResult("long-titles", "long job titles", ()),), ())
    assert not findings(make(deep=ok), "template-robustness")
    new = DeepFacts((VariantResult("long-titles", "long job titles",
                                   (("reading-order", "Text read out of order"),)),), ())
    found = expect(make(deep=new), "template-robustness", "warn", text="long job titles")
    assert "reading-order" in found.message
    broken = DeepFacts((VariantResult("swap-sections", "sections in a different order", (),
                                      broken="sections are read in the old order"),), ())
    expect(make(deep=broken), "template-robustness", "warn", text="old order")
    failed = DeepFacts((VariantResult("minimal", "a minimal resume", (),
                                      error="TemplateError: boom"),), ())
    expect(make(deep=failed), "template-robustness", "warn", text="doesn't render")


def test_a_variant_that_fails_is_reported() -> None:
    from resume.fixtures import Variant, run_variant

    def broken_template(main: dict) -> None:
        main["style"]["files"] = {"main.typ": '#panic("boom")'}

    result = run_variant(Variant("broken", "a broken variant", broken_template),
                         sample_main(), {})
    assert result.error and "boom" in result.error and not result.new_findings, result


def test_cancellation() -> None:
    from ats.cancel import Cancelled, cancel_when, checkpoint

    checkpoint()  # outside cancel_when: nothing
    with cancel_when(lambda: False):
        checkpoint()
        with cancel_when(lambda: True):
            try:
                ats.check(make(), "settled")
            except Cancelled:
                pass
            else:
                raise AssertionError("a cancelled check ran to the end")
        checkpoint()  # the outer state is restored
    assert ats.check(make()).passed, "cancellation leaked out of cancel_when"


def test_deep_facts_stop_soon_when_stale() -> None:
    import time

    from resume.fixtures import StaleCheck, deep_facts
    from resume.render import _pdf_doc, check_rendered

    rendered = render_full(json.dumps(sample_main()))
    check_rendered(rendered)  # as in the editor: the fast and settled tiers ran
    check_rendered(rendered, tier="settled")
    start = time.perf_counter()
    try:
        deep_facts(rendered, _pdf_doc(rendered), lambda: time.perf_counter() - start > 0.03)
    except StaleCheck:
        late = (time.perf_counter() - start - 0.03) * 1000
        assert late < 20, f"stopped {late:.0f} ms after going stale"
    else:
        raise AssertionError("deep_facts ignored stale()")


def test_text_as_graphics() -> None:
    clean = DeepFacts((), (PageRaster(0, 5000, 0, None),))
    assert not findings(settled(deep=clean), "text-as-graphics")
    outlined = DeepFacts((), (PageRaster(0, 5000, 900, (10, 10, 200, 40)),))
    expect(settled(deep=outlined), "text-as-graphics", "warn", text="Page 1")
    assert not findings(make(deep=outlined), "text-as-graphics"), "no PdfDoc: unknown"
    # the reader couldn't read the page: no runs, so all ink looks unexplained
    for problem in ("content: page too large", "fonts: encoding WinAnsi-X"):
        blind = replace(sample_doc(), unsupported=(problem,))
        everything = DeepFacts((), (PageRaster(0, 5000, 5000, (20, 20, 570, 570)),))
        assert not findings(settled(blind, deep=everything), "text-as-graphics"), problem


def test_unreadable_pages_are_not_rastered() -> None:
    """deep_facts doesn't raster pages the reader couldn't read."""
    import resume.fixtures as fixtures

    rendered = render_full(json.dumps(sample_main()))
    blind = replace(sample_doc(), pages=tuple(replace(p, runs=()) for p in sample_doc().pages),
                    unsupported=("content: page too large",))
    variants, fixtures.VARIANTS = fixtures.VARIANTS, ()
    try:
        assert fixtures.deep_facts(rendered, blind).rasters == ()
        assert fixtures.deep_facts(rendered, sample_doc()).rasters, "readable: rastered"
    finally:
        fixtures.VARIANTS = variants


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
    return [f for f in files if f.relative_to(ROOT).as_posix() not in NETWORK_ALLOWED]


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
