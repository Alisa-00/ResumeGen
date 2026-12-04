"""
pdf/typst_engine.py
Typst PDF engine — the app's only PDF renderer.

  context_to_typst_data — build_context() output → JSON-safe view model
  render_pdf            — view model → PDF bytes via templates/typst/default.typ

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

from templates.templates import format_date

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


def _dates(item: dict, fmt: str) -> dict:
    return {
        "start": format_date(item.get("start_date"), fmt),
        "end": format_date(item.get("end_date"), fmt),
        "ongoing": bool(item.get("is_ongoing")),
    }


def context_to_typst_data(ctx: dict) -> dict:
    """Reduce a build_context() dict to exactly what default.typ reads."""
    fmt = ctx.get("date_format") or "YYYY"
    contact = ctx.get("contact") or {}
    font = _s(ctx.get("font_family")) or "Arial"
    return {
        "style": {
            "fonts": _font_stack(font),
            "font_size": float(ctx.get("font_size") or 11.0),
            **{k: float(ctx.get(k) or 0.0) for k in
               ("margin_top", "margin_bottom", "margin_left", "margin_right")},
        },
        "section_order": list(ctx.get("section_order") or []),
        "sections_enabled": {k: bool(v) for k, v in
                             (ctx.get("sections_enabled") or {}).items()},
        "contact": {
            "name": _s(contact.get("name")),
            "email": _s(contact.get("email")),
            "phone": _s(contact.get("phone")),
            "location": _s(contact.get("location")),
            "websites": [{"label": _s(w.get("label")), "url": _s(w.get("url"))}
                         for w in contact.get("websites") or []],
        },
        "summary": _s((ctx.get("summary") or {}).get("text")),
        "experiences": [
            {
                "position": _s(j.get("position_name")),
                "org": _s(j.get("organization_name")),
                "org_url": _s(j.get("organization_website")),
                "org_desc": _s(j.get("organization_description")),
                "location": _s(j.get("location")),
                "bullets": [_s(b.get("text")) for b in j.get("bullet_points") or []],
                **_dates(j, fmt),
            }
            for j in ctx.get("experiences") or []
        ],
        "education": [
            {
                "degree": _s(e.get("degree")),
                "field": _s(e.get("field")),
                "school": _s(e.get("school")),
                "school_url": _s(e.get("school_url")),
            }
            for e in ctx.get("education") or []
        ],
        "languages": [
            {"name": _s(l.get("name")), "level": _s(l.get("proficiency_level"))}
            for l in ctx.get("languages") or []
        ],
        "projects": [
            {
                "name": _s(p.get("name")),
                "link": _s(p.get("link")),
                "text": _s(p.get("text")),
                **_dates(p, fmt),
            }
            for p in ctx.get("projects") or []
        ],
        "keywords": [_s(k.get("name")) for k in ctx.get("keywords") or []],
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
