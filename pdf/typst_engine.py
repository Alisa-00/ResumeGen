"""
pdf/typst_engine.py
Typst PDF engine — the app's only PDF renderer.

  style_view      — a resume document's style → the view model's style (font
                    stack, sizes, margins and layout options)
  layout_view     — layout options, validated and clamped
  compile_resume  — view model + template files → PDF bytes + TypstFacts
  render_pdf      — view model → PDF bytes with the built-in template

The rest of the view model comes from the section registry
(resume/render.py:view_model, resume/sections/*.to_view).

Data is handed to Typst as one JSON string through sys.inputs, so user text is
never parsed as Typst markup (no escaping layer to get wrong).

Templates: the built-in one is templates/typst/default/ (entry main.typ); a
template with custom ``files`` is written to a cache directory by
templates/files.py:materialize. Typst always compiles from a path, never from
bytes: compiling bytes breaks the Compiler.query that follows (typst-py 0.15).

One typst.Compiler is reused across renders (warm font book + incremental
compilation). Its compile releases the GIL, so a render on a worker thread
does not stall the UI thread. Calls are serialized with a lock. It gets an
empty package directory, and templates that import packages are refused
before compiling (templates/files.py:check_offline): no network access.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import typst

from ats.facts import SectionMark, TypstFacts
from templates import files as template_files

BUILTIN_TEMPLATE_DIR = template_files.BUILTIN_DIR
ENTRY = template_files.ENTRY

# Generic serif fallbacks after the user's font (and its fontconfig substitute).
SERIF_FALLBACKS = ["Liberation Serif", "DejaVu Serif", "Noto Serif", "Libertinus Serif"]

_lock = threading.Lock()
_compiler: typst.Compiler | None = None
_installed_families: set[str] | None = None
_reported_warnings: set[str] = set()


class TemplateError(typst.TypstError):
    """A Typst compile error with its hints and diagnostic. The diagnostic's
    paths are relative to the template root ("main.typ:12:3"), and str()
    includes everything, so the error survives being passed on as text."""

    def __init__(self, message: str, diagnostic: str = "", hints: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.diagnostic = diagnostic
        self.hints = list(hints or [])

    def __str__(self) -> str:
        parts = [self.message, *(f"hint: {h}" for h in self.hints)]
        if self.diagnostic.strip():
            parts.append(self.diagnostic.rstrip())
        return "\n".join(parts)


@dataclass(frozen=True)
class Compiled:
    pdf: bytes
    typst: TypstFacts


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


# ── layout options ───────────────────────────────────────────────────────
# The contract between the Layout form, the documents and the built-in
# template (templates/typst/default/theme.typ). The defaults reproduce the
# pre-1.1 PDF exactly.

HEADING_KINDS = ("experience", "education", "languages", "projects", "keywords", "summary")
LAYOUT_DEFAULTS: dict = {
    "paper": "a4",
    "heading_labels": {"experience": "Experience", "education": "Education",
                       "languages": "Languages", "projects": "Projects",
                       "keywords": "Skills", "summary": ""},
    "heading_upper": True,
    "heading_rule": True,
    "accent": "#1a5fb4",
    "name_scale": 1.6,
    "contact_align": "center",
    "contact_separator": "",
    "date_position": "right",
    "skills_style": "inline",
    "bullet": "•",
}
LAYOUT_CHOICES: dict[str, tuple[str, ...]] = {
    "paper": ("a4", "us-letter"),
    "contact_align": ("center", "left"),
    "date_position": ("right", "below"),
    "skills_style": ("inline", "list"),
    "bullet": ("•", "–", "▪", "◦"),
}
NAME_SCALE_RANGE = (1.0, 2.5)
HEADING_LABEL_MAX = 40
SEPARATOR_MAX = 3
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def layout_view(layout: object) -> dict:
    """Layout options for the template: every key present, unknown keys
    dropped, bad types replaced by the default, strings length-capped."""
    given = layout if isinstance(layout, dict) else {}
    out = copy.deepcopy(LAYOUT_DEFAULTS)
    for key, choices in LAYOUT_CHOICES.items():
        if isinstance(given.get(key), str) and given[key] in choices:
            out[key] = given[key]
    for key in ("heading_upper", "heading_rule"):
        if isinstance(given.get(key), bool):
            out[key] = given[key]
    accent = given.get("accent")
    if isinstance(accent, str) and _HEX_COLOR.fullmatch(accent):
        out["accent"] = accent.lower()
    out["name_scale"] = _number(given.get("name_scale"), LAYOUT_DEFAULTS["name_scale"],
                                *NAME_SCALE_RANGE)
    if isinstance(given.get("contact_separator"), str):
        out["contact_separator"] = given["contact_separator"][:SEPARATOR_MAX]
    labels = given.get("heading_labels")
    if isinstance(labels, dict):
        for kind in HEADING_KINDS:
            if isinstance(labels.get(kind), str):
                out["heading_labels"][kind] = labels[kind][:HEADING_LABEL_MAX]
    return out


def style_view(style: dict) -> dict:
    """A document's style (template settings) -> the view model's ``style``.
    Template ``files`` are not part of the view model."""
    font = _s(style.get("font_family")) or "Arial"
    return {
        "fonts": _font_stack(font),
        "font_size": _number(style.get("font_size"), DEFAULT_FONT_SIZE, *FONT_SIZE_RANGE,
                             positive=True),
        **{k: _number(style.get(k), DEFAULT_MARGIN, *MARGIN_RANGE) for k in
           ("margin_top", "margin_bottom", "margin_left", "margin_right")},
        "layout": layout_view(style.get("layout")),
    }


# ── compile ──────────────────────────────────────────────────────────────


def template_root(files: dict | None) -> Path:
    """The directory to compile: the built-in template for no (or empty)
    ``files``, else the materialized file set."""
    if not files:
        return BUILTIN_TEMPLATE_DIR
    return template_files.materialize(files)


def _get_compiler() -> typst.Compiler:
    global _compiler
    if _compiler is None:
        packages = template_files.package_dir()
        _compiler = typst.Compiler(package_path=packages, package_cache_path=packages)
    return _compiler


def compile_resume(data: dict, files: dict | None = None) -> Compiled:
    """Compile the view model ``data`` with a template's ``files`` (None: the
    built-in template). Blocking; safe from any thread (GIL released).

    Raises OfflineError / ValueError for a bad file set and TemplateError for
    a Typst error.
    """
    payload = json.dumps(data, ensure_ascii=False)
    with _lock:
        if files:
            template_files.check_offline(files)
        root = template_root(files)
        compiler = _get_compiler()
        try:
            pdf, warnings = compiler.compile_with_warnings(
                input=root / ENTRY, root=root, format="pdf", sys_inputs={"data": payload}
            )
        except typst.TypstError as e:
            raise _template_error(e, root) from None
        headings, images, marks = _query(compiler)
    _report(warnings)
    messages = tuple(dict.fromkeys(getattr(w, "message", str(w)) for w in warnings))
    facts = TypstFacts(
        headings=tuple(_flatten(h).strip() for h in json.loads(headings)),
        image_count=len(json.loads(images)),
        warnings=messages,
        sections=_section_marks(marks),
    )
    return Compiled(pdf, facts)


def _query(compiler: typst.Compiler) -> tuple[str, str, str]:
    """Headings, images and the section markers (``ats-mark`` in theme.typ)
    of the last compile, as JSON (lists)."""
    try:
        return (compiler.query("heading", field="body", format="json"),
                compiler.query("image", format="json"),
                compiler.query("<ats-section>", field="value", format="json"))
    except typst.TypstError as e:  # the PDF is fine; the checker gets no facts
        print(f"[PDF] Typst query failed: {e}", file=sys.stderr)
        return "[]", "[]", "[]"


def _pt(value: object) -> float | None:
    """A queried length ("70.87pt") in points."""
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and value.endswith("pt"):
        try:
            return float(value[:-2])
        except ValueError:
            return None
    return None


def _section_marks(marks_json: str) -> tuple[SectionMark, ...]:
    """Where each section starts (page, x, y in points), in document order.
    Markers a custom template made up are skipped."""
    out = []
    for mark in json.loads(marks_json):
        pos = mark.get("pos") if isinstance(mark, dict) else None
        if not isinstance(pos, dict) or not isinstance(mark.get("kind"), str):
            continue
        x, y, page = _pt(pos.get("x")), _pt(pos.get("y")), pos.get("page")
        if x is not None and y is not None and isinstance(page, int):
            out.append(SectionMark(mark["kind"], page, x, y))
    return tuple(out)


def _flatten(node: object) -> str:
    """A queried content tree as plain text."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_flatten(n) for n in node)
    if not isinstance(node, dict):
        return ""
    func = node.get("func")
    if func in ("space", "linebreak", "parbreak"):
        return " "
    if func == "smartquote":
        return '"' if node.get("double", True) else "'"
    if isinstance(node.get("text"), str):
        return node["text"]
    for key in ("children", "child", "body"):
        if key in node:
            return _flatten(node[key])
    return ""


