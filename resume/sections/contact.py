"""
resume/sections/contact.py
Contact section: name, email, phone, location and the website links.

origin["contact"] = {"origin_id", name, email, phone, location,
                     "websites": [{"origin_id", "label", "url"}]}   (None: no contact row)
main section      = {"kind": "contact", "enabled", "data": {"origin_id", name, ...,
                     "websites": [{"uid", "origin_id", "label", "url"}]}}
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from resume.sections._base import (
    ItemRef,
    ItemType,
    SectionKind,
    by_origin_id,
    main_fields,
    new_uid,
    pick,
    s,
)

if TYPE_CHECKING:
    from db.database import Database

FIELDS = ("name", "email", "phone", "location")
WEBSITE_FIELDS = ("label", "url")


# ── snapshot / initial / view ────────────────────────────────────────────


def snapshot(db: Database, profile_id: int | None) -> dict:
    row = db.get_contact()
    if not row:
        return {"contact": None}
    websites = [
        {"origin_id": w["id"], "label": w["label"], "url": w["url"]}
        for w in db.get_contact_websites(row["id"])
    ]
    return {"contact": {"origin_id": row["id"], **pick(row, FIELDS), "websites": websites}}


def website_node(site: dict) -> dict:
    """A main website node copied from an origin website."""
    return {"uid": new_uid(), "origin_id": site.get("origin_id"), **main_fields(site, WEBSITE_FIELDS)}


def initial(origin: dict, ctx: dict) -> dict:
    base = origin.get("contact") or {}
    data = {
        "origin_id": base.get("origin_id"),
        **main_fields(base, FIELDS),
        "websites": [website_node(w) for w in base.get("websites") or []],
    }
    return {"kind": "contact", "enabled": True, "data": data}


def to_view(section: dict, style: dict) -> dict:
    data = section.get("data") or {}
    return {
        "contact": {
            **{f: s(data.get(f)) for f in FIELDS},
            "websites": [
                {"label": s(w.get("label")), "url": s(w.get("url"))}
                for w in data.get("websites") or []
            ],
        }
    }


def items(section: dict) -> Iterator[ItemRef]:
    data = section.get("data") or {}
    yield CONTACT, data, None
    for site in data.get("websites") or []:
        yield WEBSITE, site, data


# ── item: contact fields ─────────────────────────────────────────────────


def _contact_origin(origin: dict, node: dict, parent: dict | None) -> dict | None:
    base = origin.get("contact")
    if base and base.get("origin_id") == node.get("origin_id"):
        return pick(base, FIELDS)
    return None


def _contact_set_origin(origin: dict, node: dict, parent: dict | None, fields: dict) -> None:
    base = origin.get("contact")
    if base and base.get("origin_id") == node.get("origin_id"):
        base.update(fields)
    else:
        origin["contact"] = {"origin_id": node.get("origin_id"), **fields,
                             "websites": (base or {}).get("websites") or []}


def _contact_library(db: Database, node: dict, parent: dict | None) -> dict | None:
    row = db.fetch_one("SELECT * FROM contact WHERE id=?", (node.get("origin_id"),))
    return pick(row, FIELDS) if row else None


def _contact_write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    values = [node.get(f) or "" for f in FIELDS]
    if exists:
        db.update_contact(node["origin_id"], *values)
        return node["origin_id"]
    return db.upsert_contact(*values)


CONTACT = ItemType(
    name="contact",
    fields=FIELDS,
    label=lambda node: f"Contact: {node.get('name') or ''}",
    origin_fields=_contact_origin,
    set_origin=_contact_set_origin,
    library_fields=_contact_library,
    write_library=_contact_write,
)


# ── item: website ────────────────────────────────────────────────────────


def _site_origin(origin: dict, node: dict, parent: dict | None) -> dict | None:
    site = by_origin_id((origin.get("contact") or {}).get("websites"), node.get("origin_id"))
    return pick(site, WEBSITE_FIELDS) if site else None


def _site_set_origin(origin: dict, node: dict, parent: dict | None, fields: dict) -> None:
    contact = origin.get("contact")
    if contact is None:
        return
    sites = contact.setdefault("websites", [])
    site = by_origin_id(sites, node.get("origin_id"))
    if site:
        site.update(fields)
    else:
        sites.append({"origin_id": node.get("origin_id"), **fields})


def _site_library(db: Database, node: dict, parent: dict | None) -> dict | None:
    row = db.fetch_one("SELECT * FROM contact_website WHERE id=?", (node.get("origin_id"),))
    return pick(row, WEBSITE_FIELDS) if row else None


def _site_write(db: Database, node: dict, parent: dict | None, exists: bool) -> int:
    label, url = node.get("label") or "", node.get("url") or ""
    if exists:
        db.update_contact_website(node["origin_id"], label, url)
        return node["origin_id"]
    contact_id = (parent or {}).get("origin_id")
    if contact_id is None or not db.fetch_one("SELECT id FROM contact WHERE id=?", (contact_id,)):
        raise ValueError("Save the contact details to the library first.")
    return db.add_contact_website(contact_id, label, url)


WEBSITE = ItemType(
    name="website",
    fields=WEBSITE_FIELDS,
    label=lambda node: f"Website: {node.get('label') or ''}",
    origin_fields=_site_origin,
    set_origin=_site_set_origin,
    library_fields=_site_library,
    write_library=_site_write,
)

KIND = SectionKind(
    kind="contact",
    label="Contact",
    snapshot=snapshot,
    initial=initial,
    to_view=to_view,
    items=items,
)
