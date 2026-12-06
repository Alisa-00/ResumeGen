"""
tests/test_ats_corpus.py
The ATS checker's calibration corpus (QtPdf, offscreen; no pytest).

Run:  uv run python tests/test_ats_corpus.py            # the tests
      uv run python tests/test_ats_corpus.py --table    # + the recall table

Each tests/ats_corpus/<case>/ is a template with a known ATS problem, built
on the built-in template (templates/typst/default/):

  - case.json: ``about``; ``expect`` (rule ids that must fire); optional
    ``patch`` ({file: [[old, new], ...]}, each ``old`` found exactly once in
    the built-in file); optional ``absent: "extended"`` (none of the rules
    added by the extended checker may fire: the precision case) and
    ``layouts`` (layout options to render the case with, one render each).
  - any *.typ: replaces the built-in file of that name.

The sample resume is rendered with the case's files and checked in the fast
and settled tiers (scope "all"). Recall: every expected rule fires.
Precision: the default case, in every listed layout, gets none of the
extended rules.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_tmp = Path(tempfile.mkdtemp(prefix="resumegen-corpus-"))
os.environ["XDG_CACHE_HOME"] = str(_tmp / "cache")  # materialized templates go here

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from ats import RULES, Report  # noqa: E402
from resume.render import check_rendered, render_full  # noqa: E402
from resume.sample import sample_main  # noqa: E402
from templates.files import builtin_files  # noqa: E402
from tests.test_ats import NoNetwork  # noqa: E402

_app = QGuiApplication.instance() or QGuiApplication(sys.argv)
CORPUS = ROOT / "tests" / "ats_corpus"
TODAY = date(2026, 6, 1)

# The rules the extended checker added (docs/plans/ats-checker-extended.md):
# the default template must never trigger them.
EXTENDED = {r.id for r in RULES if r.tier != "fast"} | {
    "hyphenation", "word-boundaries", "section-order"}


# ── cases ────────────────────────────────────────────────────────────────


def case_names() -> list[str]:
    return sorted(p.name for p in CORPUS.iterdir() if (p / "case.json").is_file())


def case_files(name: str) -> tuple[dict, dict[str, str]]:
    """(case.json, the template's files) of a corpus case."""
    folder = CORPUS / name
    case = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    files = builtin_files()
    for path in sorted(folder.glob("*.typ")):
        files[path.name] = path.read_text(encoding="utf-8")
    for file_name, edits in (case.get("patch") or {}).items():
        source = files[file_name]
        for old, new in edits:
            count = source.count(old)
            assert count == 1, f"{name}: patch for {file_name} matches {count}×: {old[:60]!r}"
            source = source.replace(old, new)
        files[file_name] = source
    return case, files


def check_case(files: dict[str, str] | None, layout: dict | None = None) -> Report:
    """The sample resume rendered with ``files`` (None: the built-in source),
    checked in the fast and settled tiers."""
    main = copy.deepcopy(sample_main())
    style = main.setdefault("style", {})
    style["files"] = files
    if layout:
        style["layout"] = {**(style.get("layout") or {}), **layout}
    rendered = render_full(json.dumps(main))
    fast = check_rendered(rendered, today=TODAY)
    return fast.merge(check_rendered(rendered, today=TODAY, tier="settled"))


_results: dict[str, set[str]] = {}


def results(name: str) -> set[str]:
    """Rule ids found for a case (its first layout), computed once."""
    if name not in _results:
        case, files = case_files(name)
        layout = (case.get("layouts") or [None])[0]
        _results[name] = check_case(files, layout).rule_ids()
    return _results[name]


# ── tests ────────────────────────────────────────────────────────────────


def test_corpus_is_well_formed() -> None:
    names = case_names()
    assert len(names) >= 10, names
    assert "default" in names
    known = {r.id for r in RULES}
    for name in names:
        case, _files = case_files(name)  # patches apply exactly once
        assert case.get("about"), name
        unknown = set(case.get("expect") or []) - known
        assert not unknown, f"{name}: unknown rule ids {unknown}"


def test_every_problem_is_found() -> None:
    missed = {}
    for name in case_names():
        case, _files = case_files(name)
        want = set(case.get("expect") or [])
        if want - results(name):
            missed[name] = (sorted(want - results(name)), sorted(results(name)))
    assert not missed, f"(missed, found): {missed}"


def test_default_template_gets_no_extended_finding() -> None:
    case, files = case_files("default")
    assert case.get("absent") == "extended"
    for layout in case.get("layouts") or [{}]:
        for source in (None, files):  # the built-in path, and the same files materialized
            found = check_case(source, layout).rule_ids() & EXTENDED
            assert not found, f"layout {layout}: {sorted(found)}"


def test_corpus_runs_offline() -> None:
    _case, files = case_files("white-text")
    with NoNetwork():
        assert "hidden-text" in check_case(files).rule_ids()


# ── the recall table (docs/perf/preview-baseline.md) ─────────────────────


def table() -> str:
    rows = ["| case | expected | found (extended rules) | recall |", "|---|---|---|---|"]
    for name in case_names():
        case, _files = case_files(name)
        want = set(case.get("expect") or [])
        found = results(name) & EXTENDED
        hit = len(want & results(name))
        recall = f"{hit}/{len(want)}" if want else ("clean" if not found else "FALSE POSITIVE")
        rows.append(f"| {name} | {', '.join(sorted(want)) or '—'} | "
                    f"{', '.join(sorted(found)) or '—'} | {recall} |")
    return "\n".join(rows)


# ── runner ───────────────────────────────────────────────────────────────


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            import traceback
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    if "--table" in sys.argv:
        print("\n" + table())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
