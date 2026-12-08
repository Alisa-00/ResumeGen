# Manual / Real-Scenario Test Plan

Remaining real-scenario tests for this round of fixes. Cases that were already
executed successfully **and cleanly** have been removed; items proven by the
automated suite are listed in
[§4 Already covered](#4-already-covered-by-automation--no-manual-test-needed) and
have no manual case.

What's left:
- **A1, A2** — the change under test passed, but both surfaced an unrelated
  window-geometry glitch (see [Open issue W1](#open-issue-w1--window-geometry-glitch))
  that still needs triage.
- **B1, B2** — sync tests; **not yet run** (need a live SpacetimeDB server).

---

## 1. Remaining items & UI impact

"UI change?" = did the change touch a file under `ui/` or a user-facing widget?

| Item | What changed | Files | UI change? | Status |
|------|--------------|-------|------------|--------|
| **H1** | Atomic application save (`transaction()`) | `db/database.py`, `ui/wizard/step_preview.py` | **Yes** (wizard save) | Passed (A1); W1 open |
| **Dead code** | Removed unused string-template path, async PDF wrapper, dead language method | `templates/templates.py`, `pdf/convert.py`, `ui/wizard/step_preview.py` | **Yes** (dead method removed; no behaviour change) | Passed (A2); W1 open |
| **M1** | Validate incoming DB before swap + rollback on failure | `sync/engine.py` | No (effect refreshes UI via `reload_views`) | Pending (B1) |
| **M2** | Defer pull while a wizard is open | `ui/ui.py` | **Yes** (pull-apply guard) | Pending (B2) |

> Removed as done-and-clean: **S2** (config `0600`), **M3** (worker traceback
> logging), **L6** (preview temp-file cleanup).

---

## 2. Setup

**App:**
```bash
cd /home/sandbox/ResumeGen/dev
.venv/bin/python main.py          # run from a terminal so stdout/stderr are visible
```
- On first launch the app asks for a database folder (`resolve_db_path`). Use a
  throwaway folder for testing. To re-trigger the picker, delete
  `~/.resume_orchestrator`.
- **Run from a terminal** — the sync/status messages (`[SYNC] …`) print to stdout.

**Sync tests (§3.B) additionally need** a running SpacetimeDB module and two app
instances that share one identity token. Follow `DEPLOYMENT.md` →
"Deployment steps" and "Post-deployment verification". Simulate a second machine
with a second checkout/instance under a separate `HOME` so it has its own
`~/.resume_orchestrator*` files but the same token.

---

## 3. Test cases

### A. Local app (no server needed)

#### A1 — H1: wizard save persists all fields  · **[UI change]**
The application save was refactored from a hand-rolled `BEGIN`/`commit` on a
private connection to `Database.transaction()`. Verify the real save still writes
everything.

**Preconditions:** at least one profile, some work experience with bullet points,
and a few keywords exist.

**Steps:**
1. Applications → **New application**. Fill in company, position, status.
2. In the preview step, make edits that touch several tables at once: toggle a few
   keywords, edit/override a bullet point, change section order / enabled sections,
   edit the summary, include/exclude an experience or language.
3. Click **Save**. Confirm the status shows "Saved".
4. Close the wizard, reopen the same application.

**Expected:** every edit from step 2 is present after reopening — keywords,
bullet override text, section order/enabled flags, summary, and inclusion lists
all round-trip. Nothing is silently dropped, and no error appears in the terminal.

> The atomic-rollback edge (partial failure → nothing persists) is covered by
> automated tests and is not easily reproducible by hand; this case verifies the
> happy-path regression of the refactor.

#### Results
- Application was created successfully, edits are being made and stored correctly
- Application preview and pdf generation work correctly
- **H1 functionality: PASS.**
- Note: window size "weirds out" when going from the Applications view to the
  wizard → tracked as [W1](#open-issue-w1--window-geometry-glitch) (unrelated to H1).

---

#### A2 — Dead-code regression: generation + preview still work  · **[UI change: dead method removed]**
Removing `render_from_string`, the async `html_to_pdf_bytes`, and the dead
language method must not affect the live generation path (`render_from_file` →
WeasyPrint) or the preview.

**Steps:**
1. Open an application in the wizard and reach the preview step.
2. Let the resume PDF generate; make an edit and let it regenerate.
3. Use the **Download** button to export the PDF.

**Expected:** the PDF renders in the preview pane, regenerates on edits, and the
downloaded file opens correctly in an external viewer. No import/attribute errors
in the terminal.

#### Results
- Application pdf renders correctly.
- Application regenerates automatically on edits.
- Application pdf can be downloaded correctly.
- **Dead-code regression: PASS.**
- Note: the **Download** button reproduces the same window-geometry glitch →
  tracked as [W1](#open-issue-w1--window-geometry-glitch) (unrelated to the removed code).

---

#### Issue W1 — window geometry glitch (FIXED)
Surfaced while running A1 and A2. Not a regression from that round's changes.

**Symptoms:** the window size "weirds out" (a) when navigating from the
Applications view into the wizard, and (b) when clicking the **Download** button
in the preview step.

**Root cause** (reproduced on headless Wayland/sway, see §7): two layout minimums
forced the top-level window to grow.
- (a) `StepDetails` (wizard step 1) was a long form with no scroll area, so its
  minimum height was ~1000 px at the app's 22 pt font. `QStackedWidget` uses the
  largest minimum of *all* its pages, so the window could not be shorter than that
  even on the preview step. At 1366×768 the compositor gave the window 743 px and
  Qt laid it out 1000 px tall: the bottom of the preview was cut off.
- (b) after Download the status label read `Downloaded: <long file name>`; a
  QLabel's minimum width is its full text, so the header row widened the window
  (1303 → 1646 px wide, measured).
- The `AppWindow.resizeEvent` screen clamp could not help: Qt never resizes a
  window below its minimum size.

**Fix:** `StepDetails` content sits in a `QScrollArea`; the preview header's
title and status labels may shrink (`setMinimumWidth(1)`); the download status
reads "Downloaded" with the full path as a tooltip. Window minimum went from
1299×1000 to 1129×142. Verified on Wayland: a floating 1280×720 window keeps its
size through open wizard → Download → Back → New Application, and at 1366×768
both wizard steps fit (step 1 scrolls).

---

### B. Cross-machine sync (live SpacetimeDB required) — NOT YET RUN

#### B1 — M1: a normal pull applies safely  · (no UI change; triggers `reload_views`)
Also exercises **S3** implicitly — real snapshot ids are uuid4 hex and must pass
the new validation.

**Preconditions:** two instances (A and B) sharing one token, both synced once.

**Steps:**
1. On instance B, edit some data (e.g. add a project) and close the app (push on
   close), or use Sync now.
2. On instance A, click **Sync now** (or restart to trigger the startup pull).

**Expected:**
- Instance A adopts B's changes; the views refresh to show them.
- A timestamped `*.db.bak-*` backup file appears next to the database.
- Terminal shows `[SYNC] adopted server snapshot seq N`.
- No `Unsafe snapshot_id` or integrity errors (confirms S3 accepts real ids and
  M1's `quick_check` passes on a healthy download).

#### Results
- Tests not yet done

---

#### B2 — M2: pull is deferred while a wizard is open  · **[UI change]**
A pull must not swap the database out from under an open wizard with unsaved edits.

**Preconditions:** the server has a **newer** snapshot than instance A (create it
from instance B first). A larger DB makes the pull slower and the race easier to
hit.

**Steps:**
1. On instance A, launch the app and **immediately** open a new-application wizard
   (before the startup pull finishes downloading), and start entering data.
2. Watch the terminal.
3. Close the wizard, then trigger another sync (Settings → **Sync now**).

**Expected:**
- While the wizard is open, the terminal logs
  `[SYNC] pull: wizard open, deferring snapshot apply`, and your in-progress
  wizard edits are **not** disturbed (no view rebuild, no data swap).
- After closing the wizard, the next sync applies the server snapshot normally
  (`[SYNC] adopted server snapshot seq N`).

> This is timing-dependent. If the pull completes before you open the wizard, redo
> with a larger database (slower download) to widen the window. The deferral logic
> itself is also covered by automated tests.

#### Results
- Tests not yet done

---

## 4. Already covered by automation — no manual test needed

| Item | Why no manual test |
|------|--------------------|
| **S1** — fd leak fix | Deterministic; verified by counting open fds across 200 `make_snapshot` calls (delta 0). No real-world variance. |
| **S3** — `snapshot_id` validation | Pure input-validation logic; verified against injection strings, wrong lengths/case, empty, and a newline-bypass attempt, plus a valid uuid4 passing the guard. Real legitimate pulls are additionally exercised by **B1**. |
| **H1** — atomic rollback edge | The failure path (mid-save error → full rollback, connection still usable, tx depth reset) is verified by automated tests, including a realistic `upsert_application` + bad-FK bullet override (pre-1.0 save path; 1.0 saves one `resume_doc`, see §8). The **happy path** was checked manually in **A1** (passed). |
| **M1** — corrupt-download / rollback edges | Verified by automated tests: garbage bytes refused with the live DB untouched, and a simulated mid-swap `reopen()` failure restoring the backup. The **happy path** is checked manually in **B1**. |

---

## 5. Not in scope (unchanged this round)

`S4` (close-time push UX) and `S5` (surface incompatible-version pull) were
analysed but **not implemented**, so they have no test cases here. Remaining P3
quality items (`L4`, `L7`, `L8`, `L9`) are likewise untouched.

## 6. Preview performance & PDF correctness (automated)

Background and numbers: [`docs/perf/preview-baseline.md`](docs/perf/preview-baseline.md).

```bash
# PDF correctness: A4, reading order, links, embedded fonts, literal user
# text, and margins (0 mm / small / asymmetric) honoured on every page
uv run python tests/test_pdf_correctness.py

# Preview scheduling: render on next turn, latest-wins follow-up,
# deferred save of the rendered state, flush on hide
uv run python tests/test_preview_scheduling.py

# Stage timings vs the real-time budget (exit 1 if a budget is missed)
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py
# ...plus driving the real wizard at 8 and 20 chars/s
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50
```

**Manual check (needs a display):** open an application in the wizard and type
quickly in a bullet. The preview should follow every keystroke without flashing
or stutter, and the status should change to "Saved" about 1 s after typing stops.
Click Back right after typing, then reopen the application: the last edit must
be there (pending saves flush on Back, hide and close).

**Tracing a real session:** `RESUMEGEN_PERF=1 uv run python main.py` appends one
JSON line per pipeline stage to `~/.resume_orchestrator_perf.log` (override with
`RESUMEGEN_PERF_LOG`), plus `loop_lag` events when the UI thread stalls > 2 ms.

Benchmark pitfall: never wait with `QTest.qWait` in a harness. PySide holds the
GIL while it sleeps, which starves the render worker about 50× (the bench and
tests use a real `QEventLoop`).

---

## 7. Testing on Wayland (headless, no screen needed)

Needs `sway grim wtype` (Fedora: `sudo dnf install sway grim wtype`). PySide6
already bundles the Qt Wayland plugin.

```bash
# 1. headless compositor (throwaway config)
printf 'output HEADLESS-1 resolution 1920x1080\nxwayland disable\n' > /tmp/sway-test.conf
WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 sway -c /tmp/sway-test.conf &
export WAYLAND_DISPLAY=wayland-1 SWAYSOCK=$(ls $XDG_RUNTIME_DIR/sway-ipc.*)

# 2. the app, forced onto Wayland (no XWayland fallback); use a throwaway HOME
#    so ~/.resume_orchestrator (your real DB path) is untouched
HOME=/tmp/rg-home QT_QPA_PLATFORM=wayland uv run python main.py &

# 3. drive and inspect
wtype -s 500 -d 125 "typed text"   # real keystrokes (virtual-keyboard protocol)
grim shot.png                      # screenshot of the output
swaymsg -t get_tree                # window rect as the compositor sees it
swaymsg output HEADLESS-1 resolution 1366x768   # laptop-size screen
swaymsg '[app_id=python3] floating enable, resize set 1280 720'
```

Verified this way (Dec 2026): server-side decorations, typing into a bullet with
`wtype` updates the preview on every keystroke (38/38 keys rendered and painted,
keypress→paint p95 26 ms, max loop lag 14 ms), save flushed on Back, Download,
and W1 above. Note: each `wtype` call uploads a fresh keymap and its first
keystroke can be dropped; start with `wtype -s 500 ...`. This is a `wtype` quirk,
not an app issue (a real keyboard is unaffected).

## 8. Resume document (1.0)

Each application now owns one JSON resume document (`job_application.resume_doc`);
the override columns are gone. See `docs/plans/resume-doc-model.md` and AGENTS.md
("The Resume Document").

```bash
uv run python tests/test_resume_doc_parity.py   # new + migrated docs == pre-1.0 goldens
uv run python tests/test_resume_doc.py          # loader, reset, promote, refresh, migration
uv run python tests/test_clone.py               # clone copies the doc verbatim
QT_QPA_PLATFORM=offscreen uv run python tests/test_entry_points.py  # new / open / clone
```

### Coverage of the plan's §0.2 checklist

| Item | Covered by |
|---|---|
| Latest-wins preview, statuses | `test_preview_scheduling.py` |
| Deferred save of the last rendered state; flush on hide; explicit Save | `test_preview_scheduling.py` (deferred, hide); manual (Save button, Back, Download) |
| Download PDF (refused while rendering, folder/filename settings, `resume_pdf_path`) | manual |
| Section reorder / enable; disabled sections keep content | `test_entry_points.py::test_sections_enable_and_reorder` |
| Language order: library default (▲▼ saves at once, new resumes start with it) and per resume (▲▼ in the editor, kept on reopen, library untouched) | `test_resume_doc.py::test_language_schema_and_default_order`, `test_entry_points.py::test_library_language_order_is_the_default`, `::test_language_order_per_resume` |
| Per-section editing parity (contact, summary, experience, education, projects, languages, keywords) | manual walk-through below; render parity by `test_resume_doc_parity.py` |
| ↺ Reset / ⤴ Save to library, per kind | `test_resume_doc.py` (every item type), `test_entry_points.py` (bullet via the widget) |
| Promote: conflict and deleted-row prompts, all-or-nothing, other apps untouched | `test_resume_doc.py` |
| Refresh from library (new rows → pickers only, silent updates, conflicts keep/use library) | `test_resume_doc.py::test_refresh`, `test_entry_points.py::test_refresh_from_library` |
| Entry points A / B / C (incl. migrated app with NULL profile; open reads no library data) | `test_entry_points.py` |
| Applications view: kanban, drag-and-drop, details panel, edit dialog, referrals, delete | manual (edit dialog now `update_application_job_fields`) |
| Profiles: delete nulls `profile_id`, doc still opens | `test_entry_points.py` (NULL-profile legacy app), `test_resume_doc.py::test_build_without_profile_falls_back` |
| Sync: 1.0 vs 0.x refused both ways; pre-1.0 file migrates on connect | `test_sync.py`, `test_resume_doc.py::test_migration` |
| PDF output (A4, order, links, fonts, literal text, margins) | `test_pdf_correctness.py` (renders from the doc) |
| Perf: keypress → painted not worse | `tools/bench_preview.py --typing` (docs/perf/preview-baseline.md §0) |

### Manual pass — on a COPY of a real pre-1.0 database

Setup and isolation (local DB, sync config, server snapshots): see
[`docs/manual-verification-1.0.md`](docs/manual-verification-1.0.md).

1. Start the app on the copy (`HOME=/tmp/rg-home` trick from §7 keeps your real
   config untouched). A `<db>.pre-1.0-<timestamp>` backup appears next to it.
2. Every existing application opens and renders like before.
3. Create a new resume, open an existing one, clone one.
4. Drag a card between statuses; edit company / position / URL in the details
   panel; add, edit and delete a referral; delete an application.
5. Download PDF writes the file and the details panel shows its path.
6. Edit a bullet: ↺ and ⤴ appear. ↺ restores it. ⤴ updates the Experience view
   and a *new* application, but not other existing ones.
7. Add a bullet in the Experience view, then **↻ Refresh from library** in an
   open resume: the bullet is in "+ Add bullet point". Change the library text of
   a bullet you edited in that resume, then Refresh: the dialog lists it.
8. Settings → Sync shows app version 1.0.

#### Results
- Manual pass completed by the user on a copy of real pre-1.0 data, no issues reported (recorded 2026-12-06; per-step notes were not kept).


---

## 9. ATS checker and template editor (1.1)

### Automated

```bash
uv run python tests/test_ats.py               # rules, report, offline guard (no Qt)
uv run python tests/test_ats_pdf.py           # checker on rendered PDFs (QtPdf, offscreen)
uv run python tests/test_pdf_reader.py        # the checker's PDF reader (no Qt)
uv run python tests/test_ats_corpus.py --table # crafted bad templates, all tiers: recall, precision
uv run python tests/test_template_editor.py   # template editor (offscreen)
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50 --chars 40
```

| Plan §0 item | Covered by |
|---|---|
| Live preview latest-wins; statuses | `test_preview_scheduling.py` (incl. preview before report, stale reports dropped, one final report while typing fast) |
| Check doesn't delay the paint; budgets | `tools/bench_preview.py --typing` (`paint`, loop lag, `ats` stage) |
| Deferred save, Download, section controls, Refresh, clone | `test_preview_scheduling.py`, `test_entry_points.py`, `test_clone.py` |
| Built-in template unchanged with default options | `test_pdf_correctness.py::test_default_pdf_is_byte_identical` (masked hashes vs `tests/golden/default-pdf.json`, equal to the pre-extension `b070045` output), `test_resume_doc_parity.py` |
| US Letter / non-default layout keep order, links, margins; labels literal | `test_pdf_correctness.py::test_layout_*` |
| Old template rows (NULL layout / files), snapshot precedence, Settings combo | `test_resume_doc.py` (template style tests), `test_template_editor.py::test_settings_lists_templates_saved_here` |
| 1.0 documents: no diff, no Refresh conflict; clone verbatim | `test_resume_doc.py::test_1_0_doc_loads_without_diff_or_conflict`, `::test_clone_copies_template_style_verbatim` |
| File stamped 1.1; sync gating unchanged | `test_sync.py`, `test_resume_doc.py::test_migration` |
| Bar / panel / Show; template picker; reopen; Refresh tracks the pick | `test_entry_points.py::test_ats_*`, `::test_template_picker*` |
| Template editor: layout, source, errors, package import, save, prompts | `test_template_editor.py` |
| No network | `test_ats.py` (AST import scan, sockets patched), `test_ats_pdf.py`, `test_template_editor.py` |
| Settled then deep tier after the fast report, no dimming; an edit stops the deep tier within ms; long resumes skip it | `test_preview_scheduling.py::test_settled_*`, `::test_change_before_settling_*`, `::test_deep_tier_*`, `::test_edit_stops_the_deep_tier`, `::test_long_resumes_skip_the_deep_tier`; `test_ats.py::test_cancellation`, `::test_deep_facts_stop_soon_when_stale`; `tools/bench_preview.py --typing --pause 470` |
| Extended rules: each found, none on the built-in template | `test_ats.py` (per rule), `test_ats_corpus.py` (crafted templates in every tier incl. deep; no finding outside `expect` + `also`; the default in 5 layouts, and sample / typical / large in every date format) |
| PDF reader on Typst output and damaged input | `test_pdf_reader.py`, `test_matrix.py` (`pdf.read_pdf`, `ats.simparse.parse`, `ats.check(settled)`) |
| Settled tier budget | `tools/bench_preview.py` (`settled` stage: 60 / 90 ms) |

### Manual — `uv run python main.py`, on a COPY of a real database

1. **Email:** open an application and delete the email. The bar turns red
   within a keystroke, Details lists "Email missing", and Show opens Contact.
   Restore it: the bar returns to green or amber.
2. **Date format:** Settings → Date format YYYY, then a new application. The
   bar is amber with `date-format`.
3. **Heading label:** Templates → Duplicate, set the Experience heading to
   "My Journey". The bar is red with `standard-headings`; Show focuses the
   label field.
4. **Two columns:** Source → Customize source, then in `main.typ` replace the
   section loop with a sidebar grid that puts the later sections first, e.g.
   `#grid(columns: (1fr, 2fr), { education(data.education); skills(data.keywords) }, { experience(data.experiences) })`.
   The bar is red with `reading-order`. Revert to built-in: the bar recovers.
   (A plain `#grid(columns: 2, …)` around the loop keeps the content order, so
   the text an ATS extracts is still in order and the check passes; only a
   layout that moves later sections first is caught.)
5. **Package import:** add `#import "@preview/x:0.1.0": *`. An inline error
   appears and no network access happens (run with the network disabled, or
   watch `ss -tpn` for the Python process).
6. **Template picker:** pick the edited template in a resume. Template
   findings are tagged "Template '<name>'". Reopen the application: the
   template is kept.
7. **Perf:** type quickly in a bullet. The preview stays as responsive as
   before (§5.5 numbers in `docs/perf/preview-baseline.md`), and the bar
   settles on the final state.
8. **Settled tier:** stop typing. About half a second later the report may
   gain findings from the PDF itself (Details), without the bar dimming.
   With the default template there are none.
9. **Hidden text:** in a customized source, add
   `#text(fill: white)[kubernetes terraform]` before the section loop. After
   the pause the bar is amber with `hidden-text`.
10. **Sidebar:** step 4's grid also gives `columns` and `section-order`
    after the pause.
11. **Deep tier:** stop typing on the built-in template: about 0.2 s after
    the settled findings, the deep tier adds nothing. Type again right after
    a pause: typing stays smooth. On a resume of 3+ pages the deep tier
    doesn't run (no `template-robustness` / `text-as-graphics` checks).

#### Results
- Not run yet.

## 10. Online ATS checks (docs/plans/ats-online.md)

### Automated

```bash
uv run python tests/test_anonymize.py           # anonymizer, free-text PII, outgoing copy
uv run python tests/test_ats_online.py       # config, strategies, leak scan, transport (loopback only)
uv run python tests/test_ats_online_ui.py    # editor button, review / send gate, settings (offscreen)
uv run python tests/test_matrix.py --quiet   # ats_online.* rows
uv run python tests/test_matrix_ui.py --quiet # "online check: review and send" rows
```

| Guarantee (plan §9) | Covered by |
|---|---|
| Only `sync/client.py` and `ats_online/transport.py` import network modules | `test_ats_online.py::test_only_the_allowed_modules_import_network_modules` (repo-wide AST scan; `tools/fake_ats_server.py` is test-only) |
| `ats_online/` except `transport.py` is offline; transport loaded only at Send | `test_ats.py::test_no_network_imports` (`OFFLINE_PATHS`), `test_ats_online.py::test_transport_is_imported_by_the_dialog_only_at_send`, `test_ats_online_ui.py::test_nothing_sent_before_send_and_sent_equals_reviewed` (`sys.modules`) |
| Off by default; no file written on load | `test_ats_online.py::test_config_defaults_and_never_written_on_load`, `test_ats_online_ui.py::test_button_hidden_by_default` |
| One call per provider, no redirect, https only, size cap, timeout | `test_ats_online.py::test_transport_*` (127.0.0.1 server counting connections; non-loopback cases with sockets patched to raise) |
| Nothing sent before confirmation; declined confirmation sends nothing | `test_ats_online_ui.py::test_nothing_sent_before_send_*`, `::test_declined_confirmation_sends_nothing` |
| What is sent is what was shown | the same test (recorded objects are the reviewed ones), `test_ats_online.py::test_affinda_builtin_end_to_end_loopback`, `test_ats_online_ui.py::test_end_to_end_loopback` (server bytes == reviewed body) |
| No original value in outgoing data | `test_ats_online.py::test_leak_scan_clean_on_real_resumes` (sample / typical / large, two seeds), `test_anonymize.py::test_typical_has_no_original_left` |
| Leaks block Send until fixed or acknowledged; edits clear the tick | `test_ats_online_ui.py::test_unacknowledged_leak_blocks_send`, `::test_edit_clears_the_tick_and_rebuilds` |
| The resume is never modified | `test_ats_online_ui.py` (`main` JSON equal before / after), `test_anonymize.py::test_anonymize_sample` |
| Free text: own values everywhere; patterns and suggestions only in the summary | `test_anonymize.py::test_summary_repeated_mentions` (a name, phone, city / country, email, URL, handle, each twice; own and someone else's), `::test_free_text_personal_values`, `test_ats_online_ui.py::test_anonymize_suggested_word` |
| Eden AI: three calls to its host, only the upload carries the PDF, delete after a failed parse | `test_ats_online.py::test_edenai_*`, `::test_calls_stay_on_the_provider_host`, `test_ats_online_ui.py::test_edenai_in_the_dialog_loopback` |
| Template editor: the sample with the edited template; the library's values are leak-scan needles | `test_ats_online_ui.py::test_template_editor_online_check`, `test_anonymize.py::test_sample_sent_as_typed_with_library_needles` |

Full manual checklist, with a safe test sandbox (a copy of your database,
sync off, real files never written): `docs/manual-checklist-online-ats.md`
(`tools/test_sandbox.py`, tested by `tests/test_test_sandbox.py`).

### Manual: `uv run python main.py`, on a COPY of a real database

This sends the ANONYMIZED copy you review to Affinda and / or Eden AI (your
accounts). There
are no custom providers: the only way to check online is a built-in one.

1. With online checks off, no "Check online…" button appears in the resume
   editor, and `~/.resumegen_ats_online.json` does not exist.
2. Settings → Online checker: enable, tick *Use Affinda*, region + API key,
   Save. Reopen a resume: the button appears.
3. Check online → Next: the review page shows a PDF that looks like the real
   one (same sections, similar line breaks, same page count) with stand-in
   names, places and employers; dates and skills as typed. Nothing has been
   sent yet.
4. Put a client's name in the summary (before opening the check): it is
   amber with a "Anonymize" button; press it. The same name in a bullet is
   not suggested (select it instead). Select part of a two-word phrase in
   another field: "Anonymize selection" (and the right-click entry) replace
   the whole words in every field, same length and capitals. Type your own surname into a field on
   the review page: the leak scan lists it in red and Send stays disabled
   until you fix it or tick "Not private, send anyway".
5. Tick "I reviewed what will be sent", press Send, confirm: one request to
   `resume-parser.<region>.affinda.com`; Eden AI: three to `api.edenai.run`
   (upload, parse, delete).
6. Results: the table of what Affinda read next to your real values (✓ / ≈ /
   ✗), then the findings; "Online: N issues" (or "passed") on the editor
   button; after an edit it reads "(older version)". Double-click a row or
   Show on a finding opens the field.
   (Redirects, timeouts and the one-call limit are covered by the automated
   transport tests on loopback.)
7. Template editor: "Check online…" sends the sample resume with the template
   as edited (see the checklist, §8c).

### Settings tabs and provider accounts (manual, NOT YET RUN)

1. Settings has the tabs Templates, Generator, Sync, Online checker, About.
   Templates → "Edit templates…" opens the Templates page. Save on Templates
   and on Generator both save the default template, date format, section
   order and PDF download settings.
2. Online checker: tick *Use Affinda* with no API key → Save refuses ("API
   key is required"). Fill in region and key → saved. Reopen
   Settings: the fields are filled in, and the status line shows only the
   key's last 4 characters. `ls -l ~/.resumegen_ats_online.json` →
   `-rw-------`. The database file does not contain the key
   (`grep -c <key> <db>` → 0).
3. Online checker → Anonymizer: set Contact · Location to "Send as typed",
   Save, open "Check online…": the review shows your real location; the
   config file has `"field_rules": {"contact": {"location": "keep"}}`.
   "Restore defaults" + Save removes it.
4. About shows the three storage locations (database: synced; the two JSON
   files: this computer only).

### Provider trial with the synthetic sample (docs/ats-online-trial.md)

Automated: `tests/test_ats_online.py` (`test_online_trial_*`, loopback).
Manual: with your own Eden AI (sandbox key first) and Affinda accounts, follow
docs/ats-online-trial.md. It needs your approval for each provider (type
`send`). Then share the `online-trial-*/` folder path.
