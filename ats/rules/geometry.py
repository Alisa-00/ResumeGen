"""
ats/rules/geometry.py
Rules over where text sits on the page (CheckInput.doc, pdf/read.py runs):
page header / footer, outside the page, columns, rotation, tiny text and
overprinted text. Settled tier, scope ``template``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ats.facts import CheckInput, normalize
from ats.model import Location
from ats.rules._base import Issue, quote, rule
from ats.rules._pdf import KindIndex, body_runs, doc_for, lines, stream_text

PAGE_TOLERANCE_PT = 1.0
MIN_BODY_PT = 6.0  # smaller text is tiny-text's
MIN_READABLE_PT = 1.0  # smaller is hidden-text's
COLUMN_GAP_SIZES = 3.0  # a gap this many font sizes wide separates columns
MIN_COLUMN_LINES = 3
BAND_SIZES = 0.8  # baselines this many font sizes apart share a band of the page
GUTTER_SIZES = 1.0  # the narrowest gutter between columns, in font sizes
SAME_BASELINE_PT = 2.0
ANGLE_TOLERANCE = 1.0  # degrees
OVERLAP_SHARE = 0.5


@rule("header-footer", "template", "warn", "Contact details are in the page body",
      tier="settled")
def header_footer(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    body = normalize(stream_text(r for p in doc.pages for r in body_runs(p)))
    margins = normalize(stream_text(
        r for p in doc.pages for r in p.runs
        if r.artifact and r.artifact_type == "Pagination"))
    contact = inp.view.get("contact") or {}
    for field, label in (("name", "Name"), ("email", "Email"), ("phone", "Phone")):
        value = normalize(str(contact.get(field) or ""))
        if value and value not in body and value in margins:
            yield Issue(
                f"{label} in the page header or footer",
                f"Your {label.lower()} is printed only in the page header or footer.",
                "Many ATSs skip page headers and footers, so the record ends up "
                "without it. Put the contact block at the top of the page body.",
                Location("contact", field=field),
            )


@rule("outside-page", "template", "warn", "All text is on the page", tier="settled")
def outside_page(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    for page in doc.pages:
        for run in body_runs(page):
            left, top, right, bottom = run.box
            t = PAGE_TOLERANCE_PT
            if left < -t or top < -t or right > page.width + t or bottom > page.height + t:
                yield Issue(
                    "Text outside the page",
                    f"'{quote(run.text)}' is (partly) outside page {page.index + 1}.",
                    "Text off the page is cut off when printed but still read by an "
                    "ATS, or dropped by extractors that clip to the page. Keep "
                    "everything inside the margins.",
                )
                return


@rule("columns", "template", "warn", "One column of text", tier="settled")
def columns(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    index = KindIndex(inp)
    split, pairs = set(), set()
    for page in doc.pages:
        segments = _segments(page, index)
        for i, a in enumerate(segments):
            for b in segments[i + 1:]:
                if b.y - a.y > BAND_SIZES * max(a.size, b.size):
                    break  # sorted by y: the rest is further down
                left, right = (a, b) if a.x0 <= b.x0 else (b, a)
                # on one baseline a wide gap is needed (a right-aligned date is
                # no column); on different baselines it can't be one line of text
                sizes = COLUMN_GAP_SIZES if abs(b.y - a.y) <= SAME_BASELINE_PT else GUTTER_SIZES
                if right.x0 - left.x1 >= sizes * max(a.size, b.size) and left.kinds and \
                        right.kinds and not left.kinds & right.kinds:
                    split.add(id(left))
                    pairs.add((min(left.kinds), min(right.kinds)))
    if len(split) >= MIN_COLUMN_LINES:
        shown = ", ".join(f"{a} | {b}" for a, b in sorted(pairs)[:2])
        yield Issue(
            "Text in columns",
            f"{len(split)} lines sit beside text of another section ({shown}).",
            "ATSs that read by position mix columns line by line, so jobs, skills "
            "and dates get interleaved. Use a single column.",
        )


@dataclass(frozen=True)
class _Segment:
    """A piece of a printed line between wide gaps."""

    x0: float
    x1: float
    y: float
    size: float
    kinds: frozenset[str]


def _segments(page: Any, index: KindIndex) -> list[_Segment]:
    """The page's lines cut at gaps of COLUMN_GAP_SIZES, sorted by baseline."""
    out = []
    for line in lines(r for r in body_runs(page) if r.size >= MIN_BODY_PT):
        piece = [line[0]]
        for left, right in zip(line, line[1:], strict=False):
            if right.x - (left.x + left.width) >= COLUMN_GAP_SIZES * max(left.size, right.size):
                out.append(_segment(piece, index))
                piece = []
            piece.append(right)
        out.append(_segment(piece, index))
    return sorted(out, key=lambda s: s.y)


def _segment(runs: list[Any], index: KindIndex) -> _Segment:
    return _Segment(runs[0].x, max(r.x + r.width for r in runs), runs[0].y,
                    max(r.size for r in runs),
                    frozenset().union(*(index.kinds(r.text) for r in runs)))


@rule("rotated-text", "template", "warn", "No rotated text", tier="settled")
def rotated_text(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    rotated = [r for p in doc.pages for r in body_runs(p)
               if abs(((r.angle + 180) % 360) - 180) > ANGLE_TOLERANCE]
    if rotated:
        yield Issue(
            "Rotated text",
            f"'{quote(rotated[0].text)}' is printed at {round(rotated[0].angle)}°"
            + (f" (and {len(rotated) - 1} more)" if len(rotated) > 1 else "") + ".",
            "Many ATSs drop or scramble rotated text. Keep all text horizontal.",
        )


@rule("tiny-text", "template", "warn", "No tiny text", tier="settled")
def tiny_text(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    tiny = [r for p in doc.pages for r in body_runs(p)
            if MIN_READABLE_PT <= r.size < MIN_BODY_PT]
    if tiny:
        yield Issue(
            "Tiny text",
            f"'{quote(tiny[0].text)}' is {tiny[0].size:.1f} pt"
            + (f" (and {len(tiny) - 1} more)" if len(tiny) > 1 else "") + ".",
            "Text under 6 pt is unreadable for people and looks like hidden "
            "keywords to screening tools. Use at least 9 pt.",
        )


def _area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    box = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return _area(box) if box[0] < box[2] and box[1] < box[3] else 0.0


@rule("overlap", "template", "warn", "No text drawn over text", tier="settled")
def overlap(inp: CheckInput) -> Iterator[Issue]:
    doc = doc_for(inp, "content")
    if doc is None:
        return
    for page in doc.pages:
        runs = sorted(body_runs(page), key=lambda r: r.box[1])
        for i, a in enumerate(runs):
            box_a = a.box
            for b in runs[i + 1:]:
                box_b = b.box
                if box_b[1] >= box_a[3]:
                    break  # sorted by top: nothing below can overlap a
                shared = _overlap(box_a, box_b)
                smaller = min(_area(box_a), _area(box_b))
                if smaller > 0 and shared > OVERLAP_SHARE * smaller:
                    yield Issue(
                        "Text drawn over text",
                        f"'{quote(a.text)}' and '{quote(b.text)}' are printed on top of "
                        "each other.",
                        "Overprinted text extracts as a jumble of both. Give each "
                        "piece its own space.",
                    )
                    return


RULES = [header_footer, outside_page, columns, rotated_text, tiny_text, overlap]
