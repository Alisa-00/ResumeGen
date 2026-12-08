"""
ats_online/run.py
One online check, step by step (docs/plans/ats-online.md §7.4). Qt-free; no
network here: ``check_provider`` gets the send function from its caller
(ui/ats/online_dialog.py passes transport.send after the user's Send, tests
pass a recorder).

  prepare(main)                       -> Outgoing   (anonymized copy, for review)
  build_payload(main, pdf, text)      -> Payload    (whitelisted view + truth)
  build_requests(payload, providers)  -> [Prepared] (one frozen request each)
  check_provider(prepared, payload, anonymized, send) -> Checked (real names)
"""

from __future__ import annotations

import copy
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ats.model import Report
from ats.truth import truth_from
from ats_online.compare import Row
from ats_online.config import Provider
from ats_online.anonymize import Anonymized, anonymize
from ats_online.deanonymize import deanonymize_text, to_report
from ats_online.outgoing import Outgoing
from ats_online.strategies import STRATEGIES, HttpRequest, HttpResponse, Payload
from resume.render import view_model

# The view-model keys a provider may receive (resume/render.py:view_model).
# Anything else (style, template names, future keys) is dropped.
VIEW_WHITELIST: dict = {
    "section_order": [str],
    "sections_enabled": {"*": bool},
    "contact": {"name": str, "email": str, "phone": str, "location": str,
                "websites": [{"label": str, "url": str}]},
    "summary": str,
    "experiences": [{"position": str, "org": str, "org_url": str, "org_desc": str,
                     "location": str, "bullets": [str], "start": str, "end": str,
                     "ongoing": bool}],
    "education": [{"degree": str, "field": str, "school": str, "school_url": str}],
    "languages": [{"name": str, "level": str}],
    "projects": [{"name": str, "link": str, "text": str, "start": str, "end": str,
                  "ongoing": bool}],
    "keywords": [str],
}


def prepare(main: dict, rng: random.Random | None = None,
            keyword_library: Iterable[str] = (), rules: dict | None = None) -> Outgoing:
    """An anonymized copy of ``main`` to review. ``main`` itself is not touched."""
    return Outgoing(anonymize(copy.deepcopy(main), rng=rng, keyword_library=keyword_library,
                              rules=rules))


def whitelist(value: object, schema: object) -> object:
    """``value`` reduced to ``schema`` (dict of keys, [item schema], or a type)."""
    if isinstance(schema, dict):
        if not isinstance(value, dict):
            return {}
        if "*" in schema:
            return {k: whitelist(v, schema["*"]) for k, v in value.items() if isinstance(k, str)}
        return {k: whitelist(value[k], s) for k, s in schema.items() if k in value}
    if isinstance(schema, list):
        return [whitelist(v, schema[0]) for v in value] if isinstance(value, list) else []
    return value if isinstance(value, schema) else schema()


def outgoing_view(main: dict) -> dict:
    """The structured data a provider may receive: no uids, ids or style."""
    return whitelist(view_model(main), VIEW_WHITELIST)  # type: ignore[return-value]


def build_payload(main: dict, pdf: bytes, text: str) -> Payload:
    """The payload for the outgoing ``main`` (a snapshot: json.loads of the
    rendered main_json, so a worker never shares the dict the UI edits)."""
    main = copy.deepcopy(main)
    return Payload(pdf=pdf, text=text, view=outgoing_view(main),
                   truth=truth_from(view_model(main), main))


@dataclass(frozen=True)
class Prepared:
    """A provider's request for the current outgoing state, or why it has none."""

    provider: Provider
    request: HttpRequest | None
    error: str = ""


def build_requests(payload: Payload, providers: Iterable[Provider]) -> list[Prepared]:
    out = []
    for provider in providers:
        strategy = STRATEGIES.get(provider.strategy)
        try:
            if strategy is None:
                raise ValueError(f"unknown strategy '{provider.strategy}'")
            out.append(Prepared(provider, strategy.build_request(provider, payload)))
        except Exception as e:  # noqa: BLE001 - a strategy bug disables only its provider
            out.append(Prepared(provider, None, f"{type(e).__name__}: {e}"))
    return out


@dataclass(frozen=True)
class Checked:
    """One provider's result on the real resume: findings, and (providers
    that return parsed fields) the field-by-field table. Memory only."""

    report: Report
    rows: tuple[Row, ...] = ()


def deanonymize_row(row: Row, anonymized: Anonymized) -> Row:
    return Row(row.area, row.label, deanonymize_text(row.sent, anonymized),
               deanonymize_text(row.read, anonymized), row.status, row.location)


def check_provider(prepared: Prepared, payload: Payload, anonymized: Anonymized,
                   send: Callable[[HttpRequest], HttpResponse]) -> Checked:
    """Send the reviewed request, read the response, map it back."""
    if prepared.request is None:
        raise ValueError(prepared.error or "no request")
    response = send(prepared.request)
    strategy = STRATEGIES[prepared.provider.strategy]
    rows: tuple[Row, ...] = ()
    if hasattr(strategy, "compare"):  # built-in: findings + the table
        compared = strategy.compare(prepared.provider, payload, response)
        issues, rows = list(compared.issues), compared.rows
    else:
        issues = strategy.parse_response(prepared.provider, payload, response)
    return Checked(to_report(prepared.provider.id, issues, anonymized),
                   tuple(deanonymize_row(r, anonymized) for r in rows))
