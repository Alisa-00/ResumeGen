"""
ats/rules/_pdf.py
Helpers for the settled-tier rules that read CheckInput.doc (pdf/read.py's
PdfDoc): visible text runs, lines, the section each run belongs to, colours.
The doc is duck-typed here so ats/ never imports pdf/ (or Qt).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

from ats.facts import CheckInput, normalize

MIN_KIND_CHARS = 4  # shorter run texts are too common to say which section they are in


def doc_for(inp: CheckInput, *needs: str) -> Any | None:
    """The PdfDoc when it was read and none of ``needs`` is unsupported."""
    doc = inp.doc
    if doc is None or not doc.supports(*needs):
        return None
    return doc


def body_runs(page: Any) -> list[Any]:
    """The page's non-artifact runs that show text."""
    return [r for r in page.runs if not r.artifact and r.text.strip()]


def luminance(rgb: tuple[float, float, float]) -> float:
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in (max(0.0, min(1.0, v)) for v in rgb)]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    """WCAG contrast ratio of two RGB colours (1.0 to 21.0)."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def lines(runs: Iterable[Any], tolerance: float = 2.0) -> list[list[Any]]:
    """Runs grouped by baseline (same page), each line sorted left to right."""
    out: list[list[Any]] = []
    for run in sorted(runs, key=lambda r: (r.page, round(r.y, 1), r.x)):
        if out and out[-1][0].page == run.page and abs(out[-1][0].y - run.y) <= tolerance:
            out[-1].append(run)
        else:
            out.append([run])
    for line in out:
        line.sort(key=lambda r: r.x)
    return out


class KindIndex:
    """Which section kinds a piece of printed text comes from: those with an
    expected string that contains it (part of a wrapped bullet) or that it
    contains (one skill of a skills line)."""

    def __init__(self, inp: CheckInput):
        self._by_kind: dict[str, list[str]] = {}
        for expected in inp.expected:
            if (expected.location.field or "").endswith("_date"):
                continue  # "2019" is printed in more than one section
            self._by_kind.setdefault(expected.location.kind, []).append(expected.norm)
        # long paragraphs are expected by their start only (PREFIX_CHARS)
        view = inp.view or {}
        full = [("summary", view.get("summary"))]
        full += [("projects", p.get("text")) for p in view.get("projects") or []
                 if isinstance(p, dict)]
        for kind, text in full:
            if isinstance(text, str) and text.strip():
                self._by_kind.setdefault(kind, []).append(normalize(text))

    def kinds(self, text: str) -> set[str]:
        norm = normalize(text)
        if len(norm) < MIN_KIND_CHARS:
            return set()
        return {kind for kind, texts in self._by_kind.items()
                if any(norm in t or (len(t) >= MIN_KIND_CHARS and t in norm) for t in texts)}


WORD_GAP = 0.15  # of the font size: a wider gap between runs reads as a space


def _needs_space(previous: Any, run: Any, parts: list[str]) -> bool:
    if not parts or parts[-1][-1:].isspace() or parts[-1][-1:] == "\xad" or \
            run.text[:1].isspace():
        return False
    if run.page != previous.page or abs(run.y - previous.y) > 0.5 * max(run.size, 1.0):
        # another line; a line ending in a word's own hyphen ("on-" + "call")
        # continues the word, as PDFium reads it
        return not re.search(r"\w-$", parts[-1])
    return run.x - (previous.x + previous.width) > WORD_GAP * max(run.size, 1.0)


def join_runs(runs: Iterable[Any]) -> str:
    """Runs joined in the given order, as an extractor reads them: a space
    where the next run starts on another line or after a gap."""
    parts: list[str] = []
    previous = None
    for run in runs:
        if previous is not None and _needs_space(previous, run, parts):
            parts.append(" ")
        parts.append(run.text)
        previous = run
    return "".join(parts)


def stream_text(runs: Iterable[Any]) -> str:
    """Runs in content-stream order, as a naive extractor reads them."""
    return join_runs(sorted(runs, key=lambda r: r.order))


def ordered_anchors(inp: CheckInput, text: str) -> Iterator[tuple[Any, Any]]:
    """(expected, previous anchor) for the first anchor read out of order in
    ``text`` (a normalized text), if any."""
    pos, previous = 0, None
    for expected in inp.expected:
        if not expected.anchor or expected.norm not in text:
            continue
        index = text.find(expected.norm, pos)
        if index < 0:
            yield expected, previous
            return
        pos, previous = index + 1, expected
