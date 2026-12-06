"""
tests/test_pdf_correctness.py
PDF correctness checks for the Typst renderer, on the synthetic fixtures from
tools/perf_fixtures.py. No pytest needed; uses QtPdf to inspect the output.

Run:  uv run python tests/test_pdf_correctness.py

Checks (both fixtures):
  - every page is A4 (US Letter when the template picks it)
  - text extracts in document order (what ATS parsers rely on)
  - every contact/org/school/project URL is a clickable link
  - every font is embedded
  - user text is literal: markup-like input cannot inject Typst markup
  - margins (0 mm, small, asymmetric) are honoured on EVERY page: visible text
    stays inside them and reaches the left margin
  - the same reading order, links and margins hold for US Letter paper and for
    non-default layout options (labels, dates below, skills as a list)
  - with default layout options the PDF is byte-identical to tests/golden/
    default-pdf.json (timestamps / IDs masked; skipped with another typst or
    font set). After an intended change:
        uv run python tests/test_pdf_correctness.py --update-golden
Reported, not asserted:
  - font families used when the chosen font is missing (fontconfig fallback)
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
import zlib
from functools import cache
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QModelIndex  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtPdf import QPdfDocument, QPdfLinkModel  # noqa: E402

from ats.facts import normalize as _norm  # noqa: E402
from db.database import Database  # noqa: E402
from pdf.extract import pdf_facts  # noqa: E402
from resume import doc as resume_doc  # noqa: E402
from resume.render import render_main  # noqa: E402
from tools.perf_fixtures import SIZES, build_fixture  # noqa: E402

A4_PT = (595.28, 841.89)
LETTER_PT = (612.0, 792.0)
CUSTOM_LAYOUT = {
    "heading_labels": {"experience": "Work History", "keywords": "Core Skills",
                       "summary": "Profile"},
    "heading_upper": False,
    "heading_rule": False,
    "contact_align": "left",
    "contact_separator": "·",
    "date_position": "below",
    "skills_style": "list",
    "bullet": "–",
}
# name -> (layout options, page size)
LAYOUT_CASES = {"us-letter": ({"paper": "us-letter"}, LETTER_PT),
                "custom": (CUSTOM_LAYOUT, A4_PT)}
MM = 72 / 25.4
INJECTION = "#set page(width: 1pt) *bold* $x^2$ [x](y) <b>tag</b> {{ jinja }} \\ #"
# (top, bottom, left, right) in mm
MARGIN_CASES = [(0, 0, 0, 0), (2, 2, 2, 2), (3, 10, 5, 12)]
MARGIN_TOL_MM = 0.2  # glyph side bearings
# Ink left of the text origin: with dates below the title, a line can start
# with "Jan", and Noto Sans "J" overhangs its origin by ~0.4 mm at that size.
OVERHANG_TOL_MM = 0.5
FIRST_LINE_MAX_MM = 4.0  # first baseline sits within this of the top margin

_app = QGuiApplication.instance() or QGuiApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-pdftest-"))
_docs: list = []  # keep QPdfDocument/QBuffer pairs alive


# ── helpers ───────────────────────────────────────────────────────────


@cache
def _fixture(size: str, font: str = "Noto Sans", margins: tuple | None = None):
    name = f"{size}-{font.replace(' ', '_')}-{margins}".replace(" ", "")
    fx = build_fixture(_tmp / f"{name}.db", size, font)
    if margins is not None:
        db = Database(fx.db_path)
        db.connect()
        try:
            db.execute(
                "UPDATE resume_template SET margin_top=?, margin_bottom=?, "
                "margin_left=?, margin_right=?",
                margins,
            )
            fx.doc = resume_doc.build(db, fx.profile_id)  # style is snapshotted
        finally:
            db.close()
    return fx


def _render_fixture(fx, first_bullet: str | None = None, layout: dict | None = None) -> bytes:
    """Render the fixture's resume document (optionally editing one bullet,
    or with the template's layout options replaced by ``layout``).

    Margins come from the document's style, snapshotted from the template
    when the fixture was built, so _fixture() rebuilds the doc after changing them.
    """
    main = copy.deepcopy(fx.doc["main"])
    if first_bullet is not None:
        experience = next(s for s in main["sections"] if s["kind"] == "experience")
        experience["items"][0]["bullets"][0]["text"] = first_bullet
    if layout is not None:
        main["style"]["layout"] = layout
    return render_main(json.dumps(main))


def _load(pdf: bytes) -> QPdfDocument:
    buf = QBuffer()
    buf.setData(QByteArray(pdf))
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    doc = QPdfDocument()
    doc.load(buf)
    _docs.append((doc, buf))
    assert doc.status() == QPdfDocument.Status.Ready, f"PDF failed to load: {doc.error()}"
    return doc


def _text(pdf: bytes) -> str:
    """The PDF's text as the ATS checker reads it (pdf/extract.py), normalized."""
    return _norm(" ".join(pdf_facts(pdf).pages))


