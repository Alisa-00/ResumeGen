"""
perf/trace.py
Opt-in latency tracing for the preview pipeline (stdlib only).

Disabled unless the environment has ``RESUMEGEN_PERF=1`` (or ``enable()`` is
called, e.g. by tools/bench_preview.py). When disabled every call is a cheap
no-op, so instrumentation can stay in the code permanently.

Records are JSON lines appended to ``~/.resume_orchestrator_perf.log``
(override with ``RESUMEGEN_PERF_LOG``) — a per-machine file, never part of the
synced DB — and are also kept in memory for the benchmark to aggregate.

Each record: {"ev": name, "t": start_ns, "dur": ns|None, "tok": int|None, "th": thread}
``tok`` joins all spans of one preview render (StepPreview._regen_token); in
worker threads it is bound with ``bind(token)`` so callees need no extra args.
"""

from __future__ import annotations

import contextvars
import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_enabled: bool = os.environ.get("RESUMEGEN_PERF") == "1"
_token: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "perf_token", default=None
)
_lock = threading.Lock()
_records: list[dict] = []
_log_file = None


def enabled() -> bool:
    return _enabled


def enable(log_to_file: bool = True) -> None:
    """Turn tracing on at runtime (used by the benchmark)."""
    global _enabled, _log_file
    _enabled = True
    if not log_to_file:
        _log_file = False  # sentinel: never open the file


def records() -> list[dict]:
    with _lock:
        return list(_records)


def reset() -> None:
    with _lock:
        _records.clear()


def now_ns() -> int:
    return time.perf_counter_ns()


@contextmanager
def bind(token: int | None) -> Iterator[None]:
    """Attach ``token`` to every record made in this thread inside the block."""
    if not _enabled:
        yield
        return
    reset_tok = _token.set(token)
    try:
        yield
    finally:
        _token.reset(reset_tok)


def mark(name: str, token: int | None = None, **extra) -> None:
    """Record an instant event."""
    if _enabled:
        _emit(name, now_ns(), None, token, extra)


@contextmanager
def span(name: str, token: int | None = None) -> Iterator[None]:
    """Record the duration of the enclosed block."""
    if not _enabled:
        yield
        return
    start = now_ns()
    try:
        yield
    finally:
        _emit(name, start, now_ns() - start, token, None)


def _emit(name: str, t: int, dur: int | None, token: int | None, extra) -> None:
    rec = {
        "ev": name,
        "t": t,
        "dur": dur,
        "tok": token if token is not None else _token.get(),
        "th": threading.current_thread().name,
    }
    if extra:
        rec.update(extra)
    with _lock:
        _records.append(rec)
        _write(rec)


def _write(rec: dict) -> None:
    global _log_file
    if _log_file is False:
        return
    if _log_file is None:
        path = os.environ.get("RESUMEGEN_PERF_LOG") or str(
            Path.home() / ".resume_orchestrator_perf.log"
        )
        try:
            _log_file = open(path, "a", buffering=1, encoding="utf-8")  # noqa: SIM115 - process-lifetime log
        except OSError:
            _log_file = False
            return
    _log_file.write(json.dumps(rec) + "\n")
