"""
tools/bench_preview.py
Preview-pipeline benchmark: per-stage latency vs. the real-time budget.

  QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py \
      [--fixture typical large] [--runs 50] \
      [--cprofile] [--typing] [--json out.json] [--no-fail]

Modes
  default    Calls generate_resume_pdf_for_app() N times on a synthetic
             fixture, changing one bullet each run (like a keystroke; identical
             input would let Typst's memoization cheat), and reports the
             spans recorded by perf/trace.py: p50/p95/max, cold vs warm.
  --cprofile Top 30 functions (tottime) across 20 warm renders.
  --typing   Drives a real StepPreview: types into a bullet editor at
             8 chars/s and measures keypress → preview painted, per-stage
             breakdown, and UI event-loop lag (GIL stalls → typing stutter).

Exits 1 if any budget (docs/perf/preview-baseline.md, Phase 1) is missed,
unless --no-fail.
"""

from __future__ import annotations

import argparse
import cProfile
import json
import pstats
import statistics
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from perf import trace  # noqa: E402
from tools.perf_fixtures import SIZES, build_fixture  # noqa: E402

MS = 1_000_000  # ns per ms
TYPING_INTERVAL_MS = 125  # 8 chars/s
LARGE_FACTOR = 1.5  # the large fixture may use 1.5x the budget

# Phase 1 budget (ms), typical fixture.
BUDGET_STAGES = {
    "coalesce_wait": 16,
    "get_state": 3,
    "data": 5,  # db_connect + get_resume_data + assemble + template
    "engine": 60,
    "handoff_load": 6,  # worker done -> QPdfDocument loaded
    "paint": 10,
}
BUDGET_E2E_P95 = 100
BUDGET_LOOP_LAG_MAX = 16


# ── stats helpers ────────────────────────────────────────────────────


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(p / 100 * (len(ordered) - 1))))
    return ordered[idx]


def summarize(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": pct(values, 50),
        "p95": pct(values, 95),
        "max": max(values) if values else float("nan"),
        "mean": statistics.fmean(values) if values else float("nan"),
    }


def by_token(recs: list[dict]) -> dict[int, dict[str, dict]]:
    """{token: {event: record}} (last record wins for repeated events)."""
    out: dict[int, dict[str, dict]] = defaultdict(dict)
    for r in recs:
        if r["tok"] is not None:
            out[r["tok"]][r["ev"]] = r
    return out


def dur_ms(ev: dict[str, dict], name: str) -> float:
    rec = ev.get(name)
    return rec["dur"] / MS if rec and rec["dur"] is not None else 0.0


def budget_for(stage: str, size: str) -> float:
    base = BUDGET_STAGES[stage]
    return base * LARGE_FACTOR if size == "large" else base


# ── headless stage benchmark ─────────────────────────────────────────


def _keystroke_kwargs(fx, i: int) -> dict:
    """Simulate the i-th keystroke: one bullet override grows by one char."""
    kwargs = dict(fx.gen_kwargs)
    first_job = next(iter(fx.gen_kwargs["included_bullets_map"].values()))
    kwargs["bullet_overrides"] = {first_job[0]: "Edited bullet " + "x" * i}
    return kwargs


def bench_stages(size: str, runs: int, workdir: Path) -> dict:
    from resume.generator import generate_resume_pdf_for_app

    fx = build_fixture(workdir / f"stages-{size}.db", size)
    trace.reset()
    for i in range(runs + 1):  # token 0 = cold
        with trace.bind(i), trace.span("total"):
            generate_resume_pdf_for_app(
                fx.db_path, fx.profile_id, **_keystroke_kwargs(fx, i)
            )
    toks = by_token(trace.records())

    def stage_rows(tokens: list[int]) -> dict[str, list[float]]:
        rows: dict[str, list[float]] = defaultdict(list)
        for t in tokens:
            ev = toks[t]
            rows["db_connect"].append(dur_ms(ev, "db_connect"))
            rows["get_resume_data"].append(dur_ms(ev, "get_resume_data"))
            rows["assemble"].append(
                dur_ms(ev, "assemble") - dur_ms(ev, "get_resume_data")
            )
            rows["template_render"].append(dur_ms(ev, "template_render"))
            rows["engine"].append(dur_ms(ev, "engine"))
            rows["data"].append(
                dur_ms(ev, "db_connect") + dur_ms(ev, "assemble")
                + dur_ms(ev, "template_render")
            )
            rows["total"].append(dur_ms(ev, "total"))
        return rows

    warm = {k: summarize(v) for k, v in stage_rows(list(range(1, runs + 1))).items()}
    cold = {k: v[0] for k, v in stage_rows([0]).items()}
    checks = {
        stage: (warm[stage]["p95"], budget_for(stage, size))
        for stage in ("data", "engine")
    }
    return {"fixture": size, "runs": runs,
            "warm": warm, "cold": cold, "checks": checks}


