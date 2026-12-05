# Plan: Resume document model (origin/main JSON) replacing DB overrides

> **For the implementing agent.** This document stands alone and is meant to be executed in a separate worktree of the ResumeGen repo, branched from `develop` at `6447134`.
>
> - Follow `AGENTS.md` (code style, `from __future__ import annotations`, parameterized SQL, no DB commit per keystroke).
> - Always run Python with `uv run python …`.
> - Do not run deployment or infra commands.
> - Work in the order of §8. Every step must leave all tests green.
> - §0 lists behaviour that **must not break**. Treat it as an acceptance checklist.

## Context

Today a tailored resume is spread over ~14 `job_application` columns (`summary_text_override`, `contact_override`, `websites_override`, `experience_overrides`, `education_overrides`, `included_experiences/education/projects/languages/bullets`, `section_order`, `sections_enabled`, `keyword_list`, `extra_keywords`, `selected_summary_id`) plus the `application_bullet_override` table. Every render:

- opens a fresh DB connection in the worker (`resume/generator.py:generate_resume_pdf_for_app`),
- re-reads the whole library (`Database.get_resume_data`),
- re-applies 17 kinds of override in `_assemble`.

The editor (`ui/wizard/step_preview.py`, 2057 lines) builds its widgets from library rows plus overrides. `_get_state()` scrapes the widgets back into override dicts, and `_do_save` turns them into one wide `upsert_application` plus a delete-and-reinsert of every bullet override. Each new resume section or field means a new column, a migration, new parameters on `upsert_application`, `_assemble`, `generate_resume_pdf_for_app`, `clone_application`, and the details-panel edit dialog (`ui/views/applications.py:803`).

**Target:** each application owns one JSON document with two halves:

- **`origin`** is a snapshot of the library data, taken when the application is created.
- **`main`** is the tailored resume, an ordered list of typed sections.

The editor edits `main` in memory. Each edit asynchronously re-renders from `main` and saves the document back to one column. The DB is read only at:

- creation,
- an explicit "Refresh from library",
- a retroactive "Save to library".

Adding a resume section becomes a code-only change (a section-kind module), with no schema change.

**Decisions (from the user):**

- New **major** version 1.0, with a one-time conversion of existing applications. The old override columns and the `application_bullet_override` table are dropped.
- **Style** (font, size, margins) and **date format** are snapshotted into the doc (origin + main), not read live.
- An overall **"Refresh from library"** button adds missing library data. For items that changed in the library and that the user has edited in this resume, it asks whether to take the library version or keep theirs.

---

## 0. Entry points and functionality that must not break

### 0.1 The pipeline has three entry points, and all must work

All three are wired in `ui/ui.py:_populate_views` → `AppWindow._open_wizard(application_id, clone_from)` → `ui/wizard/wizard.py:WizardWidget`.

