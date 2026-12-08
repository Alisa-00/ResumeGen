"""
ats_online/run.py
One online check, step by step (docs/plans/ats-online.md §7.4). Qt-free; no
network here: ``check_provider`` gets the send function from its caller
(ui/ats/online_dialog.py passes transport.send after the user's Send, tests
pass a recorder).

  prepare(main)                       -> Outgoing   (anonymized copy, for review)
  prepare_sample(main, library)       -> Outgoing   (the template editor's sample: as is)
  build_payload(main, pdf, text)      -> Payload    (whitelisted view + truth)
  build_requests(payload, providers)  -> [Prepared] (each provider's calls, frozen)
  check_provider(prepared, payload, anonymized, send) -> Checked (real names)

A provider's check is one call (Affinda) or a few, all to its own host
(Eden AI: upload, parse, delete; approved by the user 2026-12-08). Only one
call carries the resume, and it is built before the review; a later call may
be built from earlier responses (an upload's file id): the review page shows
it with a placeholder (providers/_http.py Step.preview). ``send_steps`` sends
them in order; after a failure only cleanup calls (delete the upload) run.
"""

from __future__ import annotations

import copy
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ats.model import Report
from ats.truth import truth_from
from ats_online.anonymize import Anonymized, anonymize, as_typed
from ats_online.compare import Row
from ats_online.config import Provider, url_host, url_problem
from ats_online.deanonymize import deanonymize_text, to_report
from ats_online.outgoing import Outgoing
from ats_online.providers._http import Step
from ats_online.strategies import (
    STRATEGIES, HttpRequest, HttpResponse, Payload, StrategyError,
)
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


def prepare_sample(main: dict, library_main: dict | None = None,
                   rules: dict | None = None) -> Outgoing:
    """The template editor's check: the synthetic sample ``main`` sent as it
    is (nothing personal to anonymize). The user's own values, from
    ``library_main`` (the library as a resume), are what the leak scan looks
    for: a template that prints them itself is caught before Send."""
    return Outgoing(as_typed(copy.deepcopy(main), library_main, rules=rules))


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
    """A provider's calls for the current outgoing state, or why it has none."""

    provider: Provider
    request: HttpRequest | None  # the call that carries the resume
    error: str = ""
    steps: tuple[Step, ...] = ()  # every call, in order (one: ``request``)

    def shown(self) -> list[tuple[str, HttpRequest]]:
        """(label, request) of each call, as the review page shows them."""
        return [(step.label, step.shown()) for step in self.steps]


def _steps(provider: Provider, strategy, payload: Payload) -> tuple[Step, ...]:
    if hasattr(strategy, "build_steps"):
        steps = tuple(strategy.build_steps(provider, payload))
    else:
        steps = (Step("send the resume", strategy.build_request(provider, payload),
                      sends_resume=True),)
    resume_steps = [s for s in steps if s.sends_resume]
    if len(resume_steps) != 1 or not isinstance(resume_steps[0].request, HttpRequest):
        raise StrategyError("exactly one call, built before the review, may carry the resume")
    for step in steps:
        url = step.shown().url
        if problem := url_problem(url):
            raise StrategyError(f"{step.label}: {problem}")
        if url_host(url) != provider.host:
            raise StrategyError(f"{step.label}: {url_host(url)} is not {provider.host}")
    return steps


def build_requests(payload: Payload, providers: Iterable[Provider]) -> list[Prepared]:
    out = []
    for provider in providers:
        strategy = STRATEGIES.get(provider.strategy)
        try:
            if strategy is None:
                raise ValueError(f"unknown strategy '{provider.strategy}'")
            steps = _steps(provider, strategy, payload)
            request = next(s.request for s in steps if s.sends_resume)
            out.append(Prepared(provider, request, steps=steps))  # type: ignore[arg-type]
        except Exception as e:  # noqa: BLE001 - a strategy bug disables only its provider
            out.append(Prepared(provider, None, f"{type(e).__name__}: {e}"))
    return out


def send_steps(prepared: Prepared, send: Callable[[HttpRequest], HttpResponse]
               ) -> tuple[HttpResponse, tuple[str, ...]]:
    """Send a provider's calls in order: (the response to read, notes). The
    response read is that of the last call that is not a cleanup. After a
    failure only cleanup calls run; a failed cleanup is a note."""
    if prepared.request is None or not prepared.steps:
        raise ValueError(prepared.error or "no request")
    steps = prepared.steps
    result_at = max(i for i, s in enumerate(steps) if not s.cleanup)
    done: list[HttpResponse] = []
    result: HttpResponse | None = None
    failure: Exception | None = None
    notes: list[str] = []
    for i, step in enumerate(steps):
        if failure is not None and not step.cleanup:
            continue
        try:
            request = step.request if isinstance(step.request, HttpRequest) \
                else step.request(done)
            if url_host(request.url) != prepared.provider.host or url_problem(request.url):
                raise StrategyError(f"{step.label}: refusing {request.url}")
            response = send(request)
        except Exception as e:  # noqa: BLE001 - reported below, cleanups still run
            if step.cleanup:
                notes.append(f"{step.label}: not done ({e})")
            else:
                failure = e
            continue
        done.append(response)
        ok = 200 <= response.status < 300
        if i == result_at:
            result = response
        elif not ok and step.cleanup:
            notes.append(f"{step.label}: HTTP {response.status}")
        elif not ok:
            failure = StrategyError(f"{step.label}: HTTP {response.status}: "
                                    f"{response.body[:300].decode('utf-8', 'replace')}")
    if result is None:
        raise failure or StrategyError("no response")
    return result, tuple(notes)


@dataclass(frozen=True)
class Checked:
    """One provider's result on the real resume: findings, and (providers
    that return parsed fields) the field-by-field table. Memory only."""

    report: Report
    rows: tuple[Row, ...] = ()
    notes: tuple[str, ...] = ()  # e.g. "delete the upload: HTTP 500"


def deanonymize_row(row: Row, anonymized: Anonymized) -> Row:
    return Row(row.area, row.label, deanonymize_text(row.sent, anonymized),
               deanonymize_text(row.read, anonymized), row.status, row.location)


def check_provider(prepared: Prepared, payload: Payload, anonymized: Anonymized,
                   send: Callable[[HttpRequest], HttpResponse]) -> Checked:
    """Send the reviewed calls, read the response, map it back."""
    response, notes = send_steps(prepared, send)
    strategy = STRATEGIES[prepared.provider.strategy]
    rows: tuple[Row, ...] = ()
    if hasattr(strategy, "compare"):  # built-in: findings + the table
        compared = strategy.compare(prepared.provider, payload, response)
        issues, rows = list(compared.issues), compared.rows
    else:
        issues = strategy.parse_response(prepared.provider, payload, response)
    return Checked(to_report(prepared.provider.id, issues, anonymized),
                   tuple(deanonymize_row(r, anonymized) for r in rows), notes)
