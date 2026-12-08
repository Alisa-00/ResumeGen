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
from collections.abc import Callable
from dataclasses import dataclass, field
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
    # Facts computed by one check tier and reused by the next (pdf/extract.py,
    # pdf/read.py). Written and read by the check workers one after another.
    cache: dict = field(default_factory=dict, compare=False, repr=False)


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
                   today: date | None = None, tier: str = "fast",
                   stale: Callable[[], bool] | None = None) -> Report:
    """The ATS check of a rendered resume for one tier (``scope`` "template":
    template rules only). Reads the PDF with QtPdf (and, from the settled tier
    on, with pdf/read.py); call on a worker thread. The deep tier polls
    ``stale`` at ats/cancel.py checkpoints and raises StaleCheck
    (ats.cancel.Cancelled) within milliseconds once it returns True."""
    import ats

    inp = ats.CheckInput(
        main=rendered.main,
        view=rendered.view,
        pdf=_pdf_facts(rendered),
        typst=rendered.typst,
        scope=scope,  # type: ignore[arg-type]
        today=today or date.today(),
        doc=_pdf_doc(rendered) if tier != "fast" else None,
        deep=_deep_facts(rendered, stale) if tier == "deep" else None,
    )
    return ats.check(inp, tier)  # type: ignore[arg-type]


def checked_page_count(rendered: Rendered) -> int | None:
    """Pages of ``rendered`` as its check read them (None: not checked yet).
    Never extracts: safe on the UI thread."""
    facts = rendered.cache.get("pdf")
    return len(facts.pages) if facts is not None else None


def _pdf_facts(rendered: Rendered):
    if "pdf" not in rendered.cache:
        from pdf.extract import pdf_facts

        rendered.cache["pdf"] = pdf_facts(rendered.pdf)
    return rendered.cache["pdf"]


def _pdf_doc(rendered: Rendered):
    """The PDF as pdf/read.py reads it, or None when it can't."""
    if "doc" not in rendered.cache:
        from pdf.read import PdfReadError, read_pdf

        with trace.span("ats_read"):
            try:
                rendered.cache["doc"] = read_pdf(rendered.pdf)
            except PdfReadError:
                rendered.cache["doc"] = None
    return rendered.cache["doc"]


def _deep_facts(rendered: Rendered, stale: Callable[[], bool] | None):
    from resume.fixtures import deep_facts

    return deep_facts(rendered, _pdf_doc(rendered), stale)
