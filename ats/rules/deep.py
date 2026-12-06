"""
ats/rules/deep.py
Deep-tier rules (CheckInput.deep, resume/fixtures.py): how the template copes
with variants of the resume, and what the rendered pages show. Run after the
settled tier once typing pauses (ui/render_loop.py). Scope ``template``.
"""

from __future__ import annotations

from collections.abc import Iterator

from ats.facts import CheckInput
from ats.rules._base import Issue, rule

UNEXPLAINED_SHARE = 0.05  # of a page's ink
UNEXPLAINED_MIN_PX = 60  # at pdf/raster.py's resolution (~2 lines of text)
# What the PDF reader must have read for a raster to mean anything: without the
# page's runs or their fonts, every glyph would look like unexplained ink.
RASTER_NEEDS = ("content", "fonts")


@rule("template-robustness", "template", "warn", "The template copes with other resumes",
      tier="deep")
def template_robustness(inp: CheckInput) -> Iterator[Issue]:
    deep = inp.deep
    if deep is None:
        return
    for variant in deep.variants:
        if variant.error:
            yield Issue(
                f"Template fails with {variant.title}",
                f"With {variant.title} the template doesn't render: {variant.error}",
                "A template must work for any resume. Fix the template so it renders "
                "this case.",
            )
        elif variant.broken:
            yield Issue(
                f"Template breaks with {variant.title}",
                f"With {variant.title}, {variant.broken}.",
                "The template hard-codes order or headings. Let it follow the "
                "resume's sections and the heading labels.",
            )
        elif variant.new_findings:
            shown = ", ".join(f"{title} ({rule_id})" for rule_id, title in
                              variant.new_findings[:3])
            yield Issue(
                f"Template breaks with {variant.title}",
                f"With {variant.title}, the check finds: {shown}.",
                "Your resume passes today, but the template fails on this kind of "
                "content, so a later edit can break it. Make the template robust: "
                "let text wrap, avoid fixed positions and sizes.",
            )


@rule("text-as-graphics", "template", "warn", "All visible text is real text", tier="deep")
def text_as_graphics(inp: CheckInput) -> Iterator[Issue]:
    deep = inp.deep
    if deep is None or inp.doc is None or not inp.doc.supports(*RASTER_NEEDS):
        return  # unknown means silent: a reader limit is not a resume problem
    for raster in deep.rasters:
        if raster.unexplained >= UNEXPLAINED_MIN_PX and \
                raster.unexplained >= UNEXPLAINED_SHARE * max(raster.ink, 1):
            yield Issue(
                "Text drawn as graphics",
                f"Page {raster.page + 1} shows ink where the PDF has no text, shape or "
                "image: likely text drawn as outlines or a picture.",
                "An ATS reads only real text. Don't convert text to outlines or "
                "images; type it in the template.",
            )
            return


RULES = [template_robustness, text_as_graphics]
