"""
pdf/typst_engine.py
Typst PDF engine — the app's only PDF renderer.

  style_view  — a resume document's style → the view model's style (font stack)
  render_pdf  — view model → PDF bytes via templates/typst/default.typ

The rest of the view model comes from the section registry
(resume/render.py:view_model, resume/sections/*.to_view).

Data is handed to Typst as one JSON string through sys.inputs, so user text is
never parsed as Typst markup (no escaping layer to get wrong).

One typst.Compiler is reused across renders (warm font book + incremental
compilation). Its compile releases the GIL, so a render on a worker thread
does not stall the UI thread. Calls are serialized with a lock.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from functools import cache
from pathlib import Path

import typst

TYPST_TEMPLATE = Path(__file__).parent.parent / "templates" / "typst" / "default.typ"

# Generic serif fallbacks after the user's font (and its fontconfig substitute).
SERIF_FALLBACKS = ["Liberation Serif", "DejaVu Serif", "Noto Serif", "Libertinus Serif"]

_lock = threading.Lock()
_compiler: typst.Compiler | None = None
_installed_families: set[str] | None = None
_reported_warnings: set[str] = set()


def _font_stack(user_font: str) -> list[str]:
    """User font first, then fallbacks that are actually installed (Typst
    warns for every missing family in the list, so prune them).

    If the user font is missing, fontconfig's substitute comes next — the same
    face the rest of the desktop (and the former WeasyPrint renderer) uses for
    that name on Linux, rather than Typst's bundled serif.
    """
    global _installed_families
    if _installed_families is None:
        _installed_families = {f.lower() for f in typst.Fonts().families()}
    candidates = SERIF_FALLBACKS
    if user_font.lower() not in _installed_families:
        substitute = _fontconfig_substitute(user_font)
        if substitute:
            candidates = [substitute] + candidates
    stack = [user_font]
    for family in candidates:
        if family.lower() in _installed_families and family.lower() not in map(str.lower, stack):
            stack.append(family)
    return stack


@cache
def _fontconfig_substitute(family: str) -> str | None:
    """fontconfig's best match for ``family`` (None without fc-match)."""
    fc_match = shutil.which("fc-match")
    if not fc_match:
        return None
    try:
        out = subprocess.run([fc_match, "-f", "%{family[0]}", family],
                             capture_output=True, text=True, timeout=2, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _s(value) -> str:
    return "" if value is None else str(value)


# The Templates view's ranges. Values outside them (an old or hand-edited
# document) are clamped, so the PDF never gets a negative or page-wide margin.
FONT_SIZE_RANGE = (6.0, 24.0)
MARGIN_RANGE = (0.0, 60.0)
DEFAULT_FONT_SIZE = 11.0
DEFAULT_MARGIN = 8.0


def _number(value: object, default: float, lo: float, hi: float,
            positive: bool = False) -> float:
    """``value`` clamped to [lo, hi]; the default when unset, not a number, or
    (``positive``) zero or less."""
    if isinstance(value, bool):
        value = None
    try:
        number = float(value) if value is not None else default
    except (TypeError, ValueError):
        number = default
    if number != number or (positive and number <= 0):  # NaN, or an unset size
        number = default
    return min(max(number, lo), hi)


def style_view(style: dict) -> dict:
    """A document's style (template settings) -> the view model's ``style``."""
    font = _s(style.get("font_family")) or "Arial"
    return {
        "fonts": _font_stack(font),
        "font_size": _number(style.get("font_size"), DEFAULT_FONT_SIZE, *FONT_SIZE_RANGE,
                             positive=True),
        **{k: _number(style.get(k), DEFAULT_MARGIN, *MARGIN_RANGE) for k in
           ("margin_top", "margin_bottom", "margin_left", "margin_right")},
    }


def _get_compiler() -> typst.Compiler:
    global _compiler
    if _compiler is None:
        _compiler = typst.Compiler(TYPST_TEMPLATE, root=TYPST_TEMPLATE.parent)
    return _compiler


def render_pdf(data: dict) -> bytes:
    """Compile the resume. Blocking; safe from any thread (GIL released)."""
    payload = json.dumps(data, ensure_ascii=False)
    with _lock:
        pdf, warnings = _get_compiler().compile_with_warnings(
            format="pdf", sys_inputs={"data": payload}
        )
    _report(warnings)
    return pdf


def _report(warnings: list) -> None:
    """Print each distinct warning once (e.g. a font family not installed)."""
    for w in warnings:
        msg = getattr(w, "message", str(w))
        if msg not in _reported_warnings:
            _reported_warnings.add(msg)
            print(f"[PDF] Typst warning: {msg}", file=sys.stderr)


def font_warnings() -> list[str]:
    """Distinct warnings seen so far (used by the correctness suite)."""
    return sorted(_reported_warnings)
