"""
ats/rules/structure.py
Rules over the PDF's internals as a second extractor reads them
(CheckInput.doc, pdf/read.py): content-stream order, hidden text, font
mappings, link targets, metadata and the tag structure. Settled tier, scope
``template``. Each rule skips when the reader could not read what it needs.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ats.facts import CheckInput, normalize
from ats.headings import kind_for
from ats.model import Location
from ats.rules._base import Issue, quote, rule
from ats.rules._pdf import body_runs, contrast, doc_for, ordered_anchors, stream_text
from ats.rules.parse import extractable

HIDDEN_CONTRAST = 1.25  # text this close to its background is invisible
MIN_VISIBLE_PT = 1.0
INVISIBLE_MODES = frozenset({3, 7})
_URL_LIKE = re.compile(r"^(?:https?://|www\.)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?$", re.I)


@rule("stream-order", "template", "warn", "Text is stored in resume order", tier="settled")
def stream_order(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content", "fonts")
    if doc is None or not extractable(inp):
        return
    if next(ordered_anchors(inp, inp.text), None) is not None:
        return  # reading-order already reports the order an ATS sees
    text = normalize(stream_text(r for p in doc.pages for r in body_runs(p)))
    for expected, previous in ordered_anchors(inp, text):
        after = f" (after '{quote(previous.text)}')" if previous else ""
        yield Issue(
            "Text stored out of order",
            f"In the PDF's content stream, '{quote(expected.text)}' comes out of "
            f"order{after}.",
            "Some ATS extractors read text in the order the PDF stores it, not as "
            "it looks on the page. The template draws content out of order (placed "
            "or floating elements): build the page top to bottom without place().",
            expected.location,
        )


@rule("hidden-text", "template", "warn", "No hidden text", tier="settled")
def hidden_text(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    hidden: list[tuple[str, str]] = []
    for page in doc.pages:
        for run in body_runs(page):
            why = _why_hidden(page, run)
            if why:
                hidden.append((run.text, why))
    if hidden:
        text, why = hidden[0]
        more = f" (and {len(hidden) - 1} more)" if len(hidden) > 1 else ""
        yield Issue(
            "Hidden text",
            f"'{quote(text)}' is in the PDF but can't be seen: {why}{more}.",
            "ATSs read hidden text, and recruiters' tools flag it as keyword "
            "stuffing. Remove it, or make it visible.",
        )


def _why_hidden(page, run) -> str | None:
    if run.render_mode in INVISIBLE_MODES:
        return "it is drawn invisible"
    if run.size < MIN_VISIBLE_PT:
        return f"its size is {run.size:.1f} pt"
    if run.color is not None and all(
            (bg := page.background(x, y, run.order)) is not None and
            contrast(run.color, bg) < HIDDEN_CONTRAST for x, y in _glyph_points(run)):
        return "its colour matches the background"
    return None


def _glyph_points(run) -> list[tuple[float, float]]:
    """Points inside the run's glyphs: a rule line or a thin box crossing the
    text doesn't hide it, so all of them must match."""
    xs = (run.x + min(run.width, run.size) / 2, run.x + run.width / 2,
          run.x + max(run.width - run.size / 2, 0.0))
    ys = (run.y - run.size * 0.15, run.y - run.size * 0.35, run.y - run.size * 0.6)
    return [(x, y) for x in xs for y in ys]


