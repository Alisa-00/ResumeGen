# AGENTS.md - ResumeGen Development Guide

This file provides guidelines for agents working on the ResumeGen codebase.

## Project Overview

ResumeGen is a PySide6 desktop application that lets users maintain a master database of their work experience, education, projects, and skills, then generate tailored resumes for each job application.

- **UI Framework**: PySide6 (Qt for Python)
- **Database**: SQLite (local, private storage)
- **Templating / PDF Generation**: Typst via `typst-py` (built-in template in
  `templates/typst/default/`; user templates can carry their own source)
- **ATS checker**: local, offline checks on every rendered PDF (`ats/`)

---

## Running the Application

```bash
# Install dependencies
pip install -r requirements.txt

# Run the application
python main.py
```

## Build/Lint/Test Commands

```bash
uv run python tests/test_sync.py              # sync (no PySide6 needed)
uv run python tests/test_clone.py             # application cloning
uv run python tests/test_resume_doc.py        # resume document: loader, reset, promote, refresh, 1.0 migration
uv run python tests/test_resume_doc_parity.py # new + migrated docs render the pre-1.0 view models (tests/golden/)
uv run python tests/test_pdf_correctness.py   # PDF output, incl. margins; default PDF byte-identical (tests/golden/)
uv run python tests/test_preview_scheduling.py  # preview render/save scheduling
uv run python tests/test_entry_points.py      # wizard: new / open / clone, item controls, refresh
uv run python tests/test_matrix.py --quiet    # edge-value matrix: every call x happy/zero/null/min/max
uv run python tests/test_matrix_ui.py --quiet # same for user actions (Qt, offscreen)
uv run python tests/test_ats.py               # ATS rules, report, offline guard (no Qt)
uv run python tests/test_ats_pdf.py           # ATS checker on rendered PDFs (QtPdf, offscreen)
uv run python tests/test_pdf_reader.py        # pdf/read.py: Typst output, operators, damaged input
uv run python tests/test_ats_corpus.py        # crafted bad templates, all tiers: recall + precision (--table)
uv run python tests/test_template_editor.py   # template editor (offscreen)
uv run python tests/test_anonymize.py           # online checks: anonymizer, free-text PII, outgoing copy
uv run python tests/test_ats_online.py       # online checks: config, strategies, leak scan, transport (loopback)
uv run python tests/test_ats_online_ui.py    # online checks: editor button, review / send gate, settings
uv run python tests/test_test_sandbox.py     # tools/test_sandbox.py: copy, isolation, real files untouched
```

### Adding Tests (Recommended)

If you add tests in the future:

```bash
# pytest
pip install pytest pytest-qt
pytest                          # run all tests
pytest tests/test_database.py   # run specific test file
pytest -k test_name             # run tests matching pattern
```

### Code Quality Tools (Recommended)

```bash
# Install
pip install ruff black mypy

# Lint with ruff
ruff check .

# Format with black
black .

# Type check with mypy
mypy .
```

---

## Code Style Guidelines

### General Principles

- Use Python 3.10+ syntax and features
- Use `from __future__ import annotations` for forward reference type hints
- Keep functions focused and small (under 50 lines when possible)
- Use descriptive variable names - avoid single letters except in tight loops
- Document public APIs with docstrings; private methods may skip docstrings

### Imports

```python
# Standard library first, then third-party, then local
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout

from db.database import Database
from ui.views.contact import ContactView
from ui.widgets import section_title, primary_btn
```

- Sort imports alphabetically within each group
- Use explicit relative imports for local modules (`from db.database import Database`)
- Avoid wildcard imports (`from x import *`)

### Type Hints

```python
# Use Python 3.10+ union syntax
def fetch_one(self, sql: str, params: tuple = ()) -> dict | None:
    ...

# Class attributes need type annotations
class ContactView(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db: Database = db
        self._website_rows: list[_WebsiteRow] = []
```

- Always provide return types for functions/methods
- Use `dict | None` not `Optional[dict]`
- Use `list[dict]` not `List[dict]`
- Type private methods if they are complex or public-facing

### Naming Conventions

| Element | Convention | Example |
|---------|------------|---------|
| Modules | snake_case | `database.py`, `resume_generator.py` |
| Classes | PascalCase | `Database`, `ContactView`, `_WebsiteRow` |
| Functions/methods | snake_case | `get_contact()`, `_build_ui()` |
| Private methods | leading underscore | `_save()`, `_load()` |
| Constants | UPPER_SNAKE_CASE | `SCHEMA_SQL` |
| Database columns | snake_case | `organization_name`, `is_ongoing` |
| UI widget variables | descriptive with prefix | `self.f_name`, `self._nav`, `self._main_stack` |

### Function Organization

