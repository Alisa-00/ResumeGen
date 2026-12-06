"""
resume/doc.py
The resume document stored in job_application.resume_doc (TEXT JSON).

    {"doc_version": 1,
     "origin": {captured_at, profile_id, style, contact, summaries, experience,
                education, languages, projects, keywords, profile_keyword_ids},
     "main":   {"style": {...}, "sections": [{"kind", "enabled", ...}, ...]}}

``origin`` is a snapshot of the whole library taken when the application is
created (or refreshed); ``main`` is the tailored resume, in resume order. The
editor edits ``main`` in memory, renders from it, and saves the whole document.
The library is read only by build(), refresh(), use_template() and
promote_item().

``style`` holds the template's values (font, margins, ``layout`` options and
``files``: its Typst source, None for the built-in) plus the date format, and
the informational ``template_id`` / ``template_name`` of the template they came
from. The template keys added in 1.1 are additive and filled by _normalize(),
so DOC_VERSION stays 1: older documents load unchanged.

Qt-free. See docs/plans/resume-doc-model.md.
"""

from __future__ import annotations

import copy
import json
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from resume.sections import REGISTRY, ItemType, SectionKind, diff
from resume.sections._base import ensure_uids, main_value, same

if TYPE_CHECKING:
    from db.database import Database

DOC_VERSION = 1

STYLE_DEFAULTS: dict = {
    "font_family": "Arial",
    "font_size": 11.0,
    "margin_top": 8.0,
    "margin_bottom": 8.0,
    "margin_left": 8.0,
    "margin_right": 8.0,
    "layout": {},  # layout options (pdf/typst_engine.py:LAYOUT_DEFAULTS); {} = defaults
    "files": None,  # the template's Typst source {path: text}; None = the built-in
}
STYLE_FIELDS: tuple[str, ...] = (*STYLE_DEFAULTS, "date_format")
# Informational (not compared, reset or refreshed): the template the values came from.
TEMPLATE_REF_KEYS: tuple[str, ...] = ("template_id", "template_name")

# doc_version -> function upgrading a doc of that version by one step.
_UPGRADERS: dict[int, Callable[[dict], dict]] = {}


# ── build ────────────────────────────────────────────────────────────────


def template_style(template: dict | None) -> dict:
    """The style values a template gives a resume (no date format).

    ``template`` is a parsed row (Database.get_template) or None for the
    defaults. A saved template also records its id and name."""
    template = template or {}
    style = {}
    for key, default in STYLE_DEFAULTS.items():
        value = template.get(key)
        style[key] = copy.deepcopy(default if value is None else value)
    if template.get("id") is not None:
        style["template_id"] = template["id"]
        style["template_name"] = template.get("name") or ""
    return style


def _template(db: Database, template_id: int | None) -> dict | None:
    """The parsed template row; a damaged layout / files column falls back to
    the defaults (with a warning) instead of blocking every new resume."""
    if not template_id:
        return None
    try:
        return db.get_template(template_id)
    except ValueError as e:
        print(f"[DOC] {e}; using the default layout and built-in source", file=sys.stderr)
        row = db.fetch_one("SELECT * FROM resume_template WHERE id=?", (template_id,))
        return row and {**row, "layout": None, "files": None}


def snapshot_style(db: Database, profile_id: int | None, template_id: int | None = None) -> dict:
    """``template_id`` when that template exists; else the template of the
    profile's resume_config, else the default template, else the defaults."""
    settings = db.get_settings() or {}
    template = _template(db, template_id)
    if template is None:
        config = None
        if profile_id is not None:
            config = db.fetch_one(
                "SELECT * FROM resume_config WHERE profile_id=? LIMIT 1", (profile_id,)
            )
        fallback = (config or {}).get("template_id") or settings.get("default_template_id")
        template = _template(db, fallback)
    style = template_style(template)
    style["date_format"] = settings.get("date_format") or "YYYY"
    return style


