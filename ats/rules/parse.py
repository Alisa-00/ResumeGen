"""
ats/rules/parse.py
Rules over the text an ATS extracts from the PDF, and the Typst facts.
Scope ``template``: they depend on how the template prints the resume.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

from ats.facts import PREFIX_CHARS, CheckInput, Expected, normalize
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


# ── word damage: hyphenation, glued and split words ─────────────────────

_WORD = re.compile(r"[^\W_]+")
_LINE_HYPHEN = "\ufffe"  # PDFium: a hyphen that ended a line (the break is dropped)
MIN_TOKEN = 3
MAX_WORDS_SHOWN = 3


def _tokens(text: str) -> list[str]:
    return _WORD.findall(normalize(text))


@rule("hyphenation", "template", "warn", "Words are not split across lines")
def hyphenation(inp: CheckInput) -> Iterator[Issue]:
    if _LINE_HYPHEN not in inp.raw_text:
        return
    source = {e.norm for e in inp.expected}
    split: dict[str, Expected] = {}
    for m in re.finditer(r"([^\W_]+)\ufffe([^\W_]+)", inp.raw_text):
        joined, hyphened = normalize(m.group(1) + m.group(2)), normalize(m.group(1) + "-" + m.group(2))
        whole = next((e for e in inp.expected if joined in e.norm and hyphened not in e.norm), None)
        if whole is not None and not any(hyphened in t for t in source):
            split.setdefault(f"{m.group(1)}-{m.group(2)}", whole)
    if split:
        words = list(split)
        shown = ", ".join(f"'{w}'" for w in words[:MAX_WORDS_SHOWN])
        more = f" and {len(words) - MAX_WORDS_SHOWN} more" if len(words) > MAX_WORDS_SHOWN else ""
        yield Issue(
            "Words hyphenated across lines",
            f"The template splits words at line ends ({shown}{more}).",
            "Many ATSs keep the hyphen and the break, so a split keyword no longer "
            "matches a search. Turn hyphenation off (#set text(hyphenate: false)) "
            "or use left-aligned text instead of justified.",
            split[words[0]].location,
        )


def _word_damage(inp: CheckInput) -> Iterator[tuple[str, str, Expected]]:
    """(how, word, expected) for each source word an ATS can't read as a word:
    "glued" to a neighbour, or "split" by a space."""
    damage = _WordDamage(inp.text)
    for expected in inp.expected:
        tokens = _tokens(expected.text)
        if len(expected.text) >= PREFIX_CHARS:
            tokens = tokens[:-1]  # the prefix may end mid-word
        for token in tokens:
            how = damage.how(token)
            if how:
                yield how, token, expected


SUFFIX_CHARS = 24  # word tails indexed for the split check; longer tokens are searched


class _WordDamage:
    """How the extracted text damages a source token, per distinct token.

    A token is word characters only, so it is "glued" only inside one
    extracted word (searched among the distinct words, not the whole text),
    and "split" only when it starts with the tail of an extracted word."""

    def __init__(self, text: str):
        self._text = text
        self._words = set(_WORD.findall(text))
        self._haystack = "\n".join(self._words)
        self._tails = {w[-k:] for w in self._words for k in range(1, min(len(w), SUFFIX_CHARS) + 1)}
        self._squashed: str | None = None
        self._cache: dict[str, str | None] = {}

    def how(self, token: str) -> str | None:
        if len(token) < MIN_TOKEN or token in self._words:
            return None
        if token not in self._cache:
            self._cache[token] = self._how(token)
        return self._cache[token]

    def _how(self, token: str) -> str | None:
        if token in self._haystack:
            return "glued"
        if len(token) <= SUFFIX_CHARS and \
                not any(token[:k] in self._tails for k in range(1, len(token))):
            return None
        if self._squashed is None:
            self._squashed = re.sub(r"\s+", "", self._text)
        return "split" if token in self._squashed else None


@rule("word-boundaries", "template", "warn", "Words are separated")
def word_boundaries(inp: CheckInput) -> Iterator[Issue]:
    if not extractable(inp):
        return
    seen: set[Location] = set()
    for how, token, expected in _word_damage(inp):
        if expected.location in seen:
            continue
        seen.add(expected.location)
        if how == "glued":
            context = next((w for w in _WORD.findall(inp.text) if token in w), token)
            message = (f"'{quote(token)}' is read glued to the next or previous word "
                       f"('{quote(context)}').")
        else:
            message = f"'{quote(token)}' is read split into pieces by spaces."
        yield Issue(
            "Words run together" if how == "glued" else "Words split apart",
            message,
            "The template places text without a space between pieces (or spaces "
            "letters out), so an ATS reads different words. Put a real space "
            "between fields, and avoid letter-spacing and placed text.",
            expected.location,
        )


# ── section placement (compiler probe) ───────────────────────────────────

SAME_LINE_PT = 2.0


@rule("section-order", "template", "warn", "Sections follow each other down the page")
def section_order(inp: CheckInput) -> Iterator[Issue]:
    marks = inp.typst.sections
    if len(marks) < 2:
        return  # a template without markers: nothing known
    by_position = sorted(marks, key=lambda m: (m.page, round(m.y / SAME_LINE_PT), m.x))
    for before, mark in zip(marks, marks[1:], strict=False):
        beside = mark.page == before.page and abs(mark.y - before.y) <= SAME_LINE_PT
        if beside or by_position.index(mark) < by_position.index(before):
            where = "beside" if beside else "above"
            first, second = _section_name(before.kind), _section_name(mark.kind)
            yield Issue(
                "Sections side by side",
                f"{second} starts {where} {first} on the page, although it comes after it.",
                "ATSs that read the page top to bottom, left to right mix the two "
                "sections up. Stack sections in one column, in order.",
                Location(mark.kind),
            )
            return


def _section_name(kind: str) -> str:
    return HEADING_KINDS.get(kind, ("", kind.title()))[1]


RULES = [text_extractable, content_roundtrip, reading_order, glyph_mapping, ligatures,
         standard_headings, headings_tagged, images, hyphenation, word_boundaries,
         section_order]
