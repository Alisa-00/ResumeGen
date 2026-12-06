# Test matrix findings (2026-12-06)

Two plain-script suites cover every public call and user action with five
categories each: **happy**, **zero**, **null**, **min**, **max**.

| Suite | Scope | Cells | First run | After fixes |
|---|---|---|---|---|
| `uv run python tests/test_matrix.py` | DB, document, section kinds, render, PDF, dates, version, sync, trace, 1.0 migration (112 calls) | 560/560 (8 n/a) | 618/675 | 674/674 |
| `QT_QPA_PLATFORM=offscreen uv run python tests/test_matrix_ui.py` | Wizard entries (new/open/clone), editor edit/download/refresh, library views (13 actions) | 65/65 (11 n/a) | 50/60 | 68/68 |

`--quiet` hides the grid. Both suites exit 0 and are listed in `AGENTS.md`.

## Status

| Finding | Status |
|---|---|
| H1 download name | Fixed: `pdf_file_name()` (step_preview.py) sanitizes the name, caps it at 150 bytes and never returns an empty name; the path is checked to stay in the output folder |
| H2 damaged document | Fixed: `doc.load` checks the shape (`ValueError`). Opening shows the error with **Rebuild from library** or Cancel; a rebuild first writes the damaged text to `<db>.damaged-app<id>-<time>.json`. Cloning a damaged resume is refused with a message |
| H3 upgrade | Decision: **block, with a clear message**. A pre-flight check names each application, column, value and expected shape, plus the `UPDATE … SET col=NULL` that clears it. Nothing is converted and no backup is taken. `main.py` prints the message and shows it in a dialog. A failure later in the conversion rolls everything back and reports the same way |
| H4 contact websites | Fixed: updated in place by id; only removed rows are deleted |
| H5 keyword links | Fixed: one transaction, duplicates linked once, unknown keyword ids skipped. Library views save in one transaction (`save_atomically`) and report errors |
| H6 duplicate names | Fixed: Languages and Profiles warn about duplicates (case-insensitive) and save nothing |
| M1 missing-row updates | Fixed: every `UPDATE … WHERE id=?` goes through `Database._update_one`, which raises `LookupError` when no row changed. Library views report it with "not saved" and roll back; the editor's status shows "Save failed: …"; Save to library, Download and the details panel report it too. Not reachable from the UI today (pulls wait for the editor to close, views reload after a pull); this is a guard against future bugs. The status drag-and-drop and `set_language_order` are left as they are |
| M2 sync config | Fixed: a config that isn't an object, or a wrong-typed field, falls back to the defaults |
| M3 `add_keyword` | Fixed: an existing name returns its id; blank or `None` names raise `ValueError` |
| M4 invalid JSON | Fixed: settings, profile settings and documents are validated on write; a bad stored layout falls back to the defaults |
| M5 missing DB file | Fixed: `read_data_version` and `make_snapshot` raise `FileNotFoundError` |
| L1 style values | Fixed: unset means the default; values are clamped to the Templates ranges |
| L2 non-text dates | Fixed: converted to text |
| L3 blank profile name | Fixed: warns and saves nothing |
| L4 same-name language rows | Fixed: covered by H6 |
| L5 file-name template | Fixed: Settings warns when there's no `{company}` or `{position}`; Download asks before replacing a file that isn't this application's own (No keeps both as `-2`) |
| L6 template values | Fixed: `upsert_template` raises `ValueError` |
| L7 profile settings | Fixed: `profile_id=None` raises `ValueError` |
| L8 version helpers | Fixed: negative or out-of-range parts raise `ValueError` |

The sections below describe each finding as originally found. The existing suites
(`test_sync`, `test_clone`, `test_resume_doc`, `test_resume_doc_parity`,
`test_pdf_correctness`, `test_preview_scheduling`, `test_entry_points`) all pass.

**What counts as a pass.** The call either does the right thing or rejects the
input cleanly: `ValueError`, `RuntimeError`, `LookupError`, `IntegrityError`, or
for the UI a message box. It must not raise an arbitrary exception, write
partially, or report success for an operation that did nothing. The suites
accept two narrower behaviours, and the case text labels each one:

- **Ids past int64** may raise `OverflowError`. Real ids come from SQLite, so
  only code can produce them.
- **Wrong-typed arguments only code can pass**, such as `None` where the UI
  always passes a list, may raise `TypeError` or `AttributeError`.

`None` or wrong types arriving *from data* (a stored document, a config file, a
legacy column) must still be handled.

**Reachability** says who can trigger a finding:

- **UI**: a normal user action.
- **Data**: a corrupt or unusual stored value (sync, a hand edit, an older or
  newer build, a past bug).
- **Code**: only a caller passing bad arguments.

No fixes have been applied. Each proposed fix is noted below.

---

