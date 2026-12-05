"""
tests/test_preview_scheduling.py
StepPreview render scheduling and deferred save (PySide6, offscreen; no pytest).

Run:  uv run python tests/test_preview_scheduling.py

  - a change renders on the next event-loop turn (no debounce delay)
  - changes made in one turn collapse into a single render
  - changes made while a render is in flight cause exactly ONE follow-up render,
    and it uses the newest state (latest wins, no queue)
  - the save is deferred until the preview settles, saves what was rendered
    (the resume_doc column), and is flushed immediately when the page is hidden
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QBuffer, QByteArray, QEventLoop, QIODevice, QTimer  # noqa: E402
from PySide6.QtPdf import QPdfDocument  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from db.database import Database  # noqa: E402
from perf import trace  # noqa: E402
from tools.perf_fixtures import build_fixture  # noqa: E402
from ui.wizard.sections.experience import BulletItem  # noqa: E402
from ui.wizard.step_preview import StepPreview  # noqa: E402

_app = QApplication.instance() or QApplication(sys.argv)
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-sched-"))
_count = 0
trace.enable(log_to_file=False)  # render_start events count the renders


# ── helpers ───────────────────────────────────────────────────────────


def _spin(done, timeout_ms: int = 10_000) -> bool:
    """Run a real event loop (releases the GIL like app.exec(); QTest.qWait
    would starve the render worker) until done() or timeout."""
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(5)
    poll.timeout.connect(lambda: done() and loop.quit())
    QTimer.singleShot(timeout_ms, loop.quit)
    poll.start()
    if not done():
        loop.exec()
    poll.stop()
    return done()


def _idle(step: StepPreview) -> bool:
    return not (step._render_in_flight or step._dirty or step._render_timer.isActive())


def _new_step(save_idle_ms: int = 150) -> tuple[StepPreview, Database]:
    global _count
    _count += 1
    fx = build_fixture(_tmp / f"sched-{_count}.db", "typical")
    db = Database(fx.db_path)
    db.connect()
    job = {"profile_id": fx.profile_id, "position_name": "Tester",
           "company_name": "Sched Co", "status_id": db.get_statuses()[0]["id"]}
    step = StepPreview(db, fx.db_path, job)
    step._save_timer.setInterval(save_idle_ms)
    step.show()
    assert _spin(lambda: _idle(step) and step._pdf_bytes is not None), "initial render"
    step._flush_pending_save()  # initial save now, so application_id exists
    assert step.application_id is not None
    return step, db


def _editor(step: StepPreview):
    editor = step.findChildren(BulletItem)[0].edit
    editor.moveCursor(editor.textCursor().MoveOperation.End)
    return editor


def _renders() -> int:
    return sum(1 for r in trace.records() if r["ev"] == "render_start")


def _pdf_text(pdf: bytes) -> str:
    buf = QBuffer()
    buf.setData(QByteArray(pdf))
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    doc = QPdfDocument()
    doc.load(buf)
    return " ".join(doc.getAllText(p).text() for p in range(doc.pageCount()))


def _saved_doc(db: Database, app_id: int) -> str:
    return db.get_application(app_id)["resume_doc"]


def _close(step: StepPreview, db: Database) -> None:
    step.close()
    db.close()


# ── tests ─────────────────────────────────────────────────────────────


def test_change_renders_without_debounce() -> None:
    step, db = _new_step()
    try:
        trace.reset()
        start = trace.now_ns()
        _editor(step).insertPlainText(" Zebracorn")
        assert _spin(lambda: _idle(step) and _renders() == 1)
        first = next(r for r in trace.records() if r["ev"] == "render_start")
        waited_ms = (first["t"] - start) / 1e6
        assert waited_ms < 100, f"render started {waited_ms:.0f} ms after the change"
        assert "Zebracorn" in _pdf_text(step._pdf_bytes)
    finally:
        _close(step, db)


def test_same_turn_changes_collapse() -> None:
    step, db = _new_step()
    try:
        trace.reset()
        editor = _editor(step)
        for ch in "Quokka":  # all within one event-loop turn
            editor.insertPlainText(ch)
        assert _spin(lambda: _idle(step))
        assert _renders() == 1, f"{_renders()} renders for one turn of changes"
        assert "Quokka" in _pdf_text(step._pdf_bytes)
    finally:
        _close(step, db)


def test_changes_during_render_give_one_followup_with_latest_state() -> None:
    step, db = _new_step()
    try:
        trace.reset()
        editor = _editor(step)
        editor.insertPlainText(" A")
        step._render_timer.stop()
        step._regenerate()  # render in flight; its result can't land until we spin
        assert step._render_in_flight
        for word in (" B", " C", " Narwhal"):
            editor.insertPlainText(word)
        assert not step._render_timer.isActive(), "must wait for the in-flight render"
        assert _spin(lambda: _idle(step))
        assert _renders() == 2, f"expected 1 follow-up render, got {_renders() - 1}"
        assert "Narwhal" in _pdf_text(step._pdf_bytes)
    finally:
        _close(step, db)


def test_save_is_deferred_and_saves_rendered_state() -> None:
    step, db = _new_step(save_idle_ms=300)
    try:
        app_id = step.application_id
        before = _saved_doc(db, app_id)
        _editor(step).insertPlainText(" Axolotl")
        assert _spin(lambda: _idle(step))
        assert step._save_timer.isActive(), "save should wait for the idle period"
        assert _saved_doc(db, app_id) == before, "saved before idle period"
        assert _spin(lambda: not step._save_timer.isActive(), 3000)
        saved = _saved_doc(db, app_id)
        assert "Axolotl" in saved, "edit not saved to resume_doc"
    finally:
        _close(step, db)


def test_hide_flushes_pending_save() -> None:
    step, db = _new_step(save_idle_ms=60_000)
    try:
        app_id = step.application_id
        _editor(step).insertPlainText(" Pangolin")
        assert _spin(lambda: _idle(step))
        assert step._save_timer.isActive()
        step.hide()  # leaving the page / closing the window
        assert not step._save_timer.isActive()
        assert step.application_id == app_id
        assert "Pangolin" in _saved_doc(db, app_id), "edit not flushed to resume_doc"
    finally:
        _close(step, db)


# ── runner ────────────────────────────────────────────────────────────


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
