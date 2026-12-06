"""
ats/rules/template.py
Rules over the template's typography and layout options. Scope ``template``.

They read ``view["style"]`` (already clamped by pdf/typst_engine.py:style_view
and layout_view) and this compile's Typst warnings.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ats.facts import CheckInput
from ats.model import Location
from ats.rules._base import Issue, rule

MIN_FONT_SIZE_FAIL = 8.0  # pt
MIN_FONT_SIZE_WARN = 10.0  # pt
MIN_MARGIN_MM = 5.0
MIN_CONTRAST = 4.5  # WCAG AA for body text
MARGIN_KEYS = ("margin_top", "margin_bottom", "margin_left", "margin_right")
COMMON_FONTS = frozenset(name.casefold() for name in (
    "Arial", "Helvetica", "Calibri", "Cambria", "Georgia", "Garamond", "Times New Roman",
    "Verdana", "Tahoma", "Trebuchet MS", "Book Antiqua", "Palatino", "Liberation Sans",
    "Liberation Serif", "DejaVu Sans", "DejaVu Serif", "Noto Sans", "Noto Serif", "Lato",
    "Roboto", "Open Sans", "Source Sans 3", "Carlito", "Caladea",
))
_HEX = re.compile(r"^#([0-9a-fA-F]{6})$")


def _style(inp: CheckInput) -> dict:
    style = inp.view.get("style")
    return style if isinstance(style, dict) else {}


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


@rule("font-size", "template", "warn", "Body text is large enough")
def font_size(inp: CheckInput) -> Iterator[Issue]:
    size = _number(_style(inp).get("font_size"))
    if size is None or size >= MIN_FONT_SIZE_WARN:
        return
    yield Issue(
        "Small font size",
        f"The body text is {size:g} pt.",
        "Text under 10 pt is hard to read once printed, and under 8 pt OCR-based "
        "parsers start misreading characters. Use 10–12 pt.",
        Location("style", field="font_size"),
        "fail" if size < MIN_FONT_SIZE_FAIL else "warn",
    )


@rule("margins", "template", "warn", "Margins leave room at the page edge")
def margins(inp: CheckInput) -> Iterator[Issue]:
    style = _style(inp)
    narrow = [(key, value) for key in MARGIN_KEYS
              if (value := _number(style.get(key))) is not None and value < MIN_MARGIN_MM]
    if not narrow:
        return
    sides = ", ".join(f"{key.removeprefix('margin_')} {value:g} mm" for key, value in narrow)
    yield Issue(
        "Narrow margins",
        f"Margins under {MIN_MARGIN_MM:g} mm: {sides}.",
        "Text at the page edge may be cropped when printed, and some parsers drop "
        f"it. Use at least {MIN_MARGIN_MM:g} mm.",
        Location("style", field=narrow[0][0]),
    )


@rule("font-family", "template", "warn", "A common, installed font")
def font_family(inp: CheckInput) -> Iterator[Issue]:
    fonts = [f for f in _style(inp).get("fonts") or [] if isinstance(f, str)]
    if not fonts:
        return
    chosen = fonts[0]
    missing = f"unknown font family: {chosen.casefold()}"
    where = Location("style", field="font_family")
    if any(missing in w.casefold() for w in inp.typst.warnings):
        used = fonts[1] if len(fonts) > 1 else "Typst's default font"
        yield Issue(
            "Font not installed",
            f"'{chosen}' isn't installed; the PDF uses '{used}'.",
            "The PDF doesn't look like what you picked. Install the font, or pick "
            "one that is installed (e.g. Liberation Sans or DejaVu Sans on Linux).",
            where,
        )
    elif chosen.casefold() not in COMMON_FONTS:
        yield Issue(
            "Uncommon font",
            f"'{chosen}' is not a common resume font.",
            "Decorative or rare fonts can extract as the wrong characters. Prefer a "
            "standard font such as Arial, Calibri, Georgia or Liberation Sans.",
            where,
        )


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(foreground: str, background: str = "#ffffff") -> float:
    """WCAG contrast ratio of two #rrggbb colours (1.0 to 21.0)."""
    a, b = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (a + 0.05) / (b + 0.05)


@rule("contrast", "template", "warn", "Text colours contrast with the page")
def contrast(inp: CheckInput) -> Iterator[Issue]:
    layout = _style(inp).get("layout")
    accent = layout.get("accent") if isinstance(layout, dict) else None
    if not isinstance(accent, str) or not _HEX.match(accent):
        return
    ratio = contrast_ratio(accent)
    if ratio < MIN_CONTRAST:
        yield Issue(
            "Low-contrast link colour",
            f"The accent colour {accent} has a contrast of {ratio:.1f}:1 on white "
            f"(at least {MIN_CONTRAST:g}:1 is needed).",
            "Faint text is hard to read and to OCR. Low-contrast or white text is "
            "also how keyword stuffing is hidden, and ATS vendors flag it. Pick a "
            "darker colour.",
            Location("style", field="accent"),
        )


RULES = [font_size, margins, font_family, contrast]