@rule("font-unicode", "template", "warn", "Fonts map back to text", tier="settled")
def font_unicode(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content", "fonts")
    if doc is None:
        return
    used = {r.font for p in doc.pages for r in body_runs(p)} | \
        {r.font for p in doc.pages for r in p.runs if not r.artifact and r.unmapped}
    fonts = {f.name: f for f in doc.fonts}
    bad = sorted(name for name in used if name in fonts and (
        fonts[name].subtype == "Type3" or
        (not fonts[name].has_tounicode and fonts[name].subtype == "Type0")))
    unmapped = sum(r.unmapped for p in doc.pages for r in p.runs if not r.artifact)
    if bad or unmapped:
        what = (f"the font{'s' if len(bad) > 1 else ''} {', '.join(bad[:3])} "
                "has no map from glyphs to text") if bad else \
            f"{unmapped} glyph{'s' if unmapped != 1 else ''} have no text mapping"
        yield Issue(
            "Text without a Unicode map",
            f"In the PDF, {what}.",
            "Extractors that don't guess (many ATSs) read such text as nothing or "
            "as garbage. Use a standard TrueType / OpenType font.",
        )


def _url_key(url: str) -> str:
    url = url.strip().lower()
    url = re.sub(r"^[a-z]+://", "", url)
    url = re.sub(r"^www\.", "", url)
    return url.rstrip("/")


@rule("link-targets", "template", "warn", "Links go where their text says", tier="settled")
def link_targets(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    email = normalize(str((inp.view.get("contact") or {}).get("email") or ""))
    for page in doc.pages:
        for link in page.links:
            uri = link.uri.strip()
            if uri.lower().startswith("mailto:"):
                target = normalize(uri[7:].split("?")[0])
                if email and target != email and email in _text_in(page, link.rect):
                    yield _link_issue(email, uri)
                continue
            shown = _text_in(page, link.rect).strip()
            if _URL_LIKE.match(shown) and _url_key(shown) != _url_key(uri) and \
                    not _url_key(uri).startswith(_url_key(shown).rstrip(".…")):
                yield _link_issue(shown, uri)


def _text_in(page, rect: tuple[float, float, float, float]) -> str:
    left, top, right, bottom = rect
    out = []
    for run in page.runs:
        cx, cy = run.x + run.width / 2, run.y - run.size / 3
        if left - 1 <= cx <= right + 1 and top - 1 <= cy <= bottom + 1:
            out.append(run.text)
    return normalize("".join(out))


def _link_issue(shown: str, uri: str) -> Issue:
    return Issue(
        "Link target differs from its text",
        f"The text '{quote(shown)}' links to '{quote(uri)}'.",
        "ATSs that read link targets take the target as the contact detail or "
        "website. Make each link point to the address it shows.",
        Location("contact"),
    )


@rule("pdf-metadata", "template", "warn", "The PDF has a title and language", tier="settled")
def pdf_metadata(inp: CheckInput) -> Iterator[Issue]:
    doc = inp.doc
    if doc is None:
        return
    title = (doc.info.get("Title") or "").strip()
    if not title or title.lower().endswith((".pdf", ".typ")) or \
            title.lower() in ("untitled", "document"):
        yield Issue(
            "No document title",
            "The PDF has no meaningful title." if not title else
            f"The PDF's title is '{quote(title)}'.",
            "Some ATSs and recruiters' viewers show the PDF title. Set it to your "
            "name: #set document(title: …) in the template.",
        )
    if doc.tagged and not doc.lang:
        yield Issue(
            "No document language",
            "The PDF doesn't declare its language.",
            "Parsers use the language for dates, names and hyphenation. Set it in "
            "the template: #set text(lang: \"en\").",
        )


@rule("structure-tags", "template", "warn", "Tagged headings match the sections",
      tier="settled")
def structure_tags(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "structure")
    if doc is None or not doc.tagged or not inp.typst.headings:
        return
    tagged = [n.text for n in doc.structure if re.fullmatch(r"H\d?", n.type)]
    kinds = [k for k in (kind_for(t) for t in tagged) if k]
    printed = [k for k in (kind_for(h) for h in inp.typst.headings) if k]
    if not kinds and printed:
        yield Issue(
            "Headings not tagged",
            "The PDF's tag structure has no section headings.",
            "Tag-aware parsers find sections by their heading tags. Make section "
            "titles real headings (heading()).",
        )
    elif kinds != printed:
        yield Issue(
            "Tagged headings out of order",
            "The PDF's tagged headings don't match the printed sections "
            f"({', '.join(kinds) or 'none'} vs {', '.join(printed)}).",
            "Tag-aware parsers follow the tag structure. Keep one heading per "
            "section, in reading order.",
        )


RULES = [stream_order, hidden_text, font_unicode, link_targets, pdf_metadata, structure_tags]