1. Type hints on all functions
2. Keep functions under 60 lines
3. Extract helper functions when logic repeats
4. Database class: group methods by concern (lifecycle, helpers, contact, experience, etc.)

### Error Handling

```python
# For expected errors (column missing, etc.), handle gracefully
try:
    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")
except sqlite3.OperationalError as e:
    if "duplicate column name" in str(e).lower():
        pass  # expected - column already exists
    else:
        raise

# For unexpected errors, raise with context
raise RuntimeError(f"[MIGRATE] Unexpected error adding {table}.{column}: {e}") from e

# For database errors
except sqlite3.DatabaseError as e:
    raise RuntimeError(f"[MIGRATE] Database error: {e}") from e
```

- Never silently swallow exceptions unless explicitly expected
- Provide context in error messages (what operation failed)
- Use `from e` to preserve the original traceback

### Database Patterns

```python
# Connection lifecycle
db = Database(db_path)
db.connect()
try:
    # work with db
    db.execute(...)
finally:
    db.close()

# Always use parameterized queries - never f-strings for SQL
self.conn.execute("SELECT * FROM table WHERE id=?", (id,))

# Use fetch_one/fetch_all helpers (see db/database.py)
def fetch_one(self, sql: str, params: tuple = ()) -> dict | None:
    cur = self.conn.execute(sql, params)
    row = cur.fetchone()
    return dict(row) if row else None
```

### UI/PySide6 Patterns

```python
# Main window pattern
class AppWindow(QMainWindow):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._build_ui()

    def _build_ui(self):
        ...

# Use signals for communication between threads
from PySide6.QtCore import Signal, QThreadPool, QRunnable

class _Signals(QObject):
    finished = Signal(object)
    error = Signal(str)

# Worker threads for long-running operations (PDF generation)
# Must create separate Database connection in worker thread
# Use WAL mode in Database for thread-safe concurrent reads
```

### File Structure

```
resumegen/
├── main.py              # Entry point, app initialization
├── db/
│   ├── database.py      # SQLite interface
│   └── migrations/      # one-off migrations (m1_resume_doc: 0.x overrides → resume_doc)
├── ats/                 # ATS checker: Qt-free, no I/O, no network (see "ATS checker")
│   ├── __init__.py      # check(inp) -> Report
│   ├── model.py         # Finding, Location, Report
│   ├── facts.py         # PdfFacts, TypstFacts, CheckInput, normalize(), required_strings()
│   ├── headings.py      # standard section heading synonyms
│   ├── truth.py         # Truth: what the resume says (name, jobs, dates, skills), from view + main
│   ├── simparse.py      # a basic ATS parser simulated on the extracted text → ParsedResume
│   ├── parsed.py        # ParsedResume, compare(parsed, truth) -> Comparison (field-level)
│   ├── cancel.py        # cancel_when(stale) / checkpoint(): stops the deep tier on an edit
│   └── rules/           # RULES registry: parse, template, content (fast); structure,
│                        #   geometry, simulated (settled); deep; _pdf (PdfDoc helpers)
├── ats_online/          # online ATS checks (see "Online ATS checks"); Qt-free
│   ├── anonymize.py        # AnonymizeContext, anonymize(main) -> Anonymized; dates, emails, phones, URLs
│   ├── pii.py, vocab.py # personal values in free text; known words / platform hosts
│   ├── outgoing.py      # Outgoing: the anonymized copy the user reviews and edits
│   ├── leak.py          # leak scan: original values in the PDF, its text, the requests
│   ├── strategies/      # STRATEGIES: _base (HttpRequest, Payload, ...), builtin
│   │                    #   (Affinda, Eden AI as "Check online…" providers); no custom ones
│   ├── standins.py      # stand-in names, places, sample company words; kept words
│   ├── deanonymize.py   # provider issues -> Findings on the real resume
│   ├── compare.py       # what a provider's parser read vs what was sent -> issues + Rows
│   ├── config.py        # OnlineConfig: ~/.resumegen_ats_online.json (never synced)
│   ├── accounts.py      # built-in providers (Affinda, Eden AI): account fields, validation
│   ├── providers/       # requests (steps) and response readers (read -> ParsedResume)
│   ├── run.py           # prepare(_sample) / build_payload / build_requests / send_steps /
│   │                    #   check_provider
│   └── transport.py     # the ONLY network module of this feature (urllib, one call)
├── ui/
│   ├── ui.py           # Main window, navigation
│   ├── widgets.py      # Reusable UI components
│   ├── render_loop.py  # RenderLoop: latest-wins preview render, then the ATS check
│   ├── editor_frame.py # header + ATS bar + findings panel + editor | preview (both editors)
│   ├── ats/            # AtsBar (verdict line), AtsPanel (findings, Show),
│   │                   #   online_dialog (Choose / Review / Results), online_settings
│   │                   #   (master switch, provider accounts, Anonymizer field rules)
│   ├── template_editor/ # TemplateEditor: Layout / Source tabs, model (Qt-free)
│   ├── views/          # View widgets for each section
│   │   ├── settings.py   # tabs: Templates, Generator, Sync, Online checker, About
│   │   ├── contact.py
│   │   ├── experience.py
│   │   ├── education.py
│   │   ├── templates.py  # template list + TemplateEditor
│   │   └── ...
│   └── wizard/          # Application wizard
│       ├── step_preview.py   # editor: scheduling, save, download, refresh
│       ├── template_picker.py # the resume's "Template:" combo
│       └── sections/         # one editor widget per section kind (+ _common, _controls)
├── resume/
│   ├── doc.py          # resume document: build, load, promote, refresh, use_template
│   ├── render.py       # main → view model → PDF (worker thread, no DB); check_rendered()
│   ├── sample.py       # synthetic "Alex Example" resume (template editor preview)
│   ├── fixtures.py     # ATS deep tier: resume variants + metamorphic relations, rasters
│   └── sections/       # section-kind registry, one Qt-free module per kind
├── pdf/
│   ├── typst_engine.py # view model → PDF via Typst; style_view(), layout_view()
│   ├── extract.py      # PDF → page text for the ATS checker (QtPdf, worker thread)
│   ├── read.py         # pure-Python PDF reader for the checker: runs, fonts, links, tags
│   ├── raster.py       # ATS deep tier: page ink not explained by text/shapes (QtPdf)
│   └── display.py      # PDF preview
├── tools/
│   ├── perf_fixtures.py, bench_preview.py
│   ├── fake_ats_server.py # loopback-only fake provider (tests only)
│   ├── test_sandbox.py  # manual testing on a COPY of the DB in a separate HOME (sync off);
│   │                    #   docs/manual-checklist-online-ats.md
│   └── online_trial.py  # sends the SYNTHETIC sample to Affinda / Eden AI (docs/ats-online-trial.md)
├── templates/
│   ├── templates.py    # format_date()
│   ├── files.py        # template files: validate, offline guard, on-disk cache
│   └── typst/default/  # built-in template: main.typ, theme.typ, sections.typ
└── requirements.txt
```