def _links(doc: QPdfDocument) -> set[str]:
    urls = set()
    for page in range(doc.pageCount()):
        model = QPdfLinkModel()
        model.setDocument(doc)
        model.setPage(page)
        for row in range(model.rowCount(QModelIndex())):
            url = model.data(model.index(row, 0), QPdfLinkModel.Role.Url.value)
            if url is not None and url.toString():
                urls.add(url.toString())
    return urls


def _pdf_objects(pdf: bytes) -> bytes:
    """Raw bytes plus every Flate stream inflated (object streams hide dicts)."""
    chunks = [pdf]
    for m in re.finditer(rb"stream\r?\n", pdf):
        end = pdf.find(b"endstream", m.end())
        try:
            chunks.append(zlib.decompress(pdf[m.end():end]))
        except zlib.error:
            pass
    return b"\n".join(chunks)


def _fonts(pdf: bytes) -> tuple[int, int, set[str]]:
    """(font descriptors, embedded font files, base font names)."""
    objs = _pdf_objects(pdf)
    descriptors = len(re.findall(rb"/Type\s*/FontDescriptor", objs))
    files = len(re.findall(rb"/FontFile[23]?\s", objs))
    names = {m.decode("latin-1").split("+")[-1]
             for m in re.findall(rb"/BaseFont\s*/([^\s/<>\[\]()]+)", objs)}
    return descriptors, files, names


def _visible_text_box(doc: QPdfDocument, page: int) -> tuple[float, float, float, float]:
    """(top, bottom, left, right) distance in mm from each paper edge to the
    nearest visible text. Trailing line-break spaces are ignored: their boxes
    can sit past the edge but draw nothing."""
    size = doc.pagePointSize(page)
    text = doc.getAllText(page).text()
    rects, index = [], 0
    for line in text.split("\n"):
        visible = line.rstrip()
        lead = len(visible) - len(visible.lstrip())
        if visible.strip():
            sel = doc.getSelectionAtIndex(page, index + lead, len(visible) - lead)
            rects.append(sel.boundingRectangle())
        index += len(line) + 1
    top = min(r.top() for r in rects)
    bottom = max(r.bottom() for r in rects)
    left = min(r.left() for r in rects)
    right = max(r.right() for r in rects)
    return (top / MM, (size.height() - bottom) / MM,
            left / MM, (size.width() - right) / MM)


# ── checks ────────────────────────────────────────────────────────────


def test_a4_pages() -> None:
    for size in SIZES:
        doc = _load(_render_fixture(_fixture(size)))
        for p in range(doc.pageCount()):
            sz = doc.pagePointSize(p)
            assert abs(sz.width() - A4_PT[0]) < 1 and abs(sz.height() - A4_PT[1]) < 1, \
                f"{size} page {p} is {sz.width():.1f}x{sz.height():.1f}pt"


def test_text_in_reading_order() -> None:
    for size in SIZES:
        fx = _fixture(size)
        text = _text(_render_fixture(fx))
        pos = 0
        for want in fx.expected_in_order:
            idx = text.find(_norm(want), pos)
            assert idx >= 0, (f"{size}: {want!r} missing or out of order "
                              f"after offset {pos}: ...{text[pos:pos + 120]!r}")
            pos = idx + 1


def test_links_clickable() -> None:
    for size in SIZES:
        fx = _fixture(size)
        links = _links(_load(_render_fixture(fx)))
        missing = [u for u in fx.expected_links if u not in links]
        assert not missing, f"{size}: links not clickable: {missing}"