def print_stages(res: dict) -> None:
    print(f"\n### {res['fixture']}  "
          f"({res['runs']} warm runs, ms)\n")
    print("| stage | cold | p50 | p95 | max |")
    print("|---|---:|---:|---:|---:|")
    for stage, s in res["warm"].items():
        print(f"| {stage} | {res['cold'][stage]:.1f} | {s['p50']:.1f} "
              f"| {s['p95']:.1f} | {s['max']:.1f} |")
    print_checks(res["checks"])


def print_checks(checks: dict) -> None:
    print("\n| budget check | p95 / max (ms) | budget (ms) | result |")
    print("|---|---:|---:|---|")
    for name, (value, budget) in checks.items():
        ok = "PASS" if value <= budget else "FAIL"
        print(f"| {name} | {value:.1f} | {budget:.0f} | {ok} |")


def failed(checks: dict) -> bool:
    return any(value > budget for value, budget in checks.values())


# ── cProfile ─────────────────────────────────────────────────────────


def profile_engine(size: str, workdir: Path) -> None:
    from resume.generator import generate_resume_pdf_for_app

    fx = build_fixture(workdir / f"prof-{size}.db", size)
    generate_resume_pdf_for_app(fx.db_path, fx.profile_id, **fx.gen_kwargs)
    prof = cProfile.Profile()
    prof.enable()
    for i in range(1, 21):
        generate_resume_pdf_for_app(fx.db_path, fx.profile_id,
                                    **_keystroke_kwargs(fx, i))
    prof.disable()
    print(f"\n### cProfile {size}: top 30 by tottime (20 renders)\n")
    print("```")
    pstats.Stats(prof).sort_stats("tottime").print_stats(30)
    print("```")


# ── typing benchmark (real StepPreview) ──────────────────────────────


def _run_loop_until(done, timeout_ms: int, tick=None, tick_ms: int = 20) -> None:
    """Spin a real QEventLoop (which releases the GIL like app.exec()) until
    done() is true. Never use QTest.qWait here: PySide holds the GIL while it
    sleeps, starving the render worker thread ~50x and skewing every number."""
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(tick_ms)

    def on_tick() -> None:
        if tick is not None:
            tick()
        if done():
            loop.quit()

    timer.timeout.connect(on_tick)
    QTimer.singleShot(timeout_ms, loop.quit)
    timer.start()
    loop.exec()
    timer.stop()


def bench_typing(size: str, chars: int, interval_ms: int, workdir: Path) -> dict:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from db.database import Database
    from perf.qt_probe import EventLoopLagProbe
    from ui.wizard.step_preview import StepPreview, _BulletSubItem

    app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
    fx = build_fixture(workdir / f"typing-{size}-{interval_ms}.db", size)
    db = Database(fx.db_path)
    db.connect()
    job = {"profile_id": fx.profile_id, "position_name": "Bench",
           "company_name": "Bench Co", "status_id": 1}
    step = StepPreview(db, fx.db_path, job)
    step.resize(1400, 900)
    step.show()

    def idle() -> bool:
        return not (step._render_in_flight or step._dirty
                    or step._render_timer.isActive() or step._save_timer.isActive())

    def settle() -> None:
        _run_loop_until(lambda: False, 100)  # let the render timer arm
        _run_loop_until(idle, 30_000)
        _run_loop_until(lambda: False, 300)  # let the last paint land

    settle()  # initial render + save
    editor = step.findChildren(_BulletSubItem)[0].edit
    editor.setFocus()
    editor.moveCursor(editor.textCursor().MoveOperation.End)

    trace.reset()
    probe = EventLoopLagProbe()
    probe.start()
    typed = [0]

    def type_one() -> None:
        if typed[0] < chars:
            QTest.keyClick(editor, "abcdefghij"[typed[0] % 10],
                           Qt.KeyboardModifier.NoModifier)
            typed[0] += 1

    _run_loop_until(lambda: typed[0] >= chars, chars * interval_ms * 4,
                    tick=type_one, tick_ms=interval_ms)
    settle()
    probe.stop()

    result = _typing_metrics(trace.records(), size)
    result.update(fixture=size, chars=chars, interval_ms=interval_ms)
    step.close()
    db.close()
    return result


