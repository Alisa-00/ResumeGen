"""
ui/template_editor/model.py
The template being edited, as a plain dict shaped like a parsed
``resume_template`` row (Database.get_template): name, font, size, margins,
bullet range, ``layout`` (dict | None) and ``files`` (dict | None), plus ``id``
(None until saved). Qt-free.
"""

from __future__ import annotations

import copy
import json

from db.database import Database
from resume import doc as resume_doc
from templates.files import check_offline, validate_files

FONT_OPTIONS = [
    "Arial",
    "Helvetica",
    "Georgia",
    "Times New Roman",
    "Calibri",
    "Garamond",
    "Palatino",
    "Verdana",
    "DejaVu Serif",
    "DejaVu Sans",
    "Liberation Serif",
    "Liberation Sans",
]
DEFAULT_NAME = "Default — Clean Minimal"
NEW_NAME = "New template"
SAMPLE, LIBRARY = "sample", "library"  # preview data choices


def new_template(name: str = NEW_NAME) -> dict:
    """Default style, default layout options, the built-in source."""
    style = copy.deepcopy(resume_doc.STYLE_DEFAULTS)
    return {
        "id": None,
        "name": name,
        **{k: style[k] for k in ("font_family", "font_size", "margin_top", "margin_bottom",
                                 "margin_left", "margin_right")},
        "min_bullet_points_per_job": 2,
        "max_bullet_points_per_job": 5,
        "layout": None,
        "files": None,
    }


def default_template() -> dict:
    """What a new database shows before its first template is saved."""
    return {**new_template(DEFAULT_NAME), "font_family": "Liberation Serif"}


def from_row(row: dict) -> dict:
    """A parsed DB row -> the editor's dict (only the columns it edits)."""
    tpl = new_template(row.get("name") or "")
    for key in tpl:
        if key in row:
            tpl[key] = copy.deepcopy(row[key])
    return tpl


def duplicate(tpl: dict) -> dict:
    """An unsaved copy of every column, named "<name> (copy)"."""
    copied = copy.deepcopy(tpl)
    copied["id"] = None
    copied["name"] = f"{tpl.get('name') or 'Template'} (copy)"
    return copied


def validate(tpl: dict) -> None:
    """Raise ValueError with a message for the user when ``tpl`` can't be saved."""
    if not (tpl.get("name") or "").strip():
        raise ValueError("The template needs a name.")
    low, high = tpl["min_bullet_points_per_job"], tpl["max_bullet_points_per_job"]
    if low > high:
        raise ValueError(f"Min bullets per job ({low}) can't be more than max ({high}).")
    files = tpl.get("files")
    if files is not None:
        validate_files(files)
        check_offline(files)


def upsert(db: Database, tpl: dict) -> int:
    """Insert or update ``tpl``; returns its id."""
    return db.upsert_template(
        tpl["name"].strip(),
        tpl["font_family"],
        tpl["font_size"],
        tpl["margin_top"],
        tpl["margin_bottom"],
        tpl["margin_left"],
        tpl["margin_right"],
        tpl["min_bullet_points_per_job"],
        tpl["max_bullet_points_per_job"],
        id=tpl.get("id"),
        layout=tpl.get("layout"),
        files=tpl.get("files"),
    )


def preview_json(tpl: dict, data_main: dict) -> str:
    """The resume ``main`` to render: the preview data with exactly the style a
    resume using ``tpl`` would get (resume/doc.py:template_style)."""
    style = resume_doc.template_style(tpl)
    style["date_format"] = (data_main.get("style") or {}).get("date_format") or "MMM YYYY"
    return json.dumps({**data_main, "style": style}, ensure_ascii=False)
