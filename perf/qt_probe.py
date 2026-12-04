"""
perf/qt_probe.py
Qt-side probes for perf/trace.py. Only installed when tracing is enabled.

  EventLoopLagProbe  — a 5 ms timer that records how late it fires ("loop_lag"
                       events, value in ns). Late = the UI thread was busy or
                       starved of the GIL, i.e. typing would stutter.
  FirstPaintWatcher  — records "first_paint" the first time a widget paints
                       after arm(token) — the moment a new preview is visible.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QTimer

from perf import trace

LAG_INTERVAL_MS = 5
LAG_REPORT_NS = 2_000_000  # only record ticks that are >2 ms late


class EventLoopLagProbe(QObject):
    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(LAG_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)
        self._last: int | None = None
        self.max_lag_ns: int = 0

    def start(self) -> None:
        self._last = trace.now_ns()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        now = trace.now_ns()
        if self._last is not None:
            lag = now - self._last - LAG_INTERVAL_MS * 1_000_000
            if lag > LAG_REPORT_NS:
                trace.mark("loop_lag", lag_ns=lag)
            self.max_lag_ns = max(self.max_lag_ns, lag)
        self._last = now


class FirstPaintWatcher(QObject):
    def __init__(self, target: QObject, parent: QObject | None = None):
        super().__init__(parent)
        self._token: int | None = None
        self._armed = False
        target.installEventFilter(self)

    def arm(self, token: int | None) -> None:
        self._token = token
        self._armed = True

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if self._armed and event.type() == QEvent.Type.Paint:
            self._armed = False
            # Mark after the paint has actually run, not before.
            QTimer.singleShot(0, lambda t=self._token: trace.mark("first_paint", t))
        return False