def test_fonts_embedded() -> None:
    for size in SIZES:
        descriptors, files, names = _fonts(_render_fixture(_fixture(size)))
        assert descriptors > 0, f"{size}: no font descriptors found"
        assert files >= descriptors, \
            f"{size}: {descriptors - files} font(s) not embedded ({names})"


def test_user_text_is_literal() -> None:
    fx = _fixture("typical")
    pdf = _render_fixture(fx, INJECTION)
    sz = _load(pdf).pagePointSize(0)
    assert abs(sz.width() - A4_PT[0]) < 1, f"injected page width {sz.width()}"
    text = _text(pdf)
    assert _norm(INJECTION) in text, f"injection text altered: {text[:400]!r}"


def test_margins_on_every_page() -> None:
    for margins in MARGIN_CASES:
        doc = _load(_render_fixture(_fixture("large", margins=margins)))
        assert doc.pageCount() > 1, "need a multi-page resume to test later pages"
        want_top, want_bottom, want_left, want_right = margins
        lefts = []
        for page in range(doc.pageCount()):
            top, bottom, left, right = _visible_text_box(doc, page)
            where = f"margins {margins} page {page + 1}"
            assert top >= want_top - MARGIN_TOL_MM, f"{where}: text {top:.1f} mm from top"
            assert top <= want_top + FIRST_LINE_MAX_MM, \
                f"{where}: first line {top:.1f} mm from top (top margin ignored?)"
            assert bottom >= want_bottom - MARGIN_TOL_MM, \
                f"{where}: text {bottom:.1f} mm from bottom"
            assert left >= want_left - MARGIN_TOL_MM, f"{where}: text {left:.1f} mm from left"
            assert right >= want_right - MARGIN_TOL_MM, \
                f"{where}: text {right:.1f} mm from right"
            lefts.append(left)
        assert min(lefts) <= want_left + 1.0, \
            f"margins {margins}: text never reaches the left margin ({min(lefts):.1f} mm)"


def test_layout_cases_page_size_order_and_links() -> None:
    for name, (layout, page) in LAYOUT_CASES.items():
        for size in SIZES:
            fx = _fixture(size)
            pdf = _render_fixture(fx, layout=layout)
            doc = _load(pdf)
            for p in range(doc.pageCount()):
                sz = doc.pagePointSize(p)
                assert abs(sz.width() - page[0]) < 1 and abs(sz.height() - page[1]) < 1, \
                    f"{name}/{size} page {p} is {sz.width():.1f}x{sz.height():.1f}pt"
            text, pos = _text(pdf), 0
            for want in fx.expected_in_order:
                idx = text.find(_norm(want), pos)
                assert idx >= 0, f"{name}/{size}: {want!r} missing or out of order"
                pos = idx + 1
            missing = [u for u in fx.expected_links if u not in _links(doc)]
            assert not missing, f"{name}/{size}: links not clickable: {missing}"
    custom = _text(_render_fixture(_fixture("typical"), layout=CUSTOM_LAYOUT))
    for label in ("Profile", "Work History", "Core Skills"):
        assert _norm(label) in custom, f"heading label {label!r} not printed"
    assert "EXPERIENCE" not in _text(_render_fixture(_fixture("typical"), layout=CUSTOM_LAYOUT))


def test_layout_cases_margins_on_every_page() -> None:
    margins = MARGIN_CASES[-1]
    for name, (layout, _page) in LAYOUT_CASES.items():
        doc = _load(_render_fixture(_fixture("large", margins=margins), layout=layout))
        want_top, want_bottom, want_left, want_right = margins
        for page in range(doc.pageCount()):
            top, bottom, left, right = _visible_text_box(doc, page)
            where = f"{name} page {page + 1}"
            assert top >= want_top - MARGIN_TOL_MM, f"{where}: text {top:.1f} mm from top"
            assert top <= want_top + FIRST_LINE_MAX_MM, f"{where}: top margin ignored?"
            assert bottom >= want_bottom - MARGIN_TOL_MM, f"{where}: {bottom:.1f} mm from bottom"
            assert left >= want_left - OVERHANG_TOL_MM, f"{where}: {left:.1f} mm from left"
            assert right >= want_right - MARGIN_TOL_MM, f"{where}: {right:.1f} mm from right"