## High: user-reachable, crash or data loss

### H1. Download writes outside the output folder; long names fail
- **Cases:** `StepPreview.download` min, max (UI).
- **What happens:** the file name is `pdf_filename_template` with `{company}`,
  `{position}` and `{date}` replaced and spaces turned into `_`
  (`ui/wizard/step_preview.py:364-372`).
  - A company named `Acme/Labs` writes to `<folder>/Acme/Labs_Dev_<date>.pdf`.
  - `../../escape` resolves outside the folder. `/`, `\`, `:`, `*`, `?`, `"`,
    `<`, `>` and `|` also break the download on Windows.
  - A company longer than ~250 bytes fails with `[Errno 36] File name too long`.
- **Fix:**
  - Sanitize each substituted value: replace path separators, reserved
    characters and control characters with `_`, and strip leading dots.
  - Cap the stem at about 150 bytes (UTF-8 safe).
  - Assert that `out_path.resolve().parent == Path(folder).resolve()`.
  - Fall back to the default template when the result is empty.

### H2. A corrupt `resume_doc` crashes the open, with no message to the user
- **Cases:**
  - `WizardWidget (open existing)` null (UI, Data).
  - Root cause: `doc.load` null and min (Data).
- **What happens:** `_load_doc` calls `resume_doc.load`, which raises from the
  `StepPreview` constructor.
  - `'null'`, `[]`, or `main` / `origin` / `sections` set to null raise
    `AttributeError`.
  - Invalid JSON raises `JSONDecodeError`.

  The exception escapes `_open_wizard`, so the user gets no message and the
  application can't be opened. `doc_version: true` is also accepted, as `1`.
- **Fix:**
  - `doc.load` validates the shape and raises `ValueError("resume document is
    damaged: …")`. The checks: a dict at the top level, an int `doc_version >= 1`
    that is not a bool, dict `origin` and `main`, and a list `main.sections` of
    dicts.
  - `AppWindow._open_wizard` (or `WizardWidget`) catches `ValueError` and shows
    `QMessageBox.critical`. It offers "Rebuild from library", which runs
    `doc.build` with the application's profile and saves after confirmation.
    The broken text is kept in a backup so nothing is silently overwritten.

### H3. One malformed legacy application blocks the whole app at the 1.0 upgrade
- **Cases:** `m1_resume_doc.migrate` null and min (Data, on upgrade).
- **What happens:** a legacy override column holding valid JSON of the wrong
  shape crashes the conversion of that application. Examples: `"null"` in
  `sections_enabled`, or `"[1]"` where a dict is expected. The conversion raises
  `RuntimeError("[MIGRATE] cannot convert application N …")`, `connect()` fails,
  and the app can't start until the database is repaired by hand. The backup is
  written first, so no data is lost.
- **Fix:**
  - The legacy JSON helper treats any wrong-typed value as unset, the same as
    NULL.
  - Also make the conversion tolerant per application. On an unexpected error,
    build that application's document from the library with no overrides, keep
    the raw legacy row in a `migration_note`, and log a warning instead of
    aborting. Today's all-or-nothing behaviour is the safer default only if a
    full lockout is acceptable.

### H4. Saving the Contact view re-creates every website under a new id
- **Cases:** `ContactView.save` happy (UI, on every contact save).
- **What happens:** `_save` runs `delete_contact_websites` and then
  `add_contact_website` for each row (`ui/views/contact.py:115-130`). Every
  website gets a new id, so every existing resume's `origin_id` for its websites
  now points at a deleted row:
  - **Save to library** on a website reports "deleted" and offers to recreate it.
  - **Refresh from library** sees the websites as new rows and adds duplicates
    to the "+ Add" picker.
- **Fix:**
  - Keep each website row's id in the view, as `LanguagesView` now does.
  - Update existing rows by id, insert new ones, and delete only the rows the
    user removed.
  - Run the whole save in one `db.transaction()`.

### H5. Keyword links are replaced non-atomically and can be wiped
- **Cases:**
  - `Database.set_bullet_point_keywords`, `set_project_keywords` and
    `set_profile_keywords`: null, min (unknown id), and max (duplicates).
  - `ExperienceView.save_all` null (UI).
- **What happens:** each setter commits a `DELETE` and then inserts the links.
  An insert can fail on a keyword deleted in the Keywords view while the
  Experience view still lists it, on duplicate ids, or on `None`. When it does:
  - the item's existing links are already gone, for example bullet keywords
    `[6, 9, 10]` become `[]`;
  - the `IntegrityError` escapes the Save slot partway through the save loop.
- **Fix:**
  - Wrap each setter in `with self.transaction():`.
  - De-duplicate the ids while keeping their order.
  - Skip or reject unknown ids before deleting.
  - Wrap each view's `_save_all` in one transaction and report failures with a
    message box. The views should also reload the keyword list when shown, which
    removes the stale-id source.

