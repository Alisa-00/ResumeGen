"""
ats/rules/parse.py
Rules over the text an ATS extracts from the PDF, and the Typst facts.
Scope ``template``: they depend on how the template prints the resume.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator

from ats.facts import CheckInput, normalize
from ats.headings import REQUIRED_HEADINGS, SYNONYMS, kind_for
from ats.model import Location
from ats.rules._base import Issue, codepoint, quote, rule

MIN_TEXT_CHARS = 20  # less normalized text than this = no readable text
MAX_MISSING = 10  # content-roundtrip findings before "+N more"
UNREADABLE_CATEGORIES = frozenset({"Co", "Cs", "Cc"})
LIGATURES = frozenset(chr(c) for c in range(0xFB00, 0xFB07))

# Section kind -> (view key holding its entries, display label)
HEADING_KINDS: dict[str, tuple[str, str]] = {
    "experience": ("experiences", "Experience"),
    "education": ("education", "Education"),
    "keywords": ("keywords", "Skills"),
    "projects": ("projects", "Projects"),
    "languages": ("languages", "Languages"),
}

_MISSING_HINT = (
    "An ATS only knows what it can extract as text. The template doesn't print "
    "this field, or its font's glyphs don't map back to text. Check the field in "
    "the template, or use a standard font."
)
_ORDER_HINT = (
    "Columns, tables, sidebars and absolutely placed text make parsers read "
    "lines in the wrong order, which mixes up jobs, dates and bullets. Use one "
    "column that follows the section order."
)


def extractable(inp: CheckInput) -> bool:
    """False when the PDF has (almost) no readable text: text-extractable
    reports it, and the text comparisons would only add noise."""
    return len(inp.text) >= MIN_TEXT_CHARS


@rule("text-extractable", "template", "fail", "The PDF has readable text")
def text_extractable(inp: CheckInput) -> Iterator[Issue]:
    if not extractable(inp) and inp.expected:
        yield Issue(
            "No readable text",
            "No readable text in the PDF.",
            "The template draws the text as shapes or images, or the font has no "
            "Unicode mapping, so an ATS reads an empty page. Use real text and a "
            "standard font.",
        )


@rule("content-roundtrip", "template", "fail", "All resume text is in the PDF")
def content_roundtrip(inp: CheckInput) -> Iterator[Issue]:
    if not extractable(inp):
        return
    missing = [e for e in inp.expected if e.norm not in inp.text]
    missing.sort(key=lambda e: not e.required)  # list the failing ones first
    for expected in missing[:MAX_MISSING]:
        yield Issue(
            f"{expected.label} not in the PDF text",
            f"'{quote(expected.text)}' is not in the text an ATS reads.",
            _MISSING_HINT,
            expected.location,
            None if expected.required else "warn",
        )
    rest = missing[MAX_MISSING:]
    if rest:
        yield Issue(
            f"+{len(rest)} more missing",
            f"{len(rest)} more resume strings are not in the text an ATS reads.",
            _MISSING_HINT,
            severity="fail" if any(e.required for e in rest) else "warn",
        )


@rule("reading-order", "template", "fail", "Text is read in resume order")
def reading_order(inp: CheckInput) -> Iterator[Issue]:
    if not extractable(inp):
        return
    pos, previous = 0, None
    for expected in inp.expected:
        if not expected.anchor or expected.norm not in inp.text:
            continue  # missing strings are content-roundtrip's
        index = inp.text.find(expected.norm, pos)
        if index < 0:
            after = f" (after '{quote(previous.text)}')" if previous else ""
            yield Issue(
                "Text read out of order",
                f"'{quote(expected.text)}' is read out of order{after}.",
                _ORDER_HINT,
                expected.location,
            )
            return
        pos, previous = index + 1, expected


@rule("glyph-mapping", "template", "fail", "Every character maps to text")
def glyph_mapping(inp: CheckInput) -> Iterator[Issue]:
    bad = sorted({
        c for c in inp.raw_text
        if (c == "�" or (unicodedata.category(c) in UNREADABLE_CATEGORIES
                              and c not in "\t\r\n"))
        and c not in inp.source_chars
    })
    if bad:
        shown = ", ".join(codepoint(c) for c in bad[:5])
        more = f" and {len(bad) - 5} more" if len(bad) > 5 else ""
        yield Issue(
            "Unreadable characters",
            f"The PDF contains characters an ATS can't read ({shown}{more}).",
            "Icon fonts, and fonts without a ToUnicode map, produce glyphs that "
            "extract as garbage. Use plain text and a standard font.",
        )


@rule("ligatures", "template", "warn", "No ligature characters")
def ligatures(inp: CheckInput) -> Iterator[Issue]:
    found = sorted({c for c in inp.raw_text if c in LIGATURES})
    if found:
        yield Issue(
            "Ligatures in the text",
            f"The extracted text contains ligature characters ({', '.join(found)}).",
            "Some parsers keep 'ﬁ' as one character, so 'profile' stops matching a "
            "search. Disable ligatures: #set text(ligatures: false).",
        )


def heading_candidates(inp: CheckInput) -> list[str]:
    """Typst headings; without any, extracted lines that are a standard name."""
    if inp.typst.headings:
        return list(inp.typst.headings)
    return [line for line in inp.lines if kind_for(line)]


def _has_entries(view: dict, kind: str) -> bool:
    key = HEADING_KINDS[kind][0]
    return bool((view.get("sections_enabled") or {}).get(kind)) and bool(view.get(key))


@rule("standard-headings", "template", "fail", "Sections have standard headings")
def standard_headings(inp: CheckInput) -> Iterator[Issue]:
    candidates = heading_candidates(inp)
    found = {kind_for(h) for h in candidates}
    name = normalize(str((inp.view.get("contact") or {}).get("name") or ""))
    unknown = [h for h in candidates if kind_for(h) is None and normalize(h) != name]
    for kind, severity in REQUIRED_HEADINGS.items():
        if kind in found or not _has_entries(inp.view, kind):
            continue
        label = HEADING_KINDS[kind][1]
        seen = ", ".join(f"'{quote(h)}'" for h in unknown[:3]) or "no other section headings"
        yield Issue(
            f"No standard heading for {label}",
            f"No standard heading for {label} (found {seen}).",
            "ATSs split a resume into sections by known heading names; an unknown "
            f"name can drop the whole section. Use one such as "
            f"'{SYNONYMS[kind][0].title()}'.",
            Location(kind),
            severity,  # type: ignore[arg-type]
        )


@rule("headings-tagged", "template", "warn", "Section titles are real headings")
def headings_tagged(inp: CheckInput) -> Iterator[Issue]:
    if not inp.typst.headings and any(kind_for(line) for line in inp.lines):
        yield Issue(
            "Section titles aren't headings",
            "The section titles are plain text, not headings.",
            "Tagged-PDF readers and some parsers find sections by their heading "
            "tags. Wrap section titles in heading().",
        )


@rule("images", "template", "warn", "No images")
def images(inp: CheckInput) -> Iterator[Issue]:
    if inp.typst.image_count > 0:
        count = inp.typst.image_count
        yield Issue(
            "Images in the resume",
            f"The PDF contains {count} image{'s' if count != 1 else ''}.",
            "Text inside images is invisible to an ATS, and photos are discouraged "
            "in many countries. Keep everything as text.",
        )


RULES = [text_extractable, content_roundtrip, reading_order, glyph_mapping, ligatures,
         standard_headings, headings_tagged, images]