def test_layout_strings_are_literal() -> None:
    """Heading labels and the separator are data, never markup."""
    layout = {"heading_labels": {"experience": "#set page(width: 1pt) *x*"},
              "contact_separator": "#[]", "heading_upper": False}
    pdf = _render_fixture(_fixture("typical"), layout=layout)
    assert abs(_load(pdf).pagePointSize(0).width() - A4_PT[0]) < 1
    text = _text(pdf)
    assert _norm("#set page(width: 1pt) *x*") in text and "#[]" in text, text[:300]


# ── byte identity of the default PDF ──────────────────────────────────

GOLDEN = ROOT / "tests" / "golden" / "default-pdf.json"
_MASKS = (  # what changes between two renders of the same resume
    (rb"\d{4}-\d\d-\d\dT[\d:.+\-Z]+", b"T"),  # XMP dates
    (rb"D:\d{14}[^)]*", b"D"),  # /CreationDate, /ModDate
    (rb"/ID\s*\[[^\]]*\]", b"/ID"),
    (rb"<[0-9A-Fa-f]{32}>", b"<ID>"),
    (rb"uuid:[0-9a-f-]+", b"uuid"),
    (rb"(<xmpMM:(?:Instance|Document)ID>)[^<]*", rb"\1"),  # random per process
)


def _masked_sha(pdf: bytes) -> str:
    import hashlib

    for pattern, repl in _MASKS:
        pdf = re.sub(pattern, repl, pdf)
    return hashlib.sha256(pdf).hexdigest()


def _default_pdfs() -> dict[str, bytes]:
    """The built-in template with default layout options: the fixtures and
    the template editor's sample."""
    from resume.sample import sample_main

    pdfs = {size: _render_fixture(_fixture(size)) for size in SIZES}
    pdfs["sample"] = render_main(json.dumps(sample_main()))
    return pdfs


def _environment(pdfs: dict[str, bytes]) -> dict:
    """What the bytes depend on besides the template: the compiler and fonts."""
    import importlib.metadata

    fonts = sorted(set().union(*(_fonts(pdf)[2] for pdf in pdfs.values())))
    return {"typst": importlib.metadata.version("typst"), "fonts": fonts}


def update_golden() -> None:
    pdfs = _default_pdfs()
    again = _default_pdfs()
    shas = {name: _masked_sha(pdf) for name, pdf in pdfs.items()}
    assert shas == {name: _masked_sha(pdf) for name, pdf in again.items()}, \
        "two renders differ after masking: extend _MASKS"
    GOLDEN.write_text(json.dumps({**_environment(pdfs), "sha256": shas}, indent=2) + "\n",
                      encoding="utf-8")
    print(f"wrote {GOLDEN}")


def test_default_pdf_is_byte_identical() -> None:
    """With default layout options the PDF must not change (AGENTS.md,
    "Modifying the Resume Template"): timestamps and IDs masked. After an
    intended change, run with --update-golden and commit the file."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    pdfs = _default_pdfs()
    env = _environment(pdfs)
    if env != {k: golden[k] for k in env}:
        print(f"  SKIP byte identity: golden made with {golden['typst']} / "
              f"{golden['fonts']}, here {env['typst']} / {env['fonts']}")
        return
    changed = [name for name, pdf in pdfs.items() if _masked_sha(pdf) != golden["sha256"][name]]
    assert not changed, (f"the default PDF changed for {changed}; if intended, run "
                         "tests/test_pdf_correctness.py --update-golden")


# ── reports (informational) ───────────────────────────────────────────


def report_font_fallback() -> None:
    from pdf.typst_engine import font_warnings

    _, _, names = _fonts(_render_fixture(_fixture("typical", "Arial")))
    print(f"\n  fonts used when the template asks for 'Arial': {sorted(names)}")
    for w in font_warnings():
        print(f"    typst warning: {w}")


# ── runner ────────────────────────────────────────────────────────────


def main() -> int:
    if "--update-golden" in sys.argv:
        update_golden()
        return 0
    print(f"artifacts: {_tmp}")
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
    report_font_fallback()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