def build_origin(db: Database, profile_id: int | None, template_id: int | None = None) -> dict:
    """Snapshot the library (every section kind + style) for ``profile_id``.
    ``template_id``: the template a resume picked (see snapshot_style)."""
    origin: dict = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "profile_id": profile_id,
        "style": snapshot_style(db, profile_id, template_id),
    }
    for kind in REGISTRY.values():
        origin.update(kind.snapshot(db, profile_id))
    return origin


def section_layout(db: Database, profile_id: int | None) -> tuple[list[str], dict[str, bool]]:
    """Default section order + enabled flags: profile settings, else app settings."""
    source = db.get_profile_settings(profile_id) if profile_id is not None else None
    if not (source and source.get("section_order")):
        source = db.get_settings()
    order = _stored_json(source.get("section_order"), list)
    enabled = {k: bool(v) for k, v in _stored_json(source.get("sections_enabled"), dict).items()}
    return [k for k in order if isinstance(k, str)], enabled


def _stored_json(text: str | None, expected: type):
    """A stored layout value, or an empty one when it is unset or unreadable."""
    try:
        value = json.loads(text) if text else None
    except ValueError:
        value = None
    return value if isinstance(value, expected) else expected()


def initial_main(
    origin: dict,
    extra_kw_ids: list[int] | None = None,
    order: list[str] | None = None,
    enabled: dict[str, bool] | None = None,
) -> dict:
    """The default ``main`` for a new application.

    Every library item is included; kinds missing from ``order`` are appended
    (enabled), unknown keys such as "custom" are skipped.
    """
    ctx = {"profile_id": origin.get("profile_id"), "extra_kw_ids": list(extra_kw_ids or [])}
    enabled = enabled or {}
    kinds = [k for k in dict.fromkeys(order or []) if k in REGISTRY]
    kinds += [k for k in REGISTRY if k not in kinds]
    sections = []
    for key in kinds:
        section = REGISTRY[key].initial(origin, ctx)
        section["enabled"] = enabled.get(key, True)
        sections.append(section)
    return {"style": copy.deepcopy(origin["style"]), "sections": sections}


def build(db: Database, profile_id: int | None, extra_kw_ids: list[int] | None = None) -> dict:
    """A new application's document, read in one transaction."""
    with db.transaction():
        origin = build_origin(db, profile_id)
        order, enabled = section_layout(db, profile_id)
    return {"doc_version": DOC_VERSION, "origin": origin,
            "main": initial_main(origin, extra_kw_ids, order, enabled)}


# ── load / dump ──────────────────────────────────────────────────────────


def dumps(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False)