---

## Common Development Tasks

### Adding a New Database Column

Resume content (anything an application tailors) belongs in the resume
document, not in `job_application` columns: see "Adding a New Resume Section".
Columns are for library data and job tracking.

1. Add column to `SCHEMA_SQL` in `db/database.py`
2. Add migration in `_migrate()` method
3. Add getter/setter methods in Database class
4. Update UI views as needed
5. **Bump `APP_VERSION` in `version.py`** — minor for a backward-compatible
   addition (older clients can still read the file), major only for a change
   that older clients must NOT adopt. Sync uses this to decide which snapshots a
   client may pull (same major, minor >= local). The version is stamped into the
   DB file via `PRAGMA user_version` on connect and travels with the data.

### The Resume Document

Each application owns one JSON document in `job_application.resume_doc`
(`resume/doc.py`):

- `origin`: a snapshot of the whole library (plus style and date format), taken
  when the application is created. It feeds the editor's "+ Add" pickers,
  ↺ Reset and the "modified" check. Rows deleted from the library stay in it.
- `main`: the tailored resume, an ordered list of typed sections
  (`{"kind", "enabled", "items" | "data"}`). Items carry a `uid` and the
  `origin_id` of their library row (`null` if created in the editor).

The DB is read only when a document is built (new application), on
"Refresh from library", and on "Save to library" (promote one item). Opening an
application reads only its row. The editor writes into `main`. Each edit renders
from `main` on a worker thread, and the whole document is saved (deferred) with
`Database.save_resume_doc`. A clone copies the document verbatim.
`doc.load()` upgrades by `doc_version` (add an upgrader to `_UPGRADERS` when the
document shape changes), appends missing section kinds disabled, and keeps
unknown kinds.

### Adding a New Resume Section

Code only: no column, no migration.

1. `resume/sections/<kind>.py`: `snapshot`, `initial`, `to_view`, `items` and its
   `ItemType`s (reset / diff / promote), exposed as `KIND`.
2. `ui/wizard/sections/<kind>.py`: an editor built from `(section, ctx)` that
   writes into the section dict and calls `ctx.changed()`.
3. A block in `templates/typst/default/sections.typ`, placed by the section
   loop in `main.typ` (and its empty value in `resume/render.py:_empty_view`).
   If the kind has a heading, add it to `LAYOUT_DEFAULTS["heading_labels"]`
   (`pdf/typst_engine.py`) and to `ats/headings.py`.
4. Register it in `resume/sections/__init__.py:REGISTRY` and
   `ui/wizard/sections/__init__.py:EDITORS`.