def _typing_metrics(recs: list[dict], size: str) -> dict:
    keys = sorted(r["t"] for r in recs if r["ev"] == "key")
    toks = by_token(recs)
    fires = sorted((ev["render_start"]["t"], t) for t, ev in toks.items()
                   if "render_start" in ev)
    paint_ev = "first_paint"
    if not any(paint_ev in ev for ev in toks.values()):
        paint_ev = "doc_ready"  # platform without paint events

    # Keypress -> first paint of the first render that started after it.
    e2e = []
    for tk in keys:
        for tf, tok in fires:
            if tf > tk and paint_ev in toks[tok]:
                e2e.append((toks[tok][paint_ev]["t"] - tk) / MS)
                break

    stages: dict[str, list[float]] = defaultdict(list)
    for tf, tok in fires:
        ev = toks[tok]
        if "engine" not in ev or "ui_recv" not in ev:
            continue
        prior = [k for k in keys if k < tf]
        if prior:
            stages["coalesce_wait"].append((tf - prior[-1]) / MS)
        stages["get_state"].append(dur_ms(ev, "get_state"))
        if "worker_start" in ev:
            ready = ev["get_state"]["t"] + ev["get_state"]["dur"]
            stages["pool_wait"].append((ev["worker_start"]["t"] - ready) / MS)
        stages["data"].append(dur_ms(ev, "db_connect") + dur_ms(ev, "assemble")
                              + dur_ms(ev, "template_render"))
        stages["engine"].append(dur_ms(ev, "engine"))
        engine_end = ev["engine"]["t"] + ev["engine"]["dur"]
        if "doc_ready" in ev:
            stages["handoff_load"].append((ev["doc_ready"]["t"] - engine_end) / MS)
        if "first_paint" in ev and "doc_ready" in ev:
            stages["paint"].append(
                (ev["first_paint"]["t"] - ev["doc_ready"]["t"]) / MS)

    # Saves are deferred (SAVE_IDLE_MS), so they are not tied to a render.
    stages["save (deferred)"] = [r["dur"] / MS for r in recs if r["ev"] == "save"]
    lags = [r["lag_ns"] / MS for r in recs if r["ev"] == "loop_lag"]
    lag_max = max(lags) if lags else 0.0
    checks = {"e2e keypress->paint (p95)":
              (pct(e2e, 95), BUDGET_E2E_P95 * (LARGE_FACTOR if size == "large" else 1)),
              "event-loop lag (max)": (lag_max, BUDGET_LOOP_LAG_MAX)}
    for stage in BUDGET_STAGES:
        if stages.get(stage):
            checks[f"{stage} (p95)"] = (pct(stages[stage], 95), budget_for(stage, size))
    return {
        "keys": len(keys), "renders": len(fires), "paint_event": paint_ev,
        "e2e": summarize(e2e),
        "stages": {k: summarize(v) for k, v in stages.items()},
        "loop_lag": {"ticks_over_2ms": len(lags), "max": lag_max,
                     "over_16ms": sum(1 for x in lags if x > 16)},
        "checks": checks,
    }


def print_typing(res: dict) -> None:
    print(f"\n### typing: {res['fixture']}  "
          f"({res['keys']} keys every {res['interval_ms']} ms, "
          f"{res['renders']} renders, end = {res['paint_event']})\n")
    print("| metric | n | p50 | p95 | max |")
    print("|---|---:|---:|---:|---:|")
    rows = {"**keypress -> painted**": res["e2e"], **res["stages"]}
    for name, s in rows.items():
        print(f"| {name} | {s['n']} | {s['p50']:.1f} | {s['p95']:.1f} | {s['max']:.1f} |")
    lag = res["loop_lag"]
    print(f"\nEvent-loop lag: max {lag['max']:.1f} ms, "
          f"{lag['over_16ms']} ticks > 16 ms (frame drops)")
    print_checks(res["checks"])


# ── main ─────────────────────────────────────────────────────────────


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fixture", nargs="+", default=list(SIZES), choices=list(SIZES))
    ap.add_argument("--runs", type=int, default=50)
    ap.add_argument("--cprofile", action="store_true")
    ap.add_argument("--typing", action="store_true")
    ap.add_argument("--chars", type=int, default=40, help="keys typed in --typing")
    ap.add_argument("--interval", type=int, nargs="+", default=[TYPING_INTERVAL_MS],
                    help="ms between keys in --typing (125 = 8 chars/s burst; "
                         "50 = 20 chars/s stress)")
    ap.add_argument("--json", type=Path, help="write raw results here")
    ap.add_argument("--no-fail", action="store_true")
    args = ap.parse_args()

    trace.enable(log_to_file=False)
    workdir = Path(tempfile.mkdtemp(prefix="resumegen-bench-"))
    results, any_failed = [], False
    for size in args.fixture:
        res = bench_stages(size, args.runs, workdir)
        print_stages(res)
        any_failed |= failed(res["checks"])
        results.append(res)
        if args.cprofile:
            profile_engine(size, workdir)
        if args.typing:
            for interval in args.interval:
                tres = bench_typing(size, args.chars, interval, workdir)
                print_typing(tres)
                any_failed |= failed(tres["checks"])
                results.append(tres)
    if args.json:
        args.json.write_text(json.dumps(results, indent=2))
    return 1 if any_failed and not args.no_fail else 0


if __name__ == "__main__":
    sys.exit(main())
