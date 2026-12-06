"""
resume/fixtures.py
The ATS checker's deep tier (ats/__init__.py): stress the template with
variants of the resume, and look at the rendered pages.

  - Variants: copies of ``main`` that a template should survive (wrapping
    titles, many pages, accented names, a minimal resume, long URLs, an extra
    bullet, swapped sections, a synonym heading). Each is rendered with the
    same style and template and checked (fast + settled tiers, template
    scope). A template finding that the variant has and the resume hasn't, or
    a broken relation (swapped sections must read swapped, a synonym heading
    must still be found), is a robustness problem of the template.
  - Rasters: pdf/raster.py on the rendered resume.

Runs on a check worker after the settled tier, once typing has paused
(ui/render_loop.py): it renders and checks about eight PDFs (~0.2 s for a
one-page resume, ~0.7 s for a four-page one; ui/render_loop.py runs it only
up to DEEP_MAX_PAGES). ``stale`` is polled at ats/cancel.py checkpoints, so
an edit stops it within a few milliseconds. No database, no network.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass

from ats.cancel import Cancelled, cancel_when, checkpoint
from ats.headings import REQUIRED_HEADINGS
from ats.rules.deep import RASTER_NEEDS


StaleCheck = Cancelled  # the resume changed while the deep tier ran


@dataclass(frozen=True)
class VariantResult:
    name: str
    title: str  # "long job titles"
    new_findings: tuple[tuple[str, str], ...]  # (rule id, finding title) the original hasn't
    broken: str | None = None  # a broken relation, described
    error: str | None = None  # the variant failed to render


@dataclass(frozen=True)
class DeepFacts:
    variants: tuple[VariantResult, ...]
    rasters: tuple  # pdf/raster.py PageRaster per page


# ── variants ─────────────────────────────────────────────────────────────


def _section(main: dict, kind: str) -> dict | None:
    return next((s for s in main.get("sections") or [] if s.get("kind") == kind), None)


def _items(main: dict, kind: str) -> list[dict]:
    section = _section(main, kind)
    return (section or {}).get("items") or [] if section and section.get("enabled") else []


def _long_titles(main: dict) -> None:
    for job in _items(main, "experience"):
        job["position_name"] = (job.get("position_name") or "Engineer") + \
            " and Principal Platform Reliability Architect for Distributed Systems"
        job["organization_name"] = (job.get("organization_name") or "Company") + \
            " International Holdings Group"


def _many_pages(main: dict) -> None:
    section = _section(main, "experience")
    if section and section.get("items"):
        jobs = section["items"]
        section["items"] = [copy.deepcopy(j) for _ in range(4) for j in jobs][:16]


def _accents(main: dict) -> None:
    contact = _section(main, "contact")
    if contact and isinstance(contact.get("data"), dict):
        contact["data"]["name"] = "Zoë Ångström-Núñez"
    for job in _items(main, "experience")[:1]:
        job["organization_name"] = "Société Générale Øresund"


def _minimal(main: dict) -> None:
    for section in main.get("sections") or []:
        if section.get("kind") not in ("contact", "experience"):
            section["enabled"] = False
    section = _section(main, "experience")
    if section and section.get("items"):
        job = section["items"][0]
        job["bullets"] = (job.get("bullets") or [])[:1]
        section["items"] = [job]


def _long_urls(main: dict) -> None:
    contact = _section(main, "contact")
    if contact and isinstance(contact.get("data"), dict):
        for site in contact["data"].get("websites") or []:
            site["url"] = "https://www.example.com/portfolio/selected-projects/2024/" \
                          "distributed-systems-and-developer-tooling"


def _extra_bullet(main: dict) -> None:
    for job in _items(main, "experience")[:1]:
        job.setdefault("bullets", []).append(
            {"uid": "deep-check-bullet", "origin_id": None,
             "text": "Wrote the runbooks the support team uses for every incident review."})


def _swap_sections(main: dict) -> None:
    sections = main.get("sections") or []
    movable = [i for i, s in enumerate(sections)
               if s.get("enabled") and s.get("kind") in REQUIRED_HEADINGS]
    if len(movable) >= 2:
        a, b = movable[0], movable[1]
        sections[a], sections[b] = sections[b], sections[a]


def _synonym_heading(main: dict) -> None:
    style = main.setdefault("style", {})
    layout = dict(style.get("layout") or {})
    labels = dict(layout.get("heading_labels") or {})
    labels["experience"] = "Work History"
    layout["heading_labels"] = labels
    style["layout"] = layout


@dataclass(frozen=True)
class Variant:
    name: str
    title: str
    build: Callable[[dict], None]
    relation: str | None = None  # "sections" / "headings": also check this relation


VARIANTS: tuple[Variant, ...] = (
    Variant("long-titles", "long job titles and employers", _long_titles),
    Variant("many-pages", "many jobs (several pages)", _many_pages),
    Variant("accents", "accented names", _accents),
    Variant("minimal", "a minimal resume", _minimal),
    Variant("long-urls", "long website addresses", _long_urls),
    Variant("extra-bullet", "one more bullet", _extra_bullet),
    Variant("swap-sections", "sections in a different order", _swap_sections, "sections"),
    Variant("synonym-heading", "the heading 'Work History'", _synonym_heading, "headings"),
)


# ── running them ─────────────────────────────────────────────────────────


def _template_findings(rendered) -> dict[str, str]:
    """rule id -> finding title, of the template rules (fast + settled)."""
    from resume.render import check_rendered

    out: dict[str, str] = {}
    for tier in ("fast", "settled"):
        checkpoint()
        for finding in check_rendered(rendered, "template", tier=tier).findings:
            out.setdefault(finding.rule_id, finding.title)
    return out


def _relation(kind: str | None, rendered) -> str | None:
    """A broken relation of a variant, described, or None."""
    if kind is None:
        return None
    from ats.simparse import parse
    from resume.render import _pdf_facts

    parsed = parse("\n".join(_pdf_facts(rendered).pages))
    view = rendered.view
    enabled = view.get("sections_enabled") or {}
    if kind == "sections":
        want = [k for k in dict.fromkeys(view.get("section_order") or [])
                if enabled.get(k) and k in REQUIRED_HEADINGS and k in parsed.sections]
        got = [k for k in parsed.sections if k in want]
        if got != want:
            return (f"sections moved in the resume are read in the old order "
                    f"({', '.join(got)} instead of {', '.join(want)})")
    if kind == "headings" and enabled.get("experience") and view.get("experiences") \
            and "experience" not in parsed.sections:
        return "with the heading 'Work History' the Experience section is no longer found"
    return None


def run_variant(variant: Variant, main: dict, baseline: dict[str, str]) -> VariantResult:
    from resume.render import render_full

    changed = copy.deepcopy(main)
    variant.build(changed)
    try:
        rendered = render_full(json.dumps(changed))
        checkpoint()
        found = _template_findings(rendered)
        broken = _relation(variant.relation, rendered)
    except Cancelled:
        raise
    except Exception as e:  # noqa: BLE001 - a variant that fails is reported, never raised
        return VariantResult(variant.name, variant.title, (), error=f"{type(e).__name__}: {e}")
    new = tuple((rule_id, title) for rule_id, title in found.items() if rule_id not in baseline)
    return VariantResult(variant.name, variant.title, new, broken)


def deep_facts(rendered, doc, stale: Callable[[], bool] | None = None) -> DeepFacts:
    """Variants of ``rendered``'s resume, and rasters of its pages. Raises
    StaleCheck (ats.cancel.Cancelled) within milliseconds once ``stale()`` is
    True: ats/cancel.py checkpoints run between renders, rules, raster pages
    and every few hundred PDF operators."""
    with cancel_when(stale):
        checkpoint()
        baseline = _template_findings(rendered)
        results = []
        for variant in VARIANTS:
            checkpoint()
            results.append(run_variant(variant, rendered.main, baseline))
        checkpoint()
        rasters: tuple = ()
        if doc is not None and doc.supports(*RASTER_NEEDS):
            from pdf.raster import raster_pages

            rasters = raster_pages(rendered.pdf, doc)
            checkpoint()
    return DeepFacts(tuple(results), rasters)