### Adding a New UI View

1. Create `ui/views/<view_name>.py` with QWidget subclass
2. Add import in `ui/ui.py`
3. Add to `NAV_ITEMS` list in `ui/ui.py`
4. Add builder mapping in `_build_view()`

### Modifying the Resume Template

The built-in template is `templates/typst/default/`: `main.typ` (entry: page
setup, the section loop), `theme.typ` (data, colours, shared pieces such as
`section()` and `entry-header`) and `sections.typ` (one block per section
kind). All data arrives as one JSON string in `sys.inputs.data`, built by
`resume/render.py:view_model()` from the document's `main` (each section kind's
`to_view`, plus `pdf/typst_engine.py:style_view()`). Insert values as data
(`#x`, `[#x]`), never by building markup strings, so user text can't inject
Typst markup. Page margins come from the template's settings and apply to every
page; 0 mm is supported.

Layout options (`style.layout`) are read with `opt(key, default)`, so data
without them still renders. **With default options the PDF must stay
byte-identical** to before (apart from its timestamps / IDs): existing
templates and documents rely on it. `tests/test_pdf_correctness.py` compares
masked hashes of the sample and the perf fixtures with
`tests/golden/default-pdf.json` (skipped under another typst version or font
set); only after an intended change, regenerate it with `--update-golden`.
Keep an `ats-mark(kind)` before each section (the ATS checker's section
positions). Run `tests/test_pdf_correctness.py`, `tests/test_ats_pdf.py` and
`tests/test_ats_corpus.py` after changes.

### Templates

A template is a `resume_template` row: font, size, margins, bullet range, plus
(1.1) `layout` (JSON object; NULL = defaults) and `files` (JSON
`{relative path: source}`; NULL = the built-in source). `Database.get_template`
parses both; `upsert_template(..., layout=, files=)` validates `files`.

- **Layout options contract** (`pdf/typst_engine.py:LAYOUT_DEFAULTS`,
  `layout_view()`): `paper`, `heading_labels` (per kind, ≤ 40 chars; an empty
  label = no heading), `heading_upper`, `heading_rule`, `accent`, `name_scale`,
  `contact_align`, `contact_separator` (≤ 3 chars), `date_position`,
  `skills_style`, `bullet`. `layout_view` fills every key, drops unknown ones and
  replaces bad values, so templates always see a complete, valid set. The
  defaults reproduce the original PDF. Strings are data, never markup.
- **Multi-file sources** (`templates/files.py`): `main.typ` is the entry; names
  match `^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*\.[a-z]+$` with an allowed suffix; at
  most 20 files of 256 KiB each (`validate_files`).
- **Path-only compile**: Typst compiles from a directory (`query` needs it).
  A custom file set is materialized into the per-user cache
  (`$XDG_CACHE_HOME/resumegen/templates/<sha256>`, else `~/.cache/…`; Windows
  `%LOCALAPPDATA%\resumegen\templates`), mode 0700, written atomically, pruned
  to the 20 most recently used. Only template source goes there, never resume
  data: that reaches Typst only through `sys_inputs`.
- **No packages**: typst-py downloads `@preview/…` packages on import, so
  `check_offline` rejects any `"@namespace/` string before compiling, and the
  compiler gets an empty per-user `package_path` / `package_cache_path`. This
  is a static guard against accidents, not a sandbox: templates are the
  user's own content.
- **Documents** snapshot the template's style (`resume/doc.py:snapshot_style`),
  including `layout`, `files` and the informational `template_id` /
  `template_name`. The resume editor's Template picker calls
  `use_template(doc, db, id)`; Refresh then tracks that template. Deleting a
  template clears the Settings default / profile references to it; documents
  keep their snapshot.
- **Template editor** (`ui/template_editor/`): edits a copy in memory with a
  live preview (sample data or the library) and the template-scope ATS checks;
  only Save writes. Unsaved changes prompt Save / Discard / Cancel when
  switching templates, views or closing the window, and a sync pull waits.

### ATS checker

After each preview render the PDF is checked locally (`ats/`): the editors
show a verdict bar (pass / warn / fail) and, under Details, the findings with
"How to fix" and Show.

