"""
ats/facts.py
What the rules look at: facts about the rendered PDF and its Typst compile,
plus the document they came from. Also the text normalization every text
comparison uses, and the list of strings an ATS must be able to read.

Qt-free, no I/O. PdfFacts come from pdf/extract.py, TypstFacts from
pdf/typst_engine.py; rules never see the database or the file system.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import Any, Literal

from ats.model import Location
from ats.truth import Truth, truth_from

# ── text normalization ───────────────────────────────────────────────────

_FOLD = str.maketrans({
    "’": "'", "‘": "'", "‚": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "″": '"',
    "–": "-", "—": "-", "‒": "-", "−": "-",
    # PDFium marks a hyphen that ends a line ("on-" + newline + "call") as
    # U+FFFE and drops the line break: it is the source's own hyphen.
    "￾": "-",
})
_DROP = dict.fromkeys(map(ord, "­​‌‍⁠﻿"))
_SPACE = re.compile(r"\s+")


def normalize(text: str) -> str:
    """The comparable form of a text: NFKC (folds ligatures), quotes and
    dashes folded, soft hyphens / zero-width characters removed, whitespace
    collapsed (PDFium's \\r\\n included), case folded (templates may upper-case)."""
    text = unicodedata.normalize("NFKC", text).translate(_FOLD).translate(_DROP)
    return _SPACE.sub(" ", text).strip().casefold()


# ── facts ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PdfFacts:
    """The PDF as an ATS reads it (pdf/extract.py)."""

    pages: tuple[str, ...]  # raw text per page, as PDFium extracts it
    page_size_pt: tuple[float, float] | None = None


@dataclass(frozen=True)
class SectionMark:
    """Where the compiler placed a section's start (the built-in template's
    ats-mark, theme.typ): 1-based page, points from the page's top-left."""

    kind: str
    page: int
    x: float
    y: float


@dataclass(frozen=True)
class TypstFacts:
    """What the Typst compile knows (pdf/typst_engine.py)."""

    headings: tuple[str, ...] = ()  # heading bodies flattened to text, document order
    image_count: int = 0
    warnings: tuple[str, ...] = ()  # this compile's warning messages
    sections: tuple[SectionMark, ...] = ()  # section markers, document order (none: unknown)


@dataclass(frozen=True)
class PageRaster:
    """A rendered page's ink (pdf/raster.py, deep tier)."""

    page: int  # 0-based
    ink: int  # ink pixels
    unexplained: int  # ink pixels outside every text / shape / image box
    region: tuple[float, float, float, float] | None  # points: where that ink is


@dataclass(frozen=True)
class Expected:
    """A string the PDF must contain (``required``) or should contain."""

    text: str
    required: bool
    anchor: bool  # used by reading-order
    location: Location
    label: str  # what it is, for messages ("Email", "Bullet point")

    @cached_property
    def norm(self) -> str:
        return normalize(self.text)


@dataclass(frozen=True)
class CheckInput:
    main: dict  # the document's main (locations, raw user text)
    view: dict  # resume/render.py:view_model(main)
    pdf: PdfFacts
    typst: TypstFacts
    scope: Literal["all", "template"] = "all"
    today: date = field(default_factory=date.today)  # date-sanity's "now"
    doc: Any = None  # settled tier: pdf/read.py's PdfDoc (None: not read)
    deep: Any = None  # deep tier: resume/fixtures.py's DeepFacts

    @cached_property
    def truth(self) -> Truth:
        """What a parser should extract (ats/truth.py)."""
        return truth_from(self.view, self.main)

    @cached_property
    def parsed(self) -> Any:
        """What a basic ATS parser reads from the text (ats/simparse.py)."""
        from ats.simparse import parse

        return parse(self.raw_text)

    @cached_property
    def comparison(self) -> Any:
        """``parsed`` against ``truth`` (ats/parsed.py:Comparison)."""
        from ats.parsed import compare

        return compare(self.parsed, self.truth)

    @cached_property
    def raw_text(self) -> str:
        return "\n".join(self.pdf.pages)

    @cached_property
    def text(self) -> str:
        """The normalized text of every page."""
        return normalize(self.raw_text)

    @cached_property
    def lines(self) -> tuple[str, ...]:
        """Normalized non-empty text lines, in extraction order."""
        out = (normalize(line) for line in re.split(r"[\r\n]+", self.raw_text))
        return tuple(line for line in out if line)

    @cached_property
    def expected(self) -> tuple[Expected, ...]:
        return tuple(required_strings(self.view, self.main))

    @cached_property
    def source_chars(self) -> frozenset[str]:
        """Every character of every view string, as typed and normalized."""
        chars: set[str] = set()
        for text in _strings(self.view):
            chars.update(text)
            chars.update(normalize(text))
        return frozenset(chars)


def _strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


# ── required strings ─────────────────────────────────────────────────────

PREFIX_CHARS = 80  # long paragraphs are matched by their start
_Add = Callable[..., None]


def _sections_by_kind(main: dict | None) -> dict[str, dict]:
    """The section each view slice came from (view_model: the last one wins)."""
    out: dict[str, dict] = {}
    for section in (main or {}).get("sections") or []:
        if isinstance(section, dict) and isinstance(section.get("kind"), str):
            out[section["kind"]] = section
    return out


def _pairs(views: object, nodes: object) -> Iterable[tuple[object, dict]]:
    """View entries with their main nodes (the lists are 1:1, in order)."""
    nodes = nodes if isinstance(nodes, list) else []
    for i, view in enumerate(views if isinstance(views, list) else []):
        node = nodes[i] if i < len(nodes) and isinstance(nodes[i], dict) else {}
        yield view, node


def _get(view: object, key: str) -> object:
    return view.get(key) if isinstance(view, dict) else None


def _contact(view: dict, section: dict | None, add: _Add) -> None:
    contact = view.get("contact") or {}
    add(contact.get("name"), "Name", True, True, "contact", field="name")
    add(contact.get("email"), "Email", True, False, "contact", field="email")
    add(contact.get("phone"), "Phone", True, False, "contact", field="phone")
    add(contact.get("location"), "Location", False, False, "contact", field="location")
    sites = ((section or {}).get("data") or {}).get("websites")
    for site, node in _pairs(contact.get("websites"), sites):
        add(_get(site, "label"), "Website label", False, False, "contact", node.get("uid"),
            "label")


def _summary(view: dict, section: dict | None, add: _Add) -> None:
    add(view.get("summary"), "Summary", True, True, "summary", field="text",
        limit=PREFIX_CHARS)


def _experience(view: dict, section: dict | None, add: _Add) -> None:
    for job, node in _pairs(view.get("experiences"), (section or {}).get("items")):
        uid = node.get("uid")
        add(_get(job, "position"), "Job title", True, True, "experience", uid, "position_name")
        add(_get(job, "org"), "Employer", True, False, "experience", uid, "organization_name")
        add(_get(job, "start"), "Start date", True, False, "experience", uid, "start_date")
        add(_get(job, "location"), "Job location", False, False, "experience", uid, "location")
        add(_get(job, "org_desc"), "Company description", False, False, "experience", uid,
            "organization_description")
        for bullet, b_node in _pairs(_get(job, "bullets"), node.get("bullets")):
            add(bullet, "Bullet point", True, True, "experience", b_node.get("uid"), "text")


def _education(view: dict, section: dict | None, add: _Add) -> None:
    for edu, node in _pairs(view.get("education"), (section or {}).get("items")):
        uid = node.get("uid")
        add(_get(edu, "degree"), "Degree", True, True, "education", uid, "degree")
        add(_get(edu, "school"), "School", True, False, "education", uid, "school")
        add(_get(edu, "field"), "Field of study", False, False, "education", uid, "field")


def _projects(view: dict, section: dict | None, add: _Add) -> None:
    for project, node in _pairs(view.get("projects"), (section or {}).get("items")):
        uid = node.get("uid")
        add(_get(project, "name"), "Project name", True, True, "projects", uid, "name")
        add(_get(project, "text"), "Project description", False, False, "projects", uid,
            "text", limit=PREFIX_CHARS)


def _languages(view: dict, section: dict | None, add: _Add) -> None:
    for lang, node in _pairs(view.get("languages"), (section or {}).get("items")):
        add(_get(lang, "name"), "Language", True, True, "languages", node.get("uid"), "name")


def _keywords(view: dict, section: dict | None, add: _Add) -> None:
    for i, name in enumerate(view.get("keywords") or []):
        add(name, "Skill", True, i == 0, "keywords", field="name")


_BUILDERS: dict[str, Callable[[dict, dict | None, _Add], None]] = {
    "summary": _summary,
    "experience": _experience,
    "education": _education,
    "projects": _projects,
    "languages": _languages,
    "keywords": _keywords,
}


def required_strings(view: dict, main: dict | None = None) -> list[Expected]:
    """The strings of every enabled section, in print order (contact first,
    then ``view["section_order"]``). Empty strings are skipped. Each carries
    the Location of the ``main`` node it came from."""
    enabled = view.get("sections_enabled") or {}
    sections = _sections_by_kind(main)
    out: list[Expected] = []

    def add(text: object, label: str, required: bool, anchor: bool, kind: str,
            uid: str | None = None, field: str | None = None,
            limit: int | None = None) -> None:
        text = "" if text is None else str(text)
        if limit is not None:
            text = text[:limit]
        if text.strip():
            out.append(Expected(text, required, anchor, Location(kind, uid, field), label))

    if enabled.get("contact"):
        _contact(view, sections.get("contact"), add)
    for kind in dict.fromkeys(view.get("section_order") or []):
        if kind in _BUILDERS and enabled.get(kind):
            _BUILDERS[kind](view, sections.get(kind), add)
    return out