def load(text: str | None) -> dict:
    """Parse, upgrade and normalise a stored document.

    Section kinds missing from ``main`` are appended disabled; unknown kinds
    are kept (they round-trip) and skipped when rendering.
    """
    if not text:
        raise ValueError("[DOC] empty resume document")
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise ValueError(f"[DOC] the resume document is not valid JSON: {e}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"[DOC] the resume document must be an object, not {_kind(doc)}")
    version = doc.get("doc_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError(f"[DOC] invalid doc_version {version!r}")
    if version > DOC_VERSION:
        raise ValueError(f"[DOC] unsupported doc_version {version!r} (this app: {DOC_VERSION})")
    while version < DOC_VERSION:
        upgrade = _UPGRADERS.get(version)
        if upgrade is None:
            raise ValueError(f"[DOC] no upgrader from doc_version {version}")
        doc = upgrade(doc)
        version = doc["doc_version"]
    _check_shape(doc)
    _normalize(doc)
    return doc


def _kind(value: object) -> str:
    return "null" if value is None else type(value).__name__


def _expect(value: object, expected: type, where: str) -> None:
    """Missing parts (None from .get) are filled in by _normalize; present
    parts must have the right type."""
    if value is not None and not isinstance(value, expected):
        name = "a list" if expected is list else "an object"
        raise ValueError(f"[DOC] {where} must be {name}, not {_kind(value)}")


def _check_shape(doc: dict) -> None:
    """Raise ValueError when the document's structure is damaged."""
    for part in ("origin", "main"):
        if part in doc and doc[part] is None:
            raise ValueError(f"[DOC] {part} must be an object, not null")
        _expect(doc.get(part), dict, part)
    origin, main = doc.get("origin") or {}, doc.get("main") or {}
    _expect(origin.get("style"), dict, "origin.style")
    _expect(main.get("style"), dict, "main.style")
    if "sections" in main and main["sections"] is None:
        raise ValueError("[DOC] main.sections must be a list, not null")
    _expect(main.get("sections"), list, "main.sections")
    for i, section in enumerate(main.get("sections") or []):
        where = f"main.sections[{i}]"
        if not isinstance(section, dict):
            raise ValueError(f"[DOC] {where} must be an object, not {_kind(section)}")
        _expect(section.get("data"), dict, f"{where}.data")
        _check_nodes((section.get("data") or {}).get("websites"), f"{where}.data.websites")
        _check_nodes(section.get("items"), f"{where}.items")
        for j, item in enumerate(section.get("items") or []):
            _check_nodes(item.get("bullets"), f"{where}.items[{j}].bullets")


def _check_nodes(nodes: object, where: str) -> None:
    _expect(nodes, list, where)
    for i, node in enumerate(nodes or []):
        if not isinstance(node, dict):
            raise ValueError(f"[DOC] {where}[{i}] must be an object, not {_kind(node)}")


def _normalize(doc: dict) -> None:
    origin = doc.setdefault("origin", {})
    origin.setdefault("style", dict(copy.deepcopy(STYLE_DEFAULTS), date_format="YYYY"))
    main = doc.setdefault("main", {})
    main.setdefault("style", copy.deepcopy(origin["style"]))
    for style in (origin["style"], main["style"]):  # 1.0 docs: no layout / files yet
        if isinstance(style, dict):
            style.setdefault("layout", {})
            style.setdefault("files", None)
    sections = main.setdefault("sections", [])
    present = {s.get("kind") for s in sections}
    ctx = {"profile_id": origin.get("profile_id"), "extra_kw_ids": []}
    for key, kind in REGISTRY.items():
        if key not in present:
            section = kind.initial(origin, ctx)
            section["enabled"] = False
            sections.append(section)
    for section in sections:
        kind = REGISTRY.get(section.get("kind"))
        if kind is not None and kind.item_uids:
            ensure_uids(section.get("items") or [], "bullets")
            ensure_uids((section.get("data") or {}).get("websites") or [])


def find_section(main: dict, kind: str) -> dict | None:
    return next((s for s in main.get("sections", []) if s.get("kind") == kind), None)


def keyword_ids(doc: dict) -> list[int]:
    section = find_section(doc["main"], "keywords") or {}
    return [k["origin_id"] for k in section.get("items") or []]


def set_keywords(doc: dict, ids: list[int], all_keywords: list[dict]) -> None:
    """Replace the keywords section with ``ids`` (names from the doc, else the library)."""
    pool = doc["origin"].setdefault("keywords", [])
    known = {k["origin_id"] for k in pool}
    for kw in all_keywords:
        if kw["id"] in ids and kw["id"] not in known:
            pool.append({"origin_id": kw["id"], "name": kw["name"]})
    by_id = {k["origin_id"]: k for k in pool}
    section = find_section(doc["main"], "keywords")
    if section is not None:
        section["items"] = [{"origin_id": i, "name": by_id[i]["name"]} for i in ids if i in by_id]


# ── items ────────────────────────────────────────────────────────────────


def iter_items(main: dict) -> Iterator[tuple[SectionKind, ItemType, dict, dict | None]]:
    """Every node of every known section: (kind, item type, node, parent)."""
    for section in main.get("sections", []):
        kind = REGISTRY.get(section.get("kind"))
        if kind is None:
            continue
        for item_type, node, parent in kind.items(section):
            yield kind, item_type, node, parent


def promote_check(
    db: Database, item_type: ItemType, node: dict, parent: dict | None, origin: dict
) -> str:
    """Before "Save to library": "ok", "conflict" (library row changed since the
    snapshot) or "deleted" (library row gone)."""
    live = item_type.library_fields(db, node, parent)
    if live is None:
        return "deleted"
    base = item_type.origin_fields(origin, node, parent)
    if base is None or any(not same(live.get(f), base.get(f)) for f in item_type.fields):
        return "conflict"
    return "ok"


def promote_item(
    db: Database,
    app_id: int,
    doc: dict,
    item_type: ItemType,
    node: dict,
    parent: dict | None = None,
    recreate: bool = False,
) -> None:
    """Write one node back to its library row, all-or-nothing.

    In one transaction: the library row is updated (or re-inserted when
    ``recreate``), this application's origin takes the node's fields, and the
    whole document is saved. Other applications' documents are not touched.
    On failure the in-memory document is restored too.
    """
    if not item_type.can_promote or item_type.id_field is None:
        raise ValueError(f"[DOC] {item_type.name} cannot be saved to the library")
    saved_origin = copy.deepcopy(doc["origin"])
    saved_id = item_type.origin_id(node)
    try:
        with db.transaction():
            new_id = item_type.write_library(db, node, parent, not recreate)
            node[item_type.id_field] = new_id
            item_type.set_origin(doc["origin"], node, parent, item_type.own_fields(node))
            db.save_resume_doc(app_id, dumps(doc))
    except BaseException:
        doc["origin"].clear()
        doc["origin"].update(saved_origin)
        node[item_type.id_field] = saved_id
        raise


# ── refresh from library ─────────────────────────────────────────────────


@dataclass
class Conflict:
    """An item changed in the library AND edited in this resume."""

    item_type: ItemType
    node: dict
    parent: dict | None
    library: dict  # the new library fields
    mine: dict  # the resume's fields

    @property
    def label(self) -> str:
        return self.item_type.label(self.node)

    def changed_fields(self) -> list[str]:
        return [f for f in self.item_type.fields
                if not same(self.library.get(f), self.mine.get(f))]


@dataclass
class RefreshPlan:
    origin: dict  # the new origin (old rows kept, library changes applied)
    silent: list[tuple[ItemType, dict, dict]] = field(default_factory=list)  # (type, node, fields)
    conflicts: list[Conflict] = field(default_factory=list)
    added: int = 0  # library rows new to this document


def _merge_rows(old: list[dict] | None, fresh: list[dict] | None,
                nested: str | None = None) -> tuple[list[dict], int]:
    """Fresh rows in library order, then rows deleted from the library. Returns
    (rows, count of rows new to ``old``)."""
    old_by_id = {r.get("origin_id"): r for r in old or []}
    merged, added = [], 0
    for row in fresh or []:
        row = copy.deepcopy(row)
        prev = old_by_id.get(row.get("origin_id"))
        if prev is None:
            added += 1
        elif nested:
            row[nested], n = _merge_rows(prev.get(nested), row.get(nested))
            added += n
        merged.append(row)
    fresh_ids = {r.get("origin_id") for r in fresh or []}
    merged += [copy.deepcopy(r) for r in old or [] if r.get("origin_id") not in fresh_ids]
    return merged, added


def _merge_origin(old: dict, fresh: dict) -> tuple[dict, int]:
    origin = copy.deepcopy(old)
    origin.update(captured_at=fresh["captured_at"], style=fresh["style"],
                  profile_keyword_ids=fresh.get("profile_keyword_ids", []))
    added = 0
    for key, nested in (("summaries", None), ("experience", "bullets"), ("education", None),
                        ("languages", None), ("projects", None), ("keywords", None)):
        origin[key], n = _merge_rows(old.get(key), fresh.get(key), nested)
        added += n
    old_contact, new_contact = old.get("contact"), fresh.get("contact")
    if new_contact is not None:
        contact = copy.deepcopy(new_contact)
        if old_contact and old_contact.get("origin_id") == new_contact.get("origin_id"):
            contact["websites"], n = _merge_rows(old_contact.get("websites"),
                                                 new_contact.get("websites"))
            added += n
        origin["contact"] = contact
    return origin, added


STYLE_ITEM = ItemType(
    name="style",
    fields=STYLE_FIELDS,
    label=lambda node: "Style (template and date format)",
    origin_fields=lambda origin, node, parent: {f: origin["style"].get(f) for f in STYLE_FIELDS},
    set_origin=lambda origin, node, parent, fields: origin["style"].update(fields),
    library_fields=lambda db, node, parent: None,
    id_field=None,
)


def refresh(db: Database, doc: dict) -> RefreshPlan:
    """Compare the document with the library now. Nothing is changed yet.

    New library rows go to origin only (the "+ Add" pickers). A changed row
    updates origin; the resume's copy follows silently unless it was edited in
    this resume, in which case it is a Conflict for the user to resolve.
    """
    old = doc["origin"]
    with db.transaction():
        fresh = build_origin(db, old.get("profile_id"), old["style"].get("template_id"))
    new_origin, added = _merge_origin(old, fresh)
    plan = RefreshPlan(origin=new_origin, added=added)
    refs = [(STYLE_ITEM, doc["main"]["style"], None)]
    refs += [(t, node, parent) for _, t, node, parent in iter_items(doc["main"])]
    for item_type, node, parent in refs:
        _plan_item(plan, old, item_type, node, parent)
    return plan


def _plan_item(plan: RefreshPlan, old: dict, item_type: ItemType, node: dict,
               parent: dict | None) -> None:
    if not item_type.has_origin(node):
        return
    before = item_type.origin_fields(old, node, parent)
    after = item_type.origin_fields(plan.origin, node, parent)
    if before is None or after is None:
        return
    if all(same(before.get(f), after.get(f)) for f in item_type.fields):
        return  # unchanged in the library
    mine = item_type.own_fields(node)
    if not diff(item_type, node, old, parent):
        plan.silent.append((item_type, node, after))
    else:
        plan.conflicts.append(Conflict(item_type, node, parent, after, mine))


def apply_refresh(doc: dict, plan: RefreshPlan, keep_mine: set[int] | None = None) -> None:
    """Apply a RefreshPlan. ``keep_mine`` holds indexes into plan.conflicts the
    user chose "Keep mine" for; every other conflict takes the library version.
    Origin takes the library version either way, so Reset restores to it."""
    keep_mine = keep_mine or set()
    doc["origin"] = plan.origin
    for item_type, node, fields in plan.silent:
        node.update({f: main_value(fields.get(f)) for f in item_type.fields})
    for index, conflict in enumerate(plan.conflicts):
        if index not in keep_mine:
            fields = conflict.library
            conflict.node.update({f: main_value(fields.get(f)) for f in conflict.item_type.fields})
    _sync_template_ref(doc)


def _sync_template_ref(doc: dict) -> None:
    """When main uses exactly the origin template's values, it names that
    template (its id / name may be new after a refresh)."""
    style, base = doc["main"]["style"], doc["origin"]["style"]
    if any(not same(style.get(f), base.get(f)) for f in STYLE_FIELDS):
        return
    for key in TEMPLATE_REF_KEYS:
        if key in base:
            style[key] = base[key]
        else:
            style.pop(key, None)


def use_template(doc: dict, db: Database, template_id: int) -> None:
    """Switch the resume to another template (the editor's Template picker).

    Origin and main both take the template's style, so ↺ Reset and Refresh
    track the picked template. The resume's date format is kept.
    Raises LookupError when the template no longer exists.
    """
    if _template(db, template_id) is None:
        raise LookupError(f"template {template_id!r} no longer exists")
    old_origin, old_main = doc["origin"]["style"], doc["main"]["style"]
    fresh = snapshot_style(db, doc["origin"].get("profile_id"), template_id)
    fresh["date_format"] = old_origin.get("date_format", fresh["date_format"])
    doc["origin"]["style"] = fresh
    main_style = copy.deepcopy(fresh)
    main_style["date_format"] = old_main.get("date_format", fresh["date_format"])
    doc["main"]["style"] = main_style