| Entry | Trigger today | Flow after this change |
|---|---|---|
| **A. New resume** | Applications view "New" → `new_application_requested` → `_open_wizard(None)` | Step 1 (`StepDetails`: company, position, profile, keywords, URL, referrals) → Next → **build doc** (`doc.build`: snapshot `origin`, then `initial` gives `main`) → `create_application` (one transaction: job row + `resume_doc` + referrals) → Step 2 editor loads the doc it just built |
| **B. Open existing** | Card double-click/open → `open_application_requested(id)` → `_open_wizard(id)`. The wizard skips step 1 and goes straight to step 2 | `get_application(id)` → `doc.load(resume_doc)` (runs the doc upgraders) → editor. **No library reads.** This must work for applications created by A or C *and* for every application converted by the §6 migration, including ones whose `profile_id` is NULL because the profile was deleted (`Database.delete_profile` nulls it) |
| **C. Clone** | Card "Clone" → `clone_application_requested(id)` → `_open_wizard(None, clone_from=id)` | Step 1 prefilled from the source (`StepDetails._clone_prefill`, which now reads the profile and the keyword ids from the source doc's `keywords` section) → Next → `clone_application` copies the source `resume_doc` verbatim with the new job fields → Step 2 |

All three converge on the same `StepPreview(db, db_path, job_data, application_id)` path. The only difference is where the doc comes from (built, loaded, or copied). Keep this convergence: the editor must not branch on how it was entered.

`job_data` no longer needs `extra_kw_ids` when reopening, because keywords live in the doc. Step 1's keyword selection only feeds `initial()` for the `keywords` section on entry A, and the clone keyword prefill on entry C.

### 0.2 Must-not-break checklist (each needs a test or a manual check in §9)

**Editor (step 2, `StepPreview`):**

- Live preview stays latest-wins:
  - render on the next event-loop turn;
  - one follow-up render with the newest state while a render is in flight;
  - "Updating…", "Preview updated" and "Error: …" statuses keep working.
- The deferred save (`SAVE_IDLE_MS`) saves the last state that rendered successfully. It is flushed on **Download, Back, hideEvent (wizard page change, window close)**. The explicit **Save Application** button saves now and cancels the pending deferred save.
- **Download PDF**:
  - refused while a render is in flight or the state is dirty;
  - uses `app_settings.pdf_output_folder` (default: home) and `pdf_filename_template` (`{company}`, `{position}`, `{date}`, spaces → `_`);
  - writes `job_application.resume_pdf_path`.

  Reading these settings at download time is fine: they are output settings, not resume content.
- **Section controls:** reorder (▲▼), enable/disable checkbox, expand/collapse. Disabled sections are not rendered but keep their content.
- **Per-section editing, at parity with today:**
  - Contact: four fields, website URLs, add a website from the pool, remove a website.
  - Summary: radio pick of a profile summary loads its text, and the text stays editable.
  - Experience: reorder, add from pool, remove; org description and website; bullets reorder, add from pool, remove, edit.
  - Education: reorder, add, remove; seven fields editable.
  - Projects: reorder, add, remove; name and text editable.
  - Languages: reorder, add from pool, remove; proficiency editable.
  - Keywords: add via the combo, remove via a chip click.
- The existing per-bullet "↺ Reset to original" behaviour is kept, generalised to every item by §4.

**Applications view (`ui/views/applications.py`):**

- Kanban columns by status. Drag-and-drop status change (`_on_card_dropped`: writes `status_id`, `date_applied` when the status is applied, and `date_last_updated`). These columns are kept.
- Details panel shows company, position, job link, created / applied / last-update dates and the profile name (`get_application` joins `profile`).
- The details edit dialog (company, position, URL) moves to `update_application_job_fields`. It must **not** touch `resume_doc`.
- Referrals: add, edit, delete (`application_referral` is unchanged).
- Delete application.
- `get_applications()` / `get_application()` keep returning the same job-tracking keys. Do **not** select `resume_doc` in `get_applications()` (the list view doesn't need it). `get_application()` returns it.

**Library views** (Contact, Experience, Education, Languages, Projects, Profiles, Keywords, Templates, Settings): CRUD is unchanged. They no longer affect existing applications until a Refresh or a retroactive save, which is intended. After a retroactive save, the views reload to show the new value.

**Profiles:**

- `delete_profile` still nulls `job_application.profile_id`.
- Docs must not depend on the profile row existing. `snapshot()` / Refresh with a NULL or missing profile falls back to: no profile keywords; the summaries pool from all profiles; the template from `app_settings.default_template_id`, then built-in defaults.

**Sync** (`sync/`, `tests/test_sync.py`):

- Whole-DB snapshot push/pull, backups, and `pull_apply` → `db.reopen()` keep working.
- After the bump, a 1.0 client refuses 0.x snapshots and vice versa (`version.is_compatible`).
- A pulled pre-1.0 file can't be adopted. A local pre-1.0 file migrates on `connect()`.

**PDF output:** everything `tests/test_pdf_correctness.py` asserts (A4, reading order, clickable links, embedded fonts, user text rendered literally, margins on every page including 0 mm) holds when rendering from the doc.

**Perf:**

- `perf/trace.py` spans used by `tools/bench_preview.py` stay or are renamed consistently (`get_state`, `template_render`, `engine`, `save`, `render_start`, `ui_recv`; `db_connect` / `get_resume_data` / `assemble` disappear, so update the bench columns).
- Keypress→painted must not regress.

---

## 1. The document (`job_application.resume_doc`, TEXT JSON)

```jsonc
{
  "doc_version": 1,
  "origin": {
    "captured_at": "2026-12-05T14:03:00",
    "profile_id": 3,
    "style":    {"font_family": "Arial", "font_size": 11.0, "margin_top": 8.0, ..., "date_format": "YYYY"},
    "contact":  {"origin_id": 1, "name": "...", "email": "...", "phone": "...", "location": "...",
                 "websites": [{"origin_id": 4, "label": "GitHub", "url": "..."}]},
    "summaries":   [{"origin_id": 3, "name": "Backend", "summary": "..."}],      // one per profile (picker pool)
    "experience":  [{"origin_id": 12, "organization_name": "...", ..., "keyword_ids": [..],
                     "bullets": [{"origin_id": 55, "text": "...", "sort_order": 0, "keyword_ids": [..]}]}],
    "education":   [...], "languages": [...], "projects": [...],
    "keywords":    [{"origin_id": 7, "name": "Python"}],
    "profile_keyword_ids": [7, 9]
  },
  "main": {
    "style": { ...same shape as origin.style... },
    "sections": [                                   // order = resume order
      {"kind": "contact",    "enabled": true, "data": {"origin_id": 1, "name": "...", ..., "websites": [{"uid": "…", "origin_id": 4, ...}]}},
      {"kind": "summary",    "enabled": true, "data": {"source_profile_id": 3, "text": "..."}},
      {"kind": "experience", "enabled": true, "items": [
          {"uid": "a1f…", "origin_id": 12, "organization_name": "...", "organization_description": "...", ...,
           "bullets": [{"uid": "9c2…", "origin_id": 55, "text": "..."}]}]},
      {"kind": "education", ...}, {"kind": "languages", ...}, {"kind": "projects", ...},
      {"kind": "keywords",   "enabled": true, "items": [{"origin_id": 7, "name": "Python"}]}
    ]
  }
}
```

The rules:

- `origin` mirrors the library: it holds **all** rows, not only the selected ones, so the "+ Add" pickers work without DB reads.
- `main` holds only what is on the resume, in resume order.
- Each item node in `main` has:
  - a `uid` (uuid4 hex), the stable identity used for widget binding and reset;
  - an `origin_id` (the library row id; `null` for an item created in the editor).
- Reset and promote find an item's origin node by `(kind, origin_id)`. Bullets are found by bullet id within the parent experience.
- Items deleted from the library stay in `origin`, so the resume stays self-contained.
- **Storage:** plain TEXT JSON (`json.dumps` / `json.loads`). SQLite JSONB is a BLOB that would need `json()` on every read, and nothing queries inside the doc.
- **Loader** `resume/doc.py:load(text) -> dict`:
  - upgrades by `doc_version` (a chain of in-code upgraders);
  - appends section kinds missing from `main` as `enabled: false` (replacing today's "append missing SECTION_LABELS" logic in `_populate_sections`);
  - keeps unknown kinds (they round-trip) but skips them when rendering.

## 2. Section-kind registry (the "schemaless" part)

New package `resume/sections/`, Qt-free, with one module per kind: `contact`, `summary`, `experience`, `education`, `languages`, `projects`, `keywords`. Each module registers a `SectionKind` with these functions:

| function | purpose |
|---|---|
| `snapshot(db, profile_id) -> pool` | Library → `origin[kind]`. Reuses the existing getters: `get_contact`, `get_contact_websites`, `get_work_experiences`, `get_bullet_points`, `get_bullet_point_keywords`, `get_education`, `get_languages`, `get_projects`, `get_project_keywords`, `get_profiles`, `get_keywords`, `get_profile_keywords` |
| `initial(origin, ctx) -> section` | Default `main` section for a new application. Keeps today's behaviour: all items included, keywords = profile keywords + step-1 extras, summary = the selected profile's |
| `to_view(section, style) -> view` | `main` section → the slice of the Typst view model that `default.typ` reads today (moves the per-section code out of `pdf/typst_engine.py:context_to_typst_data`, reusing `format_date` and `_dates`) |
| `reset(node, origin) -> node` | Restore one item's own fields from origin. Children reset separately (an experience reset restores its header fields; each bullet has its own reset) |
| `diff(node, origin) -> bool` | "Modified in this resume?" Drives the visibility of the reset and promote buttons |
| `promote(db, node)` | Write one item's fields back to its library row (retroactive save) |

`resume/sections/__init__.py` exposes `REGISTRY: dict[str, SectionKind]` and `SECTION_ORDER_DEFAULT`.

**Adding a section later** means four code changes and no migration:

1. a `resume/sections/<kind>.py` module;
2. an editor widget in `ui/wizard/sections/<kind>.py`;
3. a block in `templates/typst/default.typ`;
4. a registry entry.

`default.typ` stays unchanged in this work: `resume/render.py` assembles the same view model (`style`, `section_order`, `sections_enabled`, `contact`, `summary`, `experiences`, ...) from the `to_view` slices. A byte-identical view model is what the parity test checks.

## 3. Pipeline

There are three ways in: create (1), open (2) and clone (5). See §0.1. All of them end in the same edit/save loop (3–4).

1. **Create** (`ui/wizard/wizard.py:_on_next`): `resume/doc.py:build(db, profile_id, extra_kw_ids)`
   - runs every `snapshot()` inside one read transaction to get `origin`, with `origin.style` from the profile's `resume_config` template, falling back to `app_settings.default_template_id` and then `date_format` (the same lookup as `get_resume_data` today);
   - runs `initial()` for each kind to get `main`.

   Then `Database.create_application(job_fields, doc_json)` makes a single INSERT and adds referrals, all in one `db.transaction()`.
2. **Open**: `get_application(id)` → `doc.load(row["resume_doc"])`. There are no other reads.
3. **Edit**:
   - a widget changes its bound node in `self._doc["main"]`, then calls `_on_change()`;
   - the existing latest-wins scheduling (`_render_timer`, `_dirty`, `_render_in_flight`) is unchanged;
   - `_regenerate` serializes `main` once on the UI thread (`json.dumps`). The worker runs `resume/render.py:render_main(main_json) -> bytes` (parse, `to_view`, `render_pdf`). There is **no DB connection in the worker** any more.
4. **Save**:
   - the same deferred `SAVE_IDLE_MS` flush (per AGENTS.md, no commit per keystroke);
   - it persists the doc that last rendered successfully, as today;
   - `_do_save` becomes one statement: `Database.save_resume_doc(app_id, doc_json)`, which also sets `date_last_updated`;
   - it is still flushed on Download, Back, hide and close.
5. **Clone**: `clone_application` copies `resume_doc` verbatim (origin + main) into the new row with the new job fields. The `application_bullet_override` copy goes away. `step_details.py:_clone_prefill` reads the keyword ids from the source doc's `keywords` section.

## 4. Atomic item operations (editor buttons)

Shared `ui/wizard/sections/_controls.py:ItemControls` widget with **↺ Reset** and **⤴ Save to library**. It is attached to every item that has an `origin_id`:

- contact (fields + each website)
- summary
- each experience (header) and each bullet
- each education entry
- each project
- each language

Both buttons are visible only when `diff(node, origin)` is true.

- **Reset** is one in-memory operation:
  - replace the node's fields with `reset(node, origin)`;
  - refresh that item's widgets with signals blocked;
  - call `_on_change()` once, giving one render and one deferred save.

  The node's position and inclusion are untouched.
- **Save to library** is one DB transaction, `Database.promote_item(app_id, kind, node, new_doc_json)`:
  1. **Conflict check:** if the library row no longer matches this app's `origin` node (it was edited elsewhere after the snapshot), ask "overwrite the library version?" first. If the row was deleted, offer to recreate it (INSERT) or cancel.
  2. In `db.transaction()`:
     - `SectionKind.promote(db, node)`, using narrow updaters: `update_bullet_text`, `update_contact` + websites by id, `upsert_work_experience`, `upsert_education`, `upsert_project`, `upsert_language`, and `profile.summary` for the summary's `source_profile_id`. Keyword links and sort orders are untouched;
     - the origin node is set to a copy of the node's fields;
     - `UPDATE job_application SET resume_doc=?` with the full current doc. This also flushes any pending deferred save, so the doc and the library commit together.
  3. Other applications' docs are **not** touched: their snapshots stay frozen until their own Refresh.
  4. Emit `library_changed` so `AppWindow` can reload the library views (`reload_views()` already exists).

## 5. Refresh from library (one button in the editor header)

`resume/doc.py:refresh(db, doc) -> RefreshPlan`, then the UI resolves it, then `apply(doc, plan, choices)`. The steps:

1. Build a fresh origin with the same `snapshot()` functions.
2. **New library rows** (not in the old origin) are added to `origin`, so they appear in the "+ Add" pickers. They are **not** inserted into `main`. *(Assumption: "updates missing resume data" means making them available. Say if they should be auto-added to main instead.)*
3. **Changed library rows** (fresh ≠ old origin):
   - not in `main`, or in `main` but unedited (`main == old origin`): origin and the main node both take the library version silently;
   - in `main` **and edited in this resume**: these are collected into one confirmation dialog listing each item (library text vs. your text) with a per-item choice, **Use library version** or **Keep mine**. Either way origin takes the library version, so Reset now restores to the latest library. Only "Use library version" overwrites the main node.
4. **Rows deleted from the library** stay in origin and main unchanged.
5. **Style:** a changed template or date format counts as a changed item (unedited → silent update, edited → listed in the dialog).
6. `origin.captured_at` is updated. Then one render and one save.

## 6. One-time migration to 1.0

New module `db/migrations/m1_resume_doc.py`. It is called from `Database.connect()` when the stamped `user_version` is below 1.0, **before** `_stamp_version()`:

1. **Backup:** a consistent copy via the sqlite backup API (same approach as `sync/engine.py:_consistent_db_bytes`) to `<db>.pre-1.0-<ts>`. This name is deliberately not `.bak-*`, so `_prune_backups` never deletes it.
2. In one transaction:
   - `ALTER TABLE job_application ADD COLUMN resume_doc TEXT`;
   - for each application, `origin = build_origin(db, profile_id)` from the current library (the true creation-time data was never stored), and `main` = the legacy overrides applied with **exactly** today's semantics. This needs a frozen, private copy of the legacy rules from `_assemble` + `StepPreview._populate_sections`:
     - included-id ordering;
     - `included_bullets` map, plus bullet text overrides from `application_bullet_override`;
     - experience and education field overrides (an empty string counts as set);
     - project name and text overrides;
     - language proficiency overrides;
     - contact and websites overrides;
     - summary text;
     - `keyword_list`, falling back to `extra_keywords`, then profile keywords;
     - section order and enabled flags (app → profile_settings → app_settings), with missing kinds appended.
   - `ALTER TABLE job_application DROP COLUMN` for each override column, and `DROP TABLE application_bullet_override`. `extra_keywords` and `keyword_list` go too, since keywords now live in the doc. Job-tracking columns stay: status, dates, company, position, URL, posting description, `resume_pdf_path`, `profile_id`.
3. Then `_stamp_version()` writes 1.0.

Supporting changes:

- `SCHEMA_SQL`: the `job_application` definition loses the override columns and gains `resume_doc`; `application_bullet_override` is removed. The old column entries are removed from the `_migrate()` list (the migration list must not re-add dropped columns).
- `version.py`: `APP_VERSION = (1, 0)`. `is_compatible` already refuses cross-major snapshots both ways. A 0.x DB pulled after upgrading cannot happen, because the local DB migrates on connect first, and `pull_apply` → `reopen()` → `connect()` would migrate an adopted file anyway.

## 7. Code removed / reshaped

- `resume/generator.py`:
  - delete `_assemble`, `_filter_bullets_by_keywords`, `_apply_bullets_explicit`, `generate_resume_pdf` (unused) and `generate_resume_pdf_for_app`;
  - replace them with `resume/render.py:render_main(main_json) -> bytes` (keeping the `trace` spans `template_render` and `engine`).
- `templates/templates.py`: delete `build_context`; keep `format_date`.
- `pdf/typst_engine.py`: `context_to_typst_data` shrinks to style + font stack (`_font_stack` stays), and the section slices come from the registry. `render_pdf` is unchanged.
- `db/database.py`:
  - remove `get_resume_data`, `get_bullet_overrides`, `set_bullet_override`, `clear_bullet_overrides`, and every override parameter of `upsert_application`;
  - add `create_application`, `save_resume_doc`, `update_application_job_fields` (used by `ui/views/applications.py:_open_edit_dialog` in place of the 25-argument upsert), `promote_item` helpers, `update_bullet_text` and `update_contact`.
- `ui/wizard/step_preview.py`: split into
  - `ui/wizard/step_preview.py`: `StepPreview`, scheduling, save, download, and the Refresh button;
  - `ui/wizard/sections/`: one editor per kind, built from `(section, origin)` and writing into the section dict. They reuse the existing `_SubItem`, `_SubList`, `_PickerDialog`, `_BulletSubList`, `SectionRow` and `SectionList` layout code, moved into `ui/wizard/sections/_common.py`.

  `_get_state`, `_make_content` and `_populate_sections` (the override plumbing) are deleted. `SectionList` order and enabled changes write `main.sections` order and `enabled`.
- `ui/wizard/wizard.py`: build the doc on Next; clone via a doc copy.
- `AGENTS.md`:
  - replace the override description with the document model;
  - add a "Adding a new resume section" task (the four steps above);
  - update "Adding a New Database Column" to note that resume content belongs in the doc, not in columns.

## 8. Implementation order (each step leaves the tests green)

1. **Golden capture first:** add `tests/test_resume_doc_parity.py`. For the `typical` and `large` fixtures (`tools/perf_fixtures.py`) plus a hand-built application with every override kind set, record `context_to_typst_data(_assemble(...))` from the **current** code as JSON golden files under `tests/golden/`.
2. Add `resume/sections/*`, `resume/doc.py` and `resume/render.py` alongside the old code. Unit-test `build` / `initial` / `to_view`: a new application's doc must equal the golden for the no-override case.
3. Add the migration module, then the parity test: a legacy app migrated → `render view model` == golden. Do not continue until every override kind matches.
4. Switch the wizard and `StepPreview` to the doc for all three entry points at once (create, open, clone; §0.1). Add `tests/test_entry_points.py` in this step, not later. Port `tests/test_preview_scheduling.py`, which currently imports `_BulletSubItem` and asserts on saved columns; it should assert on the saved `resume_doc` instead.
5. Add Reset and Save to library, then Refresh from library.
6. Delete the legacy code and columns, bump the version, update `test_clone.py` (doc copied verbatim, job fields replaced) and `tools/bench_preview.py` / `perf_fixtures.py` (`gen_kwargs` → a `main` doc; the "data" bench column should drop to near zero with no `db_connect` / `get_resume_data`), and update AGENTS.md and `docs/perf/preview-baseline.md`.

## 9. Verification

- `uv run python tests/test_resume_doc_parity.py`: golden view models are equal for new and migrated applications.
- New `uv run python tests/test_resume_doc.py` (no Qt):
  - doc JSON round-trip;
  - loader upgrade, missing kind appended, unknown kind preserved and skipped;
  - `reset` per kind;
  - `promote` per kind: library row updated, this app's origin updated, other apps' docs untouched, all-or-nothing on an injected failure;
  - promote conflict and deleted-row detection;
  - `refresh`: new rows go to origin only; unedited changed items update silently; edited ones appear in the plan; "keep" vs "use library" outcomes;
  - migration of a DB with every legacy column populated: columns dropped, `user_version` = 1.0, backup file present, idempotent on a second connect.
- `uv run python tests/test_clone.py`, `tests/test_pdf_correctness.py` (switched from `_assemble` to `render_main`; margins, fonts, links and literal user text are unchanged), `tests/test_preview_scheduling.py`, `tests/test_sync.py` (1.0 vs 0.x incompatible).
- `QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50 --chars 40`: keypress→painted p95 no worse than the baseline (12.4 / 25.6 ms).
- New `tests/test_entry_points.py` (PySide6, offscreen, same harness style as `test_preview_scheduling.py`). It drives `WizardWidget` through all three entries from §0.1 and asserts that each reaches a rendered preview and a saved `resume_doc`:
  - **A:** new application from step 1;
  - **B:** reopen it, and reopen a migrated legacy application, including one with `profile_id` NULL;
  - **C:** clone. The clone's doc equals the source's `origin` and `main`; the job fields differ; editing the clone leaves the source unchanged.
- Walk the §0.2 checklist item by item. Each item is covered by one of the tests above or by the manual pass below. Note in the PR which covers which.
- Manual (`uv run python main.py` on a copy of a real pre-1.0 DB):
  - create a new resume, open an existing one, clone one;
  - drag a card between statuses, edit company/position/URL in the details panel, add/edit/delete a referral, delete an application;
  - Download PDF writes the file and stores its path;
  - existing applications open and render identically;
  - editing a bullet shows ↺ and ⤴;
  - Reset restores it;
  - Save to library updates the Experience view and a *new* application, but not other existing ones;
  - Refresh picks up a newly added library bullet in the picker and prompts for an edited item whose library text changed;
  - Sync settings show 1.0.
