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
  - the ATS report follows the preview; stale reports are dropped; the settled
    tier refines the report later without dimming the bar; Deep check runs one
    at a time and never applies to a changed state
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
    return step.render_loop.idle()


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
        loop = step.render_loop
        loop._render_timer.stop()
        loop._regenerate()  # render in flight; its result can't land until we spin
        assert loop._render_in_flight
        for word in (" B", " C", " Narwhal"):
            editor.insertPlainText(word)
        assert not loop._render_timer.isActive(), "must wait for the in-flight render"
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


# ── ATS report after the preview ──────────────────────────────────────


def _record_signals(step: StepPreview) -> list[tuple[str, int]]:
    events: list[tuple[str, int]] = []
    loop = step.render_loop
    loop.rendered.connect(lambda token, _r: events.append(("rendered", token)))
    loop.checked.connect(lambda token, _r: events.append(("checked", token)))
    return events


def _settled(step: StepPreview) -> bool:
    return step.render_loop.idle() and not step.render_loop.checking()


def test_preview_arrives_before_report() -> None:
    step, db = _new_step()
    try:
        events = _record_signals(step)
        _editor(step).insertPlainText(" Okapi")
        assert _spin(lambda: _settled(step))
        token = step.render_loop.token
        assert events.index(("rendered", token)) < events.index(("checked", token)), events
        assert step.ats_bar.state() in ("pass", "warn"), step.ats_bar.text()
        assert not step.ats_bar.is_checking()
    finally:
        _close(step, db)


def test_stale_reports_are_dropped() -> None:
    step, db = _new_step()
    try:
        loop = step.render_loop
        events = _record_signals(step)
        editor = _editor(step)
        editor.insertPlainText(" A")
        loop._render_timer.stop()
        loop._regenerate()  # in flight with " A"
        stale = loop.token
        editor.insertPlainText(" B")  # newer state: the " A" render must not be checked
        assert _spin(lambda: _settled(step))
        assert ("rendered", stale) in events
        assert ("checked", stale) not in events, f"stale state was checked: {events}"
        assert events[-1] == ("checked", loop.token), events
        newest = loop.token
        applied = len(events)
        loop._on_checked(newest - 1, step._report)  # an older report arriving late
        assert len(events) == applied, "an older report replaced a newer one"
    finally:
        _close(step, db)


def test_fast_typing_gives_one_final_report_for_latest_state() -> None:
    step, db = _new_step()
    try:
        events = _record_signals(step)
        editor = _editor(step)
        for word in (" one", " two", " three", " four"):
            editor.insertPlainText(word)
            _spin(lambda: False, 3)  # a few ms: renders overlap the typing
        from ui.wizard.sections.contact import ContactEditor
        contact = step.findChildren(ContactEditor)[0]
        contact._fields["email"].setText("")  # the last edit: makes the report fail
        assert _spin(lambda: _settled(step))
        final = step.render_loop.token
        checked = [t for kind, t in events if kind == "checked"]
        assert checked and checked[-1] == final, events
        assert checked.count(final) == 1
        assert step.ats_bar.state() == "fail" and not step.ats_bar.is_checking()
        assert "contact-email" in step._report.rule_ids()
    finally:
        _close(step, db)


# ── settled and deep tiers ────────────────────────────────────────────


def _tier_ids(tier: str) -> set[str]:
    from ats import RULES
    return {r.id for r in RULES if r.tier == tier}


def _record_refined(step: StepPreview) -> list[tuple[str, int, object]]:
    events: list[tuple[str, int, object]] = []
    loop = step.render_loop
    loop.checked.connect(lambda token, r: events.append(("checked", token, r)))
    loop.refined.connect(lambda token, r: events.append(("refined", token, r)))
    loop.deep_running.connect(lambda running: events.append(("deep", int(running), None)))
    return events


def test_settled_report_follows_the_fast_one() -> None:
    step, db = _new_step()
    try:
        events = _record_refined(step)
        _editor(step).insertPlainText(" Quokka")
        assert _spin(lambda: any(e[0] == "refined" for e in events), 15_000), events
        token = step.render_loop.token
        kinds = [(kind, t) for kind, t, _r in events]
        assert kinds.index(("checked", token)) < kinds.index(("refined", token)), kinds
        report = next(r for kind, t, r in events if kind == "refined" and t == token)
        assert _tier_ids("settled") <= set(report.passed_rules) | report.rule_ids()
        assert step._report is report, "the editor shows the merged report"
        assert not step.ats_bar.is_checking(), "the settled tier never dims the bar"
    finally:
        _close(step, db)


def test_change_before_settling_cancels_the_settled_tier() -> None:
    step, db = _new_step()
    try:
        events = _record_refined(step)
        editor = _editor(step)
        editor.insertPlainText(" A")
        assert _spin(lambda: any(e[0] == "checked" for e in events))
        first = step.render_loop.token
        editor.insertPlainText(" B")  # within SETTLE_MS of the fast report
        assert _spin(lambda: any(e[0] == "refined" and e[1] != first for e in events), 15_000)
        refined = [t for kind, t, _r in events if kind == "refined"]
        assert first not in refined, f"a superseded state was refined: {events}"
        assert refined[-1] == step.render_loop.token
    finally:
        _close(step, db)


def test_deep_check_runs_once_and_merges() -> None:
    step, db = _new_step()
    try:
        loop = step.render_loop
        assert _spin(lambda: _settled(step) and loop._current is not None)
        events = _record_refined(step)
        assert loop.deep_check(), "deep check refused on a settled preview"
        assert not loop.deep_check(), "a second deep check started while one runs"
        assert not step.ats_bar.deep_button().isEnabled()
        assert _spin(lambda: not loop.deep_checking(), 30_000), "deep check never finished"
        deep = [r for kind, _t, r in events if kind == "refined"]
        assert deep and _tier_ids("deep") <= set(deep[-1].passed_rules) | deep[-1].rule_ids()
        assert ("deep", 1, None) in events and events[-1][0] in ("refined", "deep")
        assert step.ats_bar.deep_button().isEnabled()
    finally:
        _close(step, db)


def test_deep_check_survives_a_change_meanwhile() -> None:
    step, db = _new_step()
    try:
        loop = step.render_loop
        assert _spin(lambda: _settled(step) and loop._current is not None)
        events = _record_refined(step)
        assert loop.deep_check()
        deep_token = loop._deep_token
        _editor(step).insertPlainText(" Z")  # the deep result is for an old state now
        assert _spin(lambda: not loop.deep_checking() and _settled(step), 30_000)
        assert deep_token not in [t for kind, t, _r in events if kind == "refined"], events
        assert step.ats_bar.deep_button().isEnabled()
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