def _template_error(error: typst.TypstError, root: Path) -> TemplateError:
    diagnostic = getattr(error, "diagnostic", "") or ""
    prefixes = {str(root) + os.sep}
    try:
        prefixes.add(os.path.relpath(root) + os.sep)
    except ValueError:  # another drive (Windows)
        pass
    for prefix in sorted(prefixes, key=len, reverse=True):
        diagnostic = diagnostic.replace(prefix, "")
    message = getattr(error, "message", "") or str(error)
    return TemplateError(message, diagnostic, list(getattr(error, "hints", None) or []))


@dataclass(frozen=True)
class ErrorInfo:
    """A compile error's text, split for display (the template editor)."""

    message: str
    hints: tuple[str, ...] = ()
    file: str | None = None  # template-relative path of the first error
    line: int | None = None  # 1-based
    column: int = 0  # 0-based, as Typst's diagnostic pointer reports it


_OFFLINE_PREFIX = re.compile(r"(?P<file>[A-Za-z0-9_./-]+\.[a-z]+):(?P<line>\d+): (?P<rest>.*)", re.S)
_DIAG_POINTER = re.compile(r"┌─ (?P<file>[^\s:]+):(?P<line>\d+):(?P<col>\d+)")


def parse_error(text: str) -> ErrorInfo:
    """Split str(TemplateError) (or an OfflineError's text) into the message,
    its hints and the location of the first error (warnings are skipped)."""
    text = text or ""
    offline = _OFFLINE_PREFIX.match(text)
    if offline:
        return ErrorInfo(offline["rest"].strip(), (), offline["file"], int(offline["line"]))
    lines = text.splitlines()
    message = lines[0] if lines else ""
    hints = []
    for line in lines[1:]:
        if not line.startswith("hint: "):
            break
        hints.append(line.removeprefix("hint: "))
    start = text.find("\nerror:")
    pointer = _DIAG_POINTER.search(text, max(start, 0))
    if pointer is None:
        return ErrorInfo(message, tuple(hints))
    return ErrorInfo(message, tuple(hints), pointer["file"], int(pointer["line"]),
                     int(pointer["col"]))


def render_pdf(data: dict) -> bytes:
    """Compile a view model (built-in template unless it names files)."""
    style = data.get("style") if isinstance(data, dict) else None
    return compile_resume(data, style.get("files") if isinstance(style, dict) else None).pdf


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