- **Tiers** (`Rule.tier`, `ats.check(inp, tier)`; `ui/render_loop.py`):
  - `fast`: render → preview → `CHECK_DELAY_MS` later, if nothing changed
    meanwhile, a check task: `resume/render.py:check_rendered()` =
    `pdf/extract.py:pdf_facts()` (QtPdf page text) + the fast rules. Emits
    `checked`; the bar dims while it is owed.
  - `settled`: `SETTLE_MS` after the fast report, if still nothing changed:
    `pdf/read.py:read_pdf()` (positions, colours, fonts, links, tags) + the
    structure, geometry and simulated-parser rules. Emits
    `refined(token, fast.merge(settled))`; never dims the bar.
  - `deep`: right after the settled report, if still nothing changed and the
    resume has at most `DEEP_MAX_PAGES` (2) pages: `resume/fixtures.py:
    deep_facts()` renders ~8 variants of the resume and rasters the pages
    (`pdf/raster.py`), ~0.2 s. Emits `refined(token, fast + settled + deep)`.
    An edit cancels it within ~5 ms: `ats/cancel.py` checkpoints (between
    rules in `ats.check`, every 256 content operators in `pdf/read.py`, between
    renders and every 16 raster rows) raise `Cancelled` inside
    `cancel_when(stale)`; elsewhere they are no-ops. Longer resumes skip it:
    its QtPdf calls hold the GIL and PDFium's lock (not cancellable), and on 4
    pages the UI stalled ~30 ms. A new long-running step in the deep tier
    needs checkpoints too (keep gaps < 5 ms).
  Reports for stale states are never computed or are dropped. Download never
  consults them. `check_rendered` caches the page text and the `PdfDoc` on the
  `Rendered` (`Rendered.cache`), so later tiers don't extract again.
- **Input**: `CheckInput(main, view, pdf, typst, scope, today, doc, deep)`.
  `doc` (settled, deep) is a `pdf/read.py:PdfDoc` or None (unreadable: those
  rules skip); `deep` is `resume/fixtures.py:DeepFacts`. Cached properties:
  `expected`, `text`, `truth`, `parsed` (`ats/simparse.py`), `comparison`.
  Rules see only this, never the DB or the file system. `ats/` never imports
  `pdf/` or Qt: the doc is duck-typed (`ats/rules/_pdf.py`).
- **Section markers**: the built-in template places `ats-mark(kind)`
  (`theme.typ`), an invisible `metadata` with the position where each section
  starts; `compile_resume` queries `<ats-section>` into `TypstFacts.sections`
  (`section-order`). It has no size: the PDF is unchanged. Custom templates
  without markers get no `section-order` finding.
- **The PDF reader** (`pdf/read.py`) reads what Typst writes: classic xref,
  FlateDecode, Type0/Identity-H fonts with ToUnicode, simple fonts, form
  XObjects, marked content (artifacts, MCIDs), the structure tree, link
  annotations. Anything else is listed in `PdfDoc.unsupported` and the rules
  that need it skip (`doc.supports(...)`): never a false finding. Only
  `PdfReadError` escapes. Limits: `MAX_PAGES`, `MAX_CONTENT_BYTES`. Filled
  paths shaped like letters are `Fill.glyph_like`: the deep tier's raster
  counts their ink as unexplained (`text-as-graphics`, outlined text); images
  stay explained (the fast `images` rule reports them).
