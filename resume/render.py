"""
resume/render.py
Resume document ``main`` -> Typst view model -> PDF bytes.

render_main runs on the preview worker thread. It takes the JSON the UI thread
serialized and never touches the database.
"""

from __future__ import annotations

import json

from pdf.typst_engine import render_pdf, style_view
from perf import trace
from resume.sections import REGISTRY


def _empty_view() -> dict:
    """What default.typ reads, before any section fills its slice in."""
    return {
        "section_order": [],
        "sections_enabled": {},
        "contact": {"name": "", "email": "", "phone": "", "location": "", "websites": []},
        "summary": "",
        "experiences": [],
        "education": [],
        "languages": [],
        "projects": [],
        "keywords": [],
    }


def view_model(main: dict) -> dict:
    """The JSON-safe data templates/typst/default.typ reads.

    Every known section fills its slice, enabled or not (default.typ checks
    the flags); unknown kinds are skipped.
    """
    style = main.get("style") or {}
    view = {"style": style_view(style), **_empty_view()}
    for section in main.get("sections", []):
        kind = REGISTRY.get(section.get("kind"))
        if kind is None:
            continue
        view["section_order"].append(kind.kind)
        view["sections_enabled"][kind.kind] = bool(section.get("enabled"))
        view.update(kind.to_view(section, style))
    return view


def render_main(main_json: str) -> bytes:
    """Render a serialized ``main``. Blocking; safe on a worker thread."""
    with trace.span("template_render"):
        data = view_model(json.loads(main_json))
    with trace.span("engine"):
        return render_pdf(data)