### H6. Duplicate names crash Save in the Languages and Profiles views
- **Cases:**
  - `LanguagesView.save_all` min (renaming onto an existing name).
  - `ProfilesView.save_all` min (two profiles with the same name).

  Both are UI.
- **What happens:** `UNIQUE constraint failed: language.name / profile.name`
  escapes the slot. Cards before the failing one are already saved, and no
  confirmation is shown.
- **Fix:** before saving, check the names case-insensitively within the view.
  On a duplicate, show `QMessageBox.warning` naming the duplicate and save
  nothing. Also run the save in one transaction, so a constraint error rolls
  back and is reported instead of escaping.

---

## Medium

### M1. Updates of a missing row report success
- **Cases:** the min "missing id" case of:
  - `update_contact`, `update_contact_website`, `update_bullet_text`,
    `update_profile_summary` and `update_application_referral`;
  - `upsert_work_experience`, `upsert_bullet_point`, `upsert_education`,
    `upsert_language`, `upsert_project`, `upsert_profile` and `upsert_template`;
  - `save_resume_doc`, `update_application_job_fields` and `set_resume_pdf_path`;
  - `doc.promote_item` (row deleted with no recreate; missing application).

  Mostly reachable from Code. From Data when an application or row is deleted on
  another machine and arrives by sync while the editor is open.
- **What happens:** the `UPDATE … WHERE id=?` matches no row. The `upsert_*`
  calls return the stale id as if they had written it. `save_resume_doc` on a
  deleted application silently drops the user's edits.
- **Fix:**
  - Check `cursor.rowcount` and raise `LookupError(f"{table} {id} not found")`
    when it is 0.
  - `promote_item` checks inside its transaction, so the document and library
    are never left half-written.
  - The editor catches `LookupError` on save and tells the user that the
    application no longer exists, offering "Save as new application".

### M2. `SyncConfig.load` crashes on a config file it promises to tolerate
- **Cases:** `SyncConfig.load` null and min, and `SyncConfig.is_ready` null.
  Reachable from Data: a hand-edited or truncated `~/.resume_orchestrator_sync.json`.
- **What happens:**
  - A file containing `null` or `[]` fails at `data.items()`.
  - A field such as `"server_url": null` or `123` crashes `is_ready()` at
    `.strip()`.

  `main.py:244` calls `load()` on startup, so the app won't start, although the
  docstring says "tolerating a missing/corrupt file".
- **Fix:**
  - If the decoded value isn't a dict, use `{}`.
  - Coerce each known field to its dataclass type: `str` fields become `""` when
    not a string, `enabled` becomes a bool, and `last_synced_seq` becomes an int
    or 0.

### M3. `add_keyword` returns the wrong id for an existing name, and accepts `None` and `""`
- **Cases:** `Database.add_keyword` min, zero and null. Reachable from Code; the
  Keywords view guards existing names itself.
- **What happens:**
  - `INSERT OR IGNORE` followed by `lastrowid` returns the id of the previous
    insert on this connection when the name already exists. This is the same bug
    fixed for languages.
  - `None` is silently ignored, with a stale id returned.
  - `""` is stored as a keyword.
- **Fix:**
  - Look up by name first and return the existing id.
  - Reject blank and `None` names with `ValueError`.

### M4. Invalid or `null` JSON accepted into settings and application documents
- **Cases:**
  - `save_settings` min and max: invalid JSON is accepted, and a `"null"` layout
    later breaks `doc.build` with `AttributeError`, so no new application can be
    created.
  - `create_application` zero, null and min, and `save_resume_doc` zero and
    null: `""`, `None` and invalid JSON are stored.

  Reachable from Code; the UI always writes valid JSON.
- **Fix:**
  - Validate on write: `json.loads`, plus the expected top-level type (list or
    dict for settings; for documents, the same shape check as H2), raising
    `ValueError`.
  - `doc.build` treats a wrong-typed layout as absent and falls back to the
    defaults.

### M5. `sync.make_snapshot` and `read_data_version` create a database file when the path is missing
- **Cases:** `sync.make_snapshot` null and `sync.read_data_version` null
  (Code / Data).
- **What happens:** `sqlite3.connect(path)` creates an empty file.
  - `read_data_version` then reports `(0, 0)` and leaves the empty file behind.
  - `make_snapshot` returns a valid snapshot of an empty database. A push of that
    snapshot would replace the server copy with nothing. The normal push path
    always has a real file, so this is defensive.
- **Fix:**
  - Open read-only with `sqlite3.connect(f"file:{path}?mode=ro", uri=True)`, and
    raise `FileNotFoundError` when the file is missing.
  - `push` refuses a snapshot whose database has no `user_version` stamp.

---

## Low

