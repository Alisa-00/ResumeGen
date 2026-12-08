"""
ui/render_loop.py
Live-preview scheduling shared by the resume and template editors.

A change renders on the next event-loop turn (so the several signals one edit
can emit collapse into one render). While a render is in flight, further
changes only mark the state dirty; when it finishes, one more render runs with
the newest state (latest wins, never a queue).

The preview comes first, then the ATS report:
  1. A render task runs render_full(main_json) -> ``rendered(token, Rendered)``.
     The UI loads the PDF; the next render may start right away.
  2. CHECK_DELAY_MS later, and only if no change was requested since that
     render took its state, a check task runs check_rendered(...) ->
     ``checked(token, Report)``. Otherwise nothing: a newer render brings a
     newer report. The check is a separate task started after the preview has
     loaded and painted, not the tail of the render task: QtPdf's text
     extraction holds the GIL through each call (and PDFium's global lock), so
     overlapping the UI thread's load and paint of the same PDF delays them.
  3. SETTLE_MS after that report, if still nothing changed, the settled tier
     (ats/__init__.py: the PDF reader, geometry, the simulated parser) runs
     as one more task and ``refined(token, fast + settled)`` is emitted.
  4. Right after, if still nothing changed and the resume has at most
     DEEP_MAX_PAGES pages, the deep tier (variant renders, rasters:
     resume/fixtures.py) runs as a last task and emits
     ``refined(token, fast + settled + deep)``. An edit stops it at the next
     render, check or raster page (StaleCheck). Longer resumes skip it: its
     QtPdf calls hold the GIL and PDFium's lock, and on 4 pages (~0.7 s) the
     UI stalled 30-50 ms.
  Neither later tier dims the bar: ``checking()`` is about the fast report.
Reports older than one already applied are dropped. A render error emits
``failed(token, message)``. The workers open no database connection.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QThreadPool, QTimer, Signal

from ats import Report
from perf import trace
from resume.fixtures import StaleCheck
from resume.render import check_rendered, checked_page_count, render_full

COALESCE_MS = 0
# After a preview is handed to the UI: let it load and paint before the ATS
# check competes for the GIL. Edits within this time skip the check.
CHECK_DELAY_MS = 25
# The settled tier waits for typing to pause: its pure-Python work holds the GIL.
SETTLE_MS = 400
# The deep tier runs automatically only up to this many pages (see step 4).
DEEP_MAX_PAGES = 2


class _Latest:
    """The newest change number. Written by the UI thread, read by workers
    (an int attribute read is atomic in CPython); a plain object, so a worker
    never touches a QObject that may be gone."""

    __slots__ = ("change",)

    def __init__(self) -> None:
        self.change = 0


class _Sig(QObject):
    rendered = Signal(int, object)
    checked = Signal(int, object)  # ats.Report, or the Exception the check raised
    failed = Signal(int, str)
    finished = Signal()


class _Task(QRunnable):
    """Render one state."""

    def __init__(self, main_json: str, token: int):
        super().__init__()
        self.main_json = main_json
        self.token = token
        self.sigs = _Sig()

    def run(self) -> None:
        trace.mark("worker_start", self.token)
        try:
            with trace.bind(self.token):
                rendered = render_full(self.main_json)
        except Exception as e:  # noqa: BLE001 - any render error goes to the UI
            self.sigs.failed.emit(self.token, str(e))
        else:
            self.sigs.rendered.emit(self.token, rendered)
        self.sigs.finished.emit()


class _CheckTask(QRunnable):
    """Check one rendered state, unless a newer change came in meanwhile."""

    def __init__(self, rendered: object, token: int, change: int, latest: _Latest, scope: str,
                 tier: str = "fast"):
        super().__init__()
        self.rendered = rendered
        self.token = token
        self.change = change
        self.latest = latest
        self.scope = scope
        self.tier = tier
        self.sigs = _Sig()

    def run(self) -> None:
        if self.latest.change == self.change:  # still the newest state
            try:
                span = trace.span(f"ats_{self.tier}", self.token) if self.tier != "fast" \
                    else contextlib.nullcontext()
                with trace.bind(self.token), span:
                    report: object = check_rendered(self.rendered, self.scope,
                                                    tier=self.tier, stale=self._stale)
            except StaleCheck:
                report = None  # edited meanwhile: the caller drops it
            except Exception as e:  # noqa: BLE001 - a checker failure never breaks the preview
                print(f"[ATS] check failed: {type(e).__name__}: {e}", file=sys.stderr)
                report = e
            _emit(self.sigs.checked, self.token, report)
        elif self.tier != "fast":
            _emit(self.sigs.checked, self.token, None)  # skipped: the caller still hears back
        _emit(self.sigs.finished)

    def _stale(self) -> bool:
        return self.latest.change != self.change


def _emit(signal, *args) -> None:
    """Emit from a worker; the app may be shutting down (its signal objects
    already deleted) while a later-tier check finishes."""
    try:
        signal.emit(*args)
    except RuntimeError as e:
        if "deleted" not in str(e):
            raise


class RenderLoop(QObject):
    started = Signal(int)  # (token) a render task was started: dim the last report now
    rendered = Signal(int, object)  # (token, resume.render.Rendered)
    checked = Signal(int, object)  # (token, ats.Report | Exception)
    refined = Signal(int, object)  # (token, ats.Report): the report plus a later tier's
    failed = Signal(int, str)  # (token, error text)

    def __init__(self, get_main_json: Callable[[], str], scope: str = "all", parent=None,
                 check: bool = True):
        super().__init__(parent)
        self._get_main_json = get_main_json
        self.scope = scope
        self._check = check  # False: preview only (the online check's outgoing copy)
        self._latest = _Latest()
        # Gone or quitting: in-flight checks see a newer change and stop (the
        # deep tier between two renders). The lambdas hold only the _Latest.
        latest = self._latest
        self.destroyed.connect(lambda *_: setattr(latest, "change", latest.change + 1))
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(lambda: setattr(latest, "change", latest.change + 1))
        self._render_in_flight = False
        self._dirty = False
        self._regen_token = 0
        self._render_change = 0  # the change number the in-flight render took
        self._report_token = 0  # newest token whose report (or failure) was applied
        self._check_pending = False
        self._active_tasks: set[QRunnable] = set()
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(COALESCE_MS)
        self._render_timer.timeout.connect(self._regenerate)
        self._pending_check: tuple[object, int, int] | None = None  # (rendered, token, change)
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(CHECK_DELAY_MS)
        self._check_timer.timeout.connect(self._start_check)
        self._last_rendered: tuple[object, int, int] | None = None  # (rendered, token, change)
        self._current: tuple[int, Report] | None = None  # newest state's report so far
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(SETTLE_MS)
        self._settle_timer.timeout.connect(self._start_settled)

    # ── state ─────────────────────────────────────────────────────────

    @property
    def dirty(self) -> bool:
        return self._dirty

    @property
    def token(self) -> int:
        """The newest render's token (perf trace id)."""
        return self._regen_token

    def idle(self) -> bool:
        """No render running, scheduled or owed to a change."""
        return not (self._render_in_flight or self._dirty or self._render_timer.isActive())

    def busy(self) -> bool:
        return not self.idle()

    def checking(self) -> bool:
        """The report for the newest state has not arrived yet."""
        return self._check_pending

    # ── scheduling ────────────────────────────────────────────────────

    def request(self) -> None:
        """Called on any edit. Renders as soon as no render is in flight."""
        trace.mark("key", busy=self._render_in_flight)
        self._latest.change += 1
        self._dirty = True
        self._check_pending = self._check
        self._settle_timer.stop()
        self._current = None
        if not self._render_in_flight and not self._render_timer.isActive():
            self._render_timer.start()

    def _regenerate(self) -> None:
        self._dirty = False
        self._render_in_flight = True
        self._regen_token += 1
        token = self._regen_token
        trace.mark("render_start", token)
        with trace.span("get_state", token):
            main_json = self._get_main_json()
        self._render_change = self._latest.change
        task = _Task(main_json, token)
        task.sigs.rendered.connect(lambda t, r, c=self._render_change: self._on_rendered(t, r, c))
        task.sigs.failed.connect(self._on_failed)
        self._start(task)
        self.started.emit(token)  # after the start: UI work here overlaps the compile

    def _start(self, task: QRunnable) -> None:
        """Run ``task`` on the pool, referenced until it is finished."""
        self._active_tasks.add(task)
        task.sigs.finished.connect(lambda t=task: self._active_tasks.discard(t))
        QThreadPool.globalInstance().start(task)

    def _render_next_if_dirty(self) -> None:
        if self._dirty:
            self._render_timer.start()

    def _on_rendered(self, token: int, rendered: object, change: int) -> None:
        trace.mark("ui_recv", token)
        self._render_in_flight = False
        self._last_rendered = (rendered, token, change)
        self.rendered.emit(token, rendered)  # the preview loads the PDF here
        if self._check and self._latest.change == change:  # no newer edit: check it soon
            self._pending_check = (rendered, token, change)
            self._check_timer.start()
        self._render_next_if_dirty()

    def _start_check(self) -> None:
        pending, self._pending_check = self._pending_check, None
        if pending is None:
            return
        rendered, token, change = pending
        if self._latest.change != change:
            return  # edited meanwhile: the newer render brings the report
        check = _CheckTask(rendered, token, change, self._latest, self.scope)
        check.sigs.checked.connect(self._on_checked)
        self._start(check)

    def _on_failed(self, token: int, message: str) -> None:
        self._render_in_flight = False
        if token >= self._report_token:
            self._report_token = token
            self._check_pending = self._check and (self._dirty or token != self._regen_token)
        self.failed.emit(token, message)
        self._render_next_if_dirty()

    def _on_checked(self, token: int, report: object) -> None:
        if token < self._report_token:
            return  # a newer report (or failure) is already shown
        self._report_token = token
        self._check_pending = self._dirty or token != self._regen_token
        self.checked.emit(token, report)
        if isinstance(report, Report) and self._is_current(token):
            self._current = (token, report)
            self._settle_timer.start()

    # ── later tiers ───────────────────────────────────────────────────

    def _is_current(self, token: int) -> bool:
        """``token`` is the newest rendered state and nothing changed since."""
        last = self._last_rendered
        return (last is not None and last[1] == token and token == self._regen_token
                and self._latest.change == last[2] and not self._dirty)

    def _start_tier(self, tier: str, done: Callable[[int, object], object]) -> bool:
        if self._last_rendered is None or self._current is None:
            return False
        rendered, token, change = self._last_rendered
        if not self._is_current(token) or self._current[0] != token:
            return False
        task = _CheckTask(rendered, token, change, self._latest, self.scope, tier)
        task.sigs.checked.connect(done)
        self._start(task)
        return True

    def _start_settled(self) -> None:
        self._start_tier("settled", self._on_settled)

    def _on_settled(self, token: int, report: object) -> None:
        if self._on_tier_done(token, report) and self._deep_fits():
            self._start_tier("deep", self._on_tier_done)

    def _deep_fits(self) -> bool:
        """The newest rendered resume is short enough for the deep tier."""
        if self._last_rendered is None:
            return False
        pages = checked_page_count(self._last_rendered[0])
        return pages is not None and pages <= DEEP_MAX_PAGES

    def _on_tier_done(self, token: int, report: object) -> bool:
        """A settled or deep report: merged into the shown one if still
        current (True), else dropped."""
        if not isinstance(report, Report) or self._current is None or \
                self._current[0] != token or not self._is_current(token):
            return False
        merged = self._current[1].merge(report)
        self._current = (token, merged)
        self.refined.emit(token, merged)
        return True
