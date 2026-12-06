"""
ats/cancel.py
Cooperative cancellation for long checks: the deep tier runs while the user
may start typing again, and its pure-Python work (pdf/read.py, the rules)
competes with the UI thread for the GIL. Inside ``cancel_when(stale)``,
``checkpoint()`` raises Cancelled as soon as ``stale()`` is True; elsewhere
it does nothing. Called between rules (ats.check), every few hundred content
operators (pdf/read.py), and between the deep tier's renders and pages, so
an edit stops it within a few milliseconds.

Per thread (threading.local): a check worker's cancellation never touches
another check. Qt-free, no I/O.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

_local = threading.local()


class Cancelled(Exception):
    """The input changed while the check ran: its result is not wanted."""


@contextmanager
def cancel_when(stale: Callable[[], bool] | None) -> Iterator[None]:
    """Make checkpoint() raise Cancelled in this thread once ``stale()``."""
    previous = getattr(_local, "stale", None)
    _local.stale = stale
    try:
        yield
    finally:
        _local.stale = previous


def checkpoint() -> None:
    """Raise Cancelled if this thread's check is no longer wanted."""
    stale = getattr(_local, "stale", None)
    if stale is not None and stale():
        raise Cancelled