- **Scopes / severities**: rule scope `template` (parse rules on the extracted
  text, template rules on style / layout) or `content` (the resume's data).
  The resume editor runs `scope="all"`, the template editor `"template"`.
  Severity `fail` (an ATS would likely lose data) or `warn`. `Report.passed` =
  no fail. A rule that raises becomes one `checker-error` fail, never a crash.
- **Adding an ATS rule**:
  1. Write a function `check(inp) -> list[Issue]` in the module of its tier
     (fast: `parse.py`, `template.py`, `content.py`; settled: `structure.py`,
     `geometry.py`, `simulated.py`; deep: `deep.py`), decorated with
     `@rule(id, scope, severity, title, tier=...)` (`ats/rules/_base.py`).
     Pick the cheapest tier whose facts it needs: per-keystroke work must stay
     in the `ats` bench budget. Give each `Issue` a message, a "how to fix"
     hint and, if it can be pointed at, a `Location(kind, uid, field)`. New
     rules start as `warn`.
  2. It is registered by the module's `RULES` list (`ats/rules/__init__.py`
     collects them; ids are unique). Order = report order within a severity.
  3. Add a passing and a failing case to `tests/test_ats.py`
     (`test_every_rule_has_a_failing_case` enforces the latter; settled rules
     edit the sample's `PdfDoc`, see `settled()` / `edit_runs()` there).
  4. Precision: the built-in template must give no finding from it on the
     sample and the perf fixtures, in every date format and layout option
     (`tests/test_ats_corpus.py` checks it in every tier); if it detects a
     template problem, add a case to `tests/ats_corpus/` (a `case.json` with
     `expect`, plus a `patch` of the built-in files or whole `.typ` files).
     A case may trigger no extended rule outside `expect` and `also` (other
     findings the case rightly causes), so add your rule to `also` where it
     rightly fires on an existing case.
  5. If its `Location` is new, make Show handle it
     (`StepPreview.show_location`, `TemplateEditor.show_location`).
- **Offline rule**: `ats/`, `ats_online/` (except `transport.py`),
  `pdf/extract.py`, `pdf/read.py`, `pdf/raster.py`, `templates/files.py`,
  `resume/sample.py`, `resume/fixtures.py` and the UI modules (`ui/ats`,
  `ui/render_loop.py`, `ui/editor_frame.py`, `ui/template_editor`) import no
  network module; an AST scan in `tests/test_ats.py` enforces it, and the
  checker tests run with sockets patched to raise.
- **Online checks** build on this (next section): `Report.to_json()` and
  `Finding` must stay stable, serializable dataclasses; `ats/truth.py` /
  `ats/parsed.py` are shared with them.

### Online ATS checks

Optional, **off by default**, configured per machine in
`~/.resumegen_ats_online.json` (`ats_online/config.py`), **never** in
`app_settings` (synced). Plan and rationale: `docs/plans/ats-online.md`.
Providers are built in only, one implementation each (no user-defined
endpoints: the declarative `generic_json` strategy was removed on purpose).

- **Network**: the only traffic is each selected provider's calls (Affinda:
  one HTTPS request; Eden AI: three, upload / parse / delete, all to
  api.edenai.run, approved by the user 2026-12-08), sent after the user
  pressed Send on the review page and confirmed the hosts and calls. `ats_online/transport.py` is the only module of the feature that
  imports a network module, and it is imported only inside
  `ui/ats/online_dialog.py:network_send` (at Send). It allows one call per
  request (`CallBudget`), follows no redirect, keeps no cookies, needs `https://`
  (plain `http://` only for localhost / 127.0.0.1 / ::1), caps the response at
  2 MiB, sends `User-Agent: ResumeGen`. No "test connection", no retries.
  `tests/test_ats_online.py` scans the repo: only `sync/client.py`,
  `ats_online/transport.py` and `tools/fake_ats_server.py` may import
  network modules (`tools/online_trial.py` sends through `transport`).
  Tests reach loopback servers only. **Any new call needs the user's
  approval.**