### L1. `style_view` (template values reaching the PDF)
- **Cases:** `pdf.style_view` null, min and max. Reachable from Code / Data; the
  Templates view clamps its spin boxes.
- **What happens:**
  - `None` margins become `0`, not the defaults (8 mm, 11 pt).
  - A negative font size or margins and 1000 pt fonts pass through. Typst
    renders them without error, as overlapping or clipped output.
- **Fix:** `None` takes the template default. Clamp to the Templates view
  ranges: font 6–24 pt, margins 0–60 mm, and left + right below the page width.

### L2. A non-string date in a document crashes rendering
- **Cases:** `sections.*.to_view` min and `templates.format_date` min (Data).
- **What happens:** `format_date(2023)` raises `AttributeError: 'int' object has
  no attribute 'strip'`, so a document with a number date can't render.
- **Fix:** `format_date` converts non-`None` values with `str()` and returns
  `""` for values it can't parse.

### L3. Profiles view saves a profile with an empty name
- **Cases:** `ProfilesView.save_all` zero (UI).
- **Fix:** skip blank cards, as `LanguagesView` does, or warn and don't save.
  Step 1 lists profiles by name, so an empty name shows as a blank choice.

### L4. Languages view silently merges two new rows with the same name
- **Cases:** `LanguagesView.save_all` max (UI).
- **What happens:** `upsert_language` looks up by name, so the second row
  overwrites the first one's proficiency without telling the user.
- **Fix:** the same in-view duplicate check as H6.

### L5. A file-name template without placeholders overwrites every download
- **Cases:** `SettingsView.save` min (UI).
- **What happens:** a template such as `resume` makes every application download
  to `resume.pdf`, replacing the previous file without asking.
- **Fix:** warn on Save when the template has no `{company}` or `{date}`.
  Independently, the download should ask before overwriting an existing file,
  or add a `-2` suffix.

### L6. Template values unchecked at the database layer
- **Cases:** `upsert_template` min and max (Code; the UI clamps).
- **What happens:** font size 0, negative margins and `min_bp > max_bp` are
  stored.
- **Fix:** validate in `upsert_template`, or rely on L1's clamping at render.

### L7. `save_profile_settings(None, …)` creates a settings row with an auto id
- **Cases:** `save_profile_settings` null (Code).
- **What happens:** `INTEGER PRIMARY KEY` with `NULL` takes the next rowid,
  which can attach settings to a future profile.
- **Fix:** raise `ValueError` when `profile_id` is `None`.

### L8. Version helpers accept out-of-range parts
- **Cases:** `encode_version` min and max, `decode_version` min, and
  `version_str` min (Code).
- **What happens:**
  - `encode_version((0, -1))` gives `-1`, and `decode_version(-1)` gives
    `(-1, 999)`.
  - A major version above int32 is accepted, although `PRAGMA user_version` is
    32-bit.
- **Fix:** raise `ValueError` unless `0 <= minor < 1000` and
  `0 <= encoded <= 2**31 - 1`.

---

## Accepted as is (labelled relaxations, no finding)

- **Ids past int64:** these raise `OverflowError` in every lookup, delete,
  clone, build and upsert. Only code can produce them. Adding an id range guard
  would be cheap, but nothing needs it.
- **Code-only `None` arguments:** these raise `TypeError` or `AttributeError`.
  The affected calls are `Database(None)`, `upsert_work_experience(is_ongoing=None)`,
  `set_language_order(None)`, `set_*_keywords(id, None)`,
  `doc.set_keywords(ids=None)`, `iter_items({"sections": None})`,
  `render_main("null")`, `format_date(fmt=None)` and the version helpers with
  `None`. Type hints document the contract. Add explicit checks only if these
  functions become a public API.

## Notable passes

- 100k-character unbroken words and 200 jobs × 20 bullets render in under 0.4 s.
  1000 jobs × 10 bullets render within budget.
- Typst markup in user text renders literally.
- An empty library builds and renders, and so does a document holding only a
  contact name.
- Refresh keeps items deleted from the library. 200 conflicts with "keep mine"
  keep every edit.
- The migration handles 300 applications, NULL columns and deleted ids.
- Transactions roll back nested errors, 50 levels deep.
- The editor saves and renders empty, 1-character and 100k-character bullets.
- Templates and Settings clamp out-of-range values.
- The Keywords view refuses duplicate (case-insensitive) and blank keywords.

## Suggested fix order

1. **H1 to H6**, user-reachable. H2 and H3 share the "validate shape, treat
   wrong type as unset" helper.
2. **M1 and M2**, small and mechanical. M1 is one `rowcount` check per method.
3. **M3 to M5**, then the Low items.

Each fix flips its matrix cells to `ok`. Once both matrices exit 0, add them to
`AGENTS.md` and `TESTING.md`.
