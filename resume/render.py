"""
resume/render.py
Resume document ``main`` -> Typst view model -> PDF bytes (+ the ATS check).

render_full / render_main run on the preview worker thread. They take the JSON
the UI thread serialized and never touch the database. check_rendered runs
after the PDF was delivered (ui/render_loop.py). Qt-free at import time: QtPdf
is imported lazily by check_rendered.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from ats.facts import TypstFacts
from pdf.typst_engine import compile_resume, style_view
from perf import trace
from resume.sections import REGISTRY

if TYPE_CHECKING:
    from ats import Report


@dataclass(frozen=True)
class Rendered:
    pdf: bytes
    view: dict  # view_model(main)
    typst: TypstFacts
    main: dict
    main_json: str = ""  # main as the UI thread serialized it


def _empty_view() -> dict:
    """What the template reads, before any section fills its slice in."""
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
    """The JSON-safe data the template (templates/typst/default/) reads.

    Every known section fills its slice, enabled or not (the template checks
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


def render_full(main_json: str) -> Rendered:
    """Render a serialized ``main`` with its template. Blocking; safe on a
    worker thread."""
    main = json.loads(main_json)
    with trace.span("template_render"):
        view = view_model(main)
    with trace.span("engine"):
        compiled = compile_resume(view, (main.get("style") or {}).get("files"))
    return Rendered(compiled.pdf, view, compiled.typst, main, main_json)


def render_main(main_json: str) -> bytes:
    """Render a serialized ``main`` to PDF bytes."""
    return render_full(main_json).pdf


def check_rendered(rendered: Rendered, scope: str = "all",
                   today: date | None = None) -> Report:
    """The ATS check of a rendered resume (``scope`` "template": template
    rules only). Reads the PDF's text with QtPdf; call on the worker thread."""
    import ats
    from pdf.extract import pdf_facts

    inp = ats.CheckInput(
        main=rendered.main,
        view=rendered.view,
        pdf=pdf_facts(rendered.pdf),
        typst=rendered.typst,
        scope=scope,  # type: ignore[arg-type]
        today=today or date.today(),
    )
    return ats.check(inp)