- **Flow** (`ui/ats/online_dialog.py`): Choose (providers) → Review → Results,
  from the resume editor (`StepPreview`, the resume anonymized) and from the
  template editor (`TemplateEditor`, `sample=True`: the synthetic sample
  rendered with the template as edited, whatever the preview shows, sent as
  typed (`run.prepare_sample` / `anonymize.as_typed`); the leak scan looks
  for the library's personal values, minus those the sample itself
  contains, so a template that prints them is caught).
  Choose offers "Run all online checks" (every ready provider, also ones set
  up later; the individual boxes ticked and greyed out) or a pick of
  providers; both are remembered (`OnlineConfig.select_all` /
  `last_selection`; nothing remembered = all).
  Review anonymizes a deep copy of `main` (`run.prepare`), renders it with the
  resume's own template (`RenderLoop(check=False)`), extracts its text, builds
  each provider's frozen `HttpRequest` and runs the leak scan on a worker.
  Send is enabled only when (`send_problems()`): the render and requests are
  for the current outgoing state, every request was built, every leak hit is
  fixed or acknowledged, and "I reviewed what will be sent" is ticked. Any
  edit clears the tick and the acknowledgements. The request objects shown
  are the objects sent; a call built from an earlier response (Eden AI's
  parse / delete take the upload's file id) is shown with a placeholder
  (`Step.preview`), and is checked again at send time to go to the
  provider's host (`run.send_steps`). The resume document is never written; results live
  in the `StepPreview` only (button "Online: N issues", "(older version)"
  after an edit).
- **Anonymizing** (`ats_online/anonymize.py`, `pii.py`, `standins.py`): every
  word keeps its length. Names, locations, employers and schools get
  **stand-in words** (`standins.POOLS`: first / last names, cities, countries,
  country codes, sample company words such as "Globex"; the same length, the
  closest in width of a few, two joined when none is free): "Alex Example,
  Lisbon, PT" → "Emil Mendoza, Dallas, BR". Names: particles ("de la",
  "van der", "bin": `NAME_PARTICLES`) kept, hyphenated parts one name, the
  first half first names. Places, per part between commas: a city, a country
  or a code; multi-word ones from `PHRASES` ("New York" → "San Jose"), else
  word by word; a country word stays a country ("Mexico City, Mexico" →
  "Uganda City, Uganda"); local names and accent-free spellings of an
  original are never its stand-in ("Brasil" never → "Brazil", `ALIASES`).
  Names are done first, then places, then organizations, so a word gets its
  stand-in from the first list that meets it ("Leuven" a city, also in "KU
  Leuven"). "Remote" and the like (`PLACE_KEEP`), "Greater" / "Area" /
  "City" (`PLACE_GENERIC`) and generic organization words ("University",
  "Instituto", "of", "Labs", "Corp", "SE": `ORG_KEEP`) are kept when the value
  has another word. Everything
  else personal, and any word a list can't serve (non-Latin script, digits,
  short all-caps acronyms), has every letter / digit replaced by one of the
  same case and width class (ASCII: i/j, f/l/r/t, m/w, the rest; other
  scripts: letters of the document's own script). Replacements are
  consistent and injective per check (a word keeps its first stand-in
  everywhere), never equal to an original, another original or a common
  word; `AnonymizeError` (fail closed) when impossible. `FIELD_RULES` lists
  every field's default rule (`RULES`: kept for job title, degree, field,
  skills, dates); the user can change each one in Settings → Online checker
  → Anonymizer (`OnlineConfig.field_rules`, only the changes, merged by
  `anonymize.field_rules`; a new field needs an entry there to appear);
  **an unlisted field is anonymized**. Every rule works on every field
  (`test_anonymize.py::test_every_rule_on_every_field`). Dates are
  sent as typed by default. Emails keep the shape and a real TLD; phones keep `+`, the
  country code and separators; URLs keep the scheme, `www.` and public
  platform hosts (`vocab.PLATFORM_HOSTS`). In every free-text field
  (summary, bullets, project text, languages) the resume's own personal
  values are replaced (with their field's stand-ins). Only in the **summary**
  (`pii.DETECT_IN`) are patterns (email, URL, domain, phone, handle) also
  replaced and other capitalized words *suggested* (amber, "Anonymize") but
  sent as typed; elsewhere nothing is picked by pattern or guess (the user's
  decision, 2026-12-08), and the leak scan still flags the resume's own
  values typed differently (a phone's digits). On the review page
  the user can also select words in any field ("Anonymize selection" or
  the right-click menu; `outgoing.whole_words` widens a partial selection):
  `Outgoing.anonymize_word` replaces them everywhere by the letter rule and
  the leak scan then looks for them. uids / origin_ids stay
  local; providers get the whitelisted view (`run.VIEW_WHITELIST`), never
  `style`.
- **Leak scan** (`ats_online/leak.py`): every original value (3+ chars), name
  token, email part, host / handle, the phone's digits and every word anonymized
  by hand, searched (normalized, word boundaries) in each request's URL
  (also percent-decoded), non-secret headers and body, the PDF's extracted
  text and its raw bytes (streams inflated except fonts / images, strings
  decoded; Latin-1, UTF-8, UTF-16BE). An unreadable stream is a hit.
- **Results** (`ats_online/deanonymize.py`): spelling / unknown-name issues about
  anonymized words (and kept generic ones) only are dropped; anonymized tokens
  and TLDs are mapped back; `Finding.rule_id` is `online:<provider>:<code>`, scope
  `content`; Show uses `StepPreview.show_location`.
- **Built-in providers** (`ats_online/accounts.py`, `ats_online/providers/`):
  Affinda's Resume Parser, one call (`POST
  https://resume-parser.<region>/v1/resumes/parse`, only the PDF; region +
  API key, nothing to set up in Affinda's app; its v3 Documents API with
  workspaces was dropped on purpose), and Eden AI (upload → `universal-ai`
  `ocr/resume_parser/<parser>` → delete, all to api.edenai.run; the delete
  also runs after a failed parse, and a failed delete is a note on the
  result: the upload expires after a day anyway). Account
  settings (API key, region, parser) are on Settings →
  Online checker and live only in `~/.resumegen_ats_online.json`
  (`OnlineConfig.accounts`, 0600): never in the database, never sent except
  to that provider's host. A ready account is a "Check online…"
  provider (`OnlineConfig.builtin_providers`, strategies in
  `strategies/builtin.py`; Eden AI's is named after its parser, "Eden AI
  (Affinda)"). The Resume Parser answers on all three regions' hosts
  (checked without a key, 2026-12-08). Eden AI's reader
  (`providers/edenai.py:read`) reads its standard resume schema, the same
  for every parser (tried: affinda, extracta, klippa, openai); a current
  job's end is "Present", empty or the day of the parse. `tools/online_trial.py`
  sends the synthetic sample to either, after the user types `send`
  (`docs/ats-online-trial.md`).
- **Comparing a parser's reading** (`ats_online/compare.py`): the provider's
  JSON → `ats/parsed.py` `ParsedResume` (`providers/<id>.py:read`) →
  `compare_read(parsed, payload.truth, name)`: jobs lined up by
  title / employer / start (`match_jobs`), values normalized, dates at the
  precision both sides have, skills matched on the parser's text and its
  taxonomy name (parenthesis, plural s and longer names ignored). It reuses
  `ats.parsed.compare` (with a `Voice`: "Affinda read …" instead of "A basic
  ATS would read …") and adds an employer / title read with extra text
  (`EXTRA`) and unread links. `run.check_provider` returns `Checked(report,
  rows)`; both are mapped back (`deanonymize_text`) before they reach the UI,
  where `ReadTable` shows the rows (✓ / ≈ / ✗, double-click = Show) above the
  findings.
- **Adding a provider**: its account fields in `accounts.py`, its requests and
  response reader (`read(body) -> ParsedResume`) in `providers/<id>.py`, a
  strategy in `strategies/builtin.py` (subclass `_Builtin`: `build_request`,
  or `build_steps` for several calls, and `read`; no I/O) registered in
  `STRATEGIES`, and its ready account turned into a `Provider` in
  `OnlineConfig.builtin_providers`. Every call goes to the provider's own
  host, exactly one carries the resume and is built before the review
  (`run._steps` enforces both). A new provider, or new calls, need the
  user's approval. Tests with hand-written responses in
  `tests/test_ats_online.py` (`tools/fake_ats_server.py` for loopback:
  `affinda_parser_body`, `edenai_parser_body`, `edenai_reply`).

---

## Database Schema Reference

Key tables:
- `keyword` - searchable keywords for experiences/projects
- `contact` - user contact information
- `work_experience` - job history with bullet points
- `bullet_point` - accomplishments linked to experiences
- `education` - degrees and schools
- `project` - side projects with descriptions
- `profile` - resume profiles (summaries + keywords)
- `job_application` - job tracking (status, dates, company, URL) + `resume_doc`
- `resume_template` - PDF styling settings + `layout` / `files` (JSON, 1.1)

---

### Sync (cross-machine)

Optional, off by default, never required for local use. See `sync/` and
`server/`.

- Whole-DB **snapshot** sync, last-write-wins. The gzipped SQLite file is the
  unit; no per-row merge. A pull always backs up the local DB first.
- Per-machine config/state lives in `~/.resume_orchestrator_sync.json`
  (`sync/config.py`) — **never** in `app_settings`, which is inside the synced DB.
- Backend is a SpacetimeDB module (`server/`, Rust) reached over its HTTP API via
  `sync/client.py` (stdlib `urllib` only). `SyncClient` is the abstraction.
- `sync/engine.py`: `push`/`pull_fetch` are network-only and worker-thread safe
  (they use private sqlite connections + `make_snapshot`); `pull_apply` swaps the
  DB file and **must run on the UI thread** (`AppWindow._apply_pull`).
- Triggers: pull on startup, push on app close, manual "Sync now" (Settings → Sync).
- Tests: `python3 tests/test_sync.py` (no pytest/PySide6 needed).

### Preview performance

- `perf/trace.py`: opt-in span tracing (`RESUMEGEN_PERF=1`); no-op otherwise.
- `RenderLoop` (`ui/render_loop.py`, used by `StepPreview` and the template
  editor) renders on the next event-loop turn after a change (no debounce);
  while a render is in flight, changes only mark the state dirty and one
  follow-up render runs with the newest state. The ATS check runs as its own
  task `CHECK_DELAY_MS` after the preview is handed over: QtPdf's text
  extraction holds the GIL through each call, so it must not overlap the UI's
  load and paint of the new PDF. Saves are deferred
  (`SAVE_IDLE_MS`) and flushed on Download/Back/hide. Don't move DB commits back
  onto every keystroke: a commit on a real disk can spike past 40 ms.
- The UI thread serializes `main` once per render (`get_state` span); the
  worker (`resume/render.py:render_main`) builds the view model and compiles. It
  opens no DB connection.
- Typst compile releases the GIL; keep heavy pure-Python work out of the render
  worker, it stalls the UI thread.
- Bench: `tools/bench_preview.py` (stages include `ats_extract` / `ats_rules`
  and the settled tier's `ats_read` / `ats_settled_rules`, budget `settled`;
  keypress → painted excludes the checks); correctness:
  `tests/test_pdf_correctness.py`.
  Results and the deferred work list: `docs/perf/preview-baseline.md`.

## Notes for Agents

- The app stores its database path in `~/.resume_orchestrator`
- Database uses WAL mode for thread-safe concurrent reads
- PDF generation runs in a QThreadPool worker thread
- All dates stored as ISO strings (YYYY-MM-DD)
- Boolean columns use INTEGER (0/1) for SQLite compatibility
- The DB schema/app version lives in `version.py` (`APP_VERSION`, 1.1: template
  `layout` / `files`) and is stamped into each DB file's `PRAGMA user_version`;
  sync relies on it
- 1.0 replaced the per-application override columns with `resume_doc`. A pre-1.0
  file is converted on `connect()` (`db/migrations/m1_resume_doc.py`), after a
  backup to `<db>.pre-1.0-<timestamp>` (never pruned by sync)
