"""
tests/test_pdf_reader.py
pdf/read.py, the ATS checker's own PDF reader (no Qt needed).

Run:  uv run python tests/test_pdf_reader.py

Typst output (the sample and the perf fixtures) must be read completely: all
text, positions, fonts, links, metadata and tags. Hand-built PDFs cover the
operators Typst doesn't emit and damaged input, which must never raise
anything but PdfReadError.
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ats.facts import normalize, required_strings  # noqa: E402
from ats.rules._pdf import body_runs, join_runs, lines  # noqa: E402
from pdf.read import PdfReadError, read_pdf, text_string  # noqa: E402
from resume.render import render_full, view_model  # noqa: E402
from resume.sample import sample_main  # noqa: E402
from tools.perf_fixtures import build_fixture  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="resumegen-reader-"))


# ── a minimal PDF writer for hand-built cases ────────────────────────────


def build_pdf(content: bytes, *, extra: dict[int, bytes] | None = None,
              resources: bytes = b"<</Font<</F1 4 0 R>>>>", compress: bool = True,
              info: bytes = b"<</Title(Hand built)>>", catalog_extra: bytes = b"") -> bytes:
    """A one-page PDF: objects 1 catalog, 2 pages, 3 page, 4 Helvetica,
    5 content, 6 info, then ``extra`` objects."""
    body = zlib.compress(content) if compress else content
    filt = b"/Filter/FlateDecode" if compress else b""
    objects = {
        1: b"<</Type/Catalog/Pages 2 0 R" + catalog_extra + b">>",
        2: b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        3: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Resources " + resources +
           b"/Contents 5 0 R>>",
        4: b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/FirstChar 32"
           b"/Widths[" + b" ".join(b"500" for _ in range(95)) + b"]>>",
        5: b"<</Length " + str(len(body)).encode() + filt + b">>\nstream\n" + body +
           b"\nendstream",
        6: info,
        **(extra or {}),
    }
    out = bytearray(b"%PDF-1.7\n")
    offsets = {}
    for num in sorted(objects):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode() + objects[num] + b"\nendobj\n"
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for num in range(1, size):
        out += f"{offsets.get(num, 0):010d} 00000 {'n' if num in offsets else 'f'} \n".encode()
    out += f"trailer\n<</Size {size}/Root 1 0 R/Info 6 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def runs_of(pdf: bytes) -> list:
    return [r for r in read_pdf(pdf).pages[0].runs if r.text.strip()]


# ── Typst output ─────────────────────────────────────────────────────────


def _check_typst_pdf(main: dict) -> None:
    rendered = render_full(json.dumps(main))
    doc = read_pdf(rendered.pdf)
    assert doc.unsupported == (), doc.unsupported
    text = normalize(join_runs([r for p in doc.pages for line in lines(body_runs(p))
                                for r in line]))
    view = view_model(main)
    missing = [e.text for e in required_strings(view, main) if e.norm not in text]
    assert not missing, f"not read: {missing[:5]}"
    assert all(f.embedded and f.has_tounicode for f in doc.fonts), doc.fonts
    assert doc.info.get("Title") == view["contact"]["name"], doc.info
    assert doc.lang and doc.tagged
    headings = [n.text for n in doc.structure if n.type == "H2"]
    assert "EXPERIENCE" in headings, headings
    runs = [r for p in doc.pages for r in body_runs(p)]
    assert all(r.angle == 0 and r.render_mode == 0 and r.unmapped == 0 for r in runs)
    assert all(0 <= r.x <= p.width and 0 <= r.y <= p.height
               for p in doc.pages for r in body_runs(p))


def test_sample_is_read_completely() -> None:
    _check_typst_pdf(sample_main())
    doc = read_pdf(render_full(json.dumps(sample_main())).pdf)
    page = doc.pages[0]
    name = next(r for r in page.runs if r.text == "ALEX EXAMPLE")
    assert abs(name.size - 17.6) < 0.01, name  # 11 pt × name_scale 1.6
    assert 200 < name.x < 260 and 35 < name.y < 45, name  # centred, near the top
    assert abs(name.width - 144.7) < 1.0, name.width  # Liberation Sans Bold + tracking
    uris = [link.uri for link in page.links]
    assert "mailto:alex@example.com" in uris and "https://github.com/example" in uris, uris
    email = next(r for r in page.runs if r.text == "alex@example.com")
    link = next(lk for lk in page.links if lk.uri.startswith("mailto:"))
    left, top, right, bottom = link.rect
    assert left - 1 <= email.x <= right and top <= email.y <= bottom + 2, (email, link)
    assert any(f.artifact for f in page.fills), "heading rules are layout artifacts"


def test_fixtures_are_read_completely() -> None:
    for size in ("typical", "large"):
        main = build_fixture(_tmp / f"{size}.db", size).doc["main"]
        _check_typst_pdf(main)


# ── operators ────────────────────────────────────────────────────────────


def test_text_operators_and_positions() -> None:
    content = (b"BT /F1 10 Tf 20 150 Td (Hello) Tj 0 -20 Td [(Wor) -500 (ld)] TJ ET\n"
               b"BT /F1 10 Tf 2 Tc 20 100 Td (ab) Tj ET\n"
               b"BT /F1 10 Tf 0 Tc 50 Tz 20 80 Td (ab) Tj ET")  # Tc persists: reset
    hello, world, spaced, squeezed = runs_of(build_pdf(content))
    assert (hello.text, hello.x, hello.y, hello.size) == ("Hello", 20, 50, 10), hello
    assert abs(hello.width - 25.0) < 1e-6, hello.width  # 5 glyphs × 500/1000 × 10
    assert world.text == "World" and world.y == 70 and abs(world.width - 30.0) < 1e-6
    assert abs(spaced.width - 14.0) < 1e-6, spaced.width  # (5 + 2) × 2
    assert abs(squeezed.width - 5.0) < 1e-6, squeezed.width  # 10 × 50 %


def test_matrices_rotation_and_scale() -> None:
    content = (b"q 2 0 0 2 0 0 cm BT /F1 5 Tf 10 10 Td (Big) Tj ET Q\n"
               b"BT /F1 10 Tf 0 1 -1 0 100 50 Tm (Up) Tj ET")
    big, up = runs_of(build_pdf(content))
    assert big.size == 10 and big.x == 20 and big.y == 180, big
    assert round(up.angle) == 90 and up.x == 100 and up.y == 150, up


def test_colours_render_mode_and_marked_content() -> None:
    content = (b"BT /F1 10 Tf 1 1 1 rg 10 150 Td (White) Tj ET\n"
               b"BT /F1 10 Tf 0 0 0 1 k 3 Tr 10 130 Td (Gone) Tj ET\n"
               b"/Artifact <</Type/Pagination>> BDC BT /F1 10 Tf 10 10 Td (Page 1) Tj ET EMC\n"
               b"/Span <</MCID 7>> BDC BT /F1 10 Tf 0.5 g 10 110 Td (Grey) Tj ET EMC")
    white, gone, page_no, grey = runs_of(build_pdf(content))
    assert white.color == (1.0, 1.0, 1.0) and white.render_mode == 0
    assert gone.color == (0.0, 0.0, 0.0) and gone.render_mode == 3
    assert page_no.artifact and page_no.artifact_type == "Pagination"
    assert grey.color == (0.5, 0.5, 0.5) and grey.mcid == 7 and not grey.artifact


def test_fills_strokes_and_background() -> None:
    content = (b"0.1 0.1 0.2 rg 0 100 300 50 re f\n"
               b"0 0 0 RG 0 90 m 300 90 l S\n"
               b"BT /F1 10 Tf 1 1 1 rg 10 120 Td (On dark) Tj ET")
    page = read_pdf(build_pdf(content)).pages[0]
    assert len(page.fills) == 1 and page.fills[0].rect == (0, 50, 300, 100), page.fills
    assert len(page.strokes) == 1
    run = page.runs[0]
    assert page.background(run.x + 2, run.y - 3, run.order) == (0.1, 0.1, 0.2)
    assert page.background(5, 190, run.order) == (1.0, 1.0, 1.0)


def test_glyph_like_fills() -> None:
    """Filled paths shaped like letters (curved, with holes, or many curves)
    are told apart from boxes, rules, circles and polygons."""
    ring = (b"10 10 m 10 20 15 25 20 25 c 25 25 30 20 30 10 c 30 0 25 -5 20 -5 c "
            b"15 -5 10 0 10 10 c h 15 10 m 15 15 18 18 20 18 c 22 18 25 15 25 10 c "
            b"25 5 22 2 20 2 c 18 2 15 5 15 10 c h f*")
    s_shape = b"40 0 m " + b" ".join(b"%d %d %d %d %d %d c" % (40 + i, i, 41 + i, i + 1, 42 + i, i)
                                     for i in range(10)) + b" h f"
    circle = (b"100 10 m 100 15 104 20 110 20 c 116 20 120 15 120 10 c "
              b"120 5 116 0 110 0 c 104 0 100 5 100 10 c h f")
    content = (ring + b"\n" + s_shape + b"\n" + circle + b"\n"
               b"0 100 300 50 re f\n0 90 m 300 90 l 300 91 l 0 91 l h f\n"
               b"0 0 m 10 0 l 5 8 l h 20 0 m 30 0 l 25 8 l h f")
    fills = read_pdf(build_pdf(content)).pages[0].fills
    assert [f.glyph_like for f in fills] == [True, True, False, False, False, False], fills


def test_strings_escapes_and_inline_image() -> None:
    content = (b"BT /F1 10 Tf 10 150 Td (a\\(b\\)c \\101\\102 (nested) \\\\) Tj ET\n"
               b"BI /W 2 /H 2 /BPC 8 /CS /G ID \x00\xff\x10EI\x00 EI\n"
               b"BT /F1 10 Tf 10 130 Td <48 69> Tj ET")
    first, hex_run = runs_of(build_pdf(content))
    assert first.text == "a(b)c AB (nested) \\", first.text
    assert hex_run.text == "Hi", hex_run.text


def test_form_xobjects_images_and_links() -> None:
    form = b"BT /F1 10 Tf 0 0 Td (In form) Tj ET"
    extra = {
        7: b"<</Type/XObject/Subtype/Form/BBox[0 0 100 100]/Matrix[1 0 0 1 50 60]"
           b"/Resources<</Font<</F1 4 0 R>>>>/Length " + str(len(form)).encode() +
           b">>\nstream\n" + form + b"\nendstream",
        8: b"<</Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8"
           b"/ColorSpace/DeviceGray/Length 1>>\nstream\n\x00\nendstream",
        9: b"<</Type/Annot/Subtype/Link/Rect[10 10 60 30]/A<</S/URI/URI(https://x.example)>>>>",
    }
    resources = b"<</Font<</F1 4 0 R>>/XObject<</Fm 7 0 R/Im 8 0 R>>>>"
    content = b"q /Fm Do Q q 20 0 0 10 200 100 cm /Im Do Q"
    pdf = build_pdf(content, extra=extra, resources=resources)
    pdf = pdf.replace(b"/Contents 5 0 R", b"/Contents 5 0 R/Annots[9 0 R]")
    pdf = _fix_xref(pdf)
    page = read_pdf(pdf).pages[0]
    assert [(r.text, r.x, r.y) for r in page.runs] == [("In form", 50, 140)], page.runs
    assert page.images[0].rect == (200, 90, 220, 100), page.images
    assert page.links[0].uri == "https://x.example" and page.links[0].rect == (10, 170, 60, 190)


def test_type3_and_unmapped_fonts() -> None:
    extra = {7: b"<</Type/Font/Subtype/Type3/FontMatrix[0.001 0 0 0.001 0 0]"
                b"/FirstChar 65/Widths[500]/CharProcs<<>>/Encoding<</Differences[65/a]>>>>"}
    resources = b"<</Font<</F1 4 0 R/T3 7 0 R>>>>"
    doc = read_pdf(build_pdf(b"BT /T3 10 Tf 10 10 Td (A) Tj ET", extra=extra,
                             resources=resources))
    run = doc.pages[0].runs[0]
    assert run.text == "" and run.unmapped == 1, run
    assert {f.subtype for f in doc.fonts} == {"Type3"}


def test_text_strings() -> None:
    assert text_string(b"\xfe\xff\x00A\x00\xe9") == "Aé"
    assert text_string(b"Caf\xe9") == "Café"
    assert text_string(None) == ""


# ── damaged input ────────────────────────────────────────────────────────


def _fix_xref(pdf: bytes) -> bytes:
    """Recompute the xref of a build_pdf() result after a byte edit."""
    import re
    head = pdf[:pdf.index(b"xref\n")]
    offsets = {int(m.group(1)): m.start() for m in re.finditer(rb"(?m)^(\d+) 0 obj", head)}
    size = max(offsets) + 1
    out = bytearray(head)
    xref = len(out)
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for num in range(1, size):
        out += f"{offsets.get(num, 0):010d} 00000 {'n' if num in offsets else 'f'} \n".encode()
    out += f"trailer\n<</Size {size}/Root 1 0 R/Info 6 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_not_a_pdf() -> None:
    for data in (b"", b"hello", b"<html></html>", b"\x00" * 100):
        try:
            read_pdf(data)
        except PdfReadError:
            continue
        raise AssertionError(f"read {data[:10]!r}")


def test_broken_xref_falls_back_to_scanning() -> None:
    pdf = build_pdf(b"BT /F1 10 Tf 10 10 Td (Still here) Tj ET")
    broken = pdf.replace(b"startxref\n", b"startxref\n9")
    doc = read_pdf(broken)
    assert [r.text for r in doc.pages[0].runs] == ["Still here"]
    assert any(u.startswith("xref") for u in doc.unsupported), doc.unsupported


def test_unsupported_filter_is_reported_not_raised() -> None:
    pdf = build_pdf(b"BT /F1 10 Tf 10 10 Td (x) Tj ET", compress=False)
    pdf = _fix_xref(pdf.replace(b"/Length", b"/Filter/LZWDecode/Length"))
    doc = read_pdf(pdf)
    assert doc.pages[0].runs == () and not doc.supports("content"), doc.unsupported


def test_damaged_and_random_input_never_raises_otherwise() -> None:
    sample = render_full(json.dumps(sample_main())).pdf
    rng = random.Random(7)
    cases = [sample[:n] for n in (10, 100, 1000, len(sample) // 2, len(sample) - 50)]
    for _ in range(40):
        data = bytearray(sample)
        for _ in range(rng.randint(1, 30)):
            data[rng.randrange(len(data))] = rng.randrange(256)
        cases.append(bytes(data))
    cases += [b"%PDF-1.7\n" + bytes(rng.randrange(256) for _ in range(2000)) for _ in range(10)]
    for data in cases:
        try:
            read_pdf(data)
        except PdfReadError:
            pass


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
