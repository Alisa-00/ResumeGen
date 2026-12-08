# Preview performance: baseline, target, Typst switch

Measured 2026-12-04. Goal: the application-wizard preview (`StepPreview`) updates
on each keypress, with no loss of PDF correctness.

**Machine / stack:** 2 vCPU (AMD Ryzen 7 7800X3D host), Python 3.12.13,
PySide6 6.12.1, typst-py 0.15.2 (WeasyPrint 70.0 for the historical baseline),
Linux, `QT_QPA_PLATFORM=offscreen`.

**Fixtures:** synthetic data from `tools/perf_fixtures.py`, using the Noto Sans font.
- `typical`: 1 page, 3 jobs × 4 bullets
- `large`: 3 pages, 8 jobs × 8 bullets

**Reproduce:**

```bash
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50 --chars 40
uv run python tests/test_pdf_correctness.py
uv run python tests/test_preview_scheduling.py
```

---

## 0. Outcome (current state)

Two changes after the trial:

- **Typst is the only PDF engine.** WeasyPrint, Jinja2, `pdf/convert.py` and
  `templates/html/` are removed (they remain in git history).
- **The 500 ms debounce is replaced by latest-wins scheduling** (backlog #1 and #3 below):
  - A change renders on the next event-loop turn.
  - Changes made during a render cause exactly one follow-up render with the newest state.
  - Saves are deferred 1 s after the preview settles. They save the last state that
    rendered successfully, and are flushed on Download, Back, hide and close.
    Measured on a real disk (xfs), a commit is 2.2 ms p50 with spikes to 41 ms,
    too slow to run on the UI thread at every keystroke.

Real `StepPreview`, 40 keystrokes (p50 / p95 ms):

| | typical, 8 chars/s | typical, 20 chars/s | large, 8 chars/s | large, 20 chars/s |
|---|---:|---:|---:|---:|
| Renders | 40 / 40 keys | 40 / 40 keys | 40 / 40 keys | 40 / 40 keys |
| **Keypress → painted** | **11.8 / 12.4** | **11.3 / 11.7** | **23.7 / 25.6** | **22.7 / 23.8** |
| ↳ Typst engine | 5.5 / 5.8 | 5.4 / 5.7 | 16.2 / 18.3 | 15.6 / 16.4 |
| ↳ Hand-off + load | 4.8 / 5.3 | 4.4 / 4.6 | 5.3 / 5.5 | 5.1 / 5.3 |
| Max event-loop lag | 5.0 | 0.0 | 5.2 | 4.8 |

**All Phase 1 budgets pass**, including the 50 ms stretch target. Before: 2.2–4.2 s
while typing (no updates until typing stopped), and 0.5–0.8 s per isolated keystroke.

**Margins.** They come from the `resume_template` settings and apply to every page,
0 mm included. `tests/test_pdf_correctness.py` checks 0 mm, 2 mm and uneven
(3/10/5/12 mm) margins on every page of a 3-page resume.
- The old HTML template put margins on `body`, so only page 1's top and the last
  page's bottom had them. That bug is gone with it.
- At 0 mm the old and new layouts paginate the same (3 pages, text at the paper
  edge). At 8 mm Typst gives 4 pages, because the margins now apply to every page.

**Resume document (1.0, 2026-12-05).** The preview now renders from the
application's in-memory resume document (`resume/doc.py`). The UI thread
serializes `main` (`get_state` span, ≤ 0.2 ms) and the worker builds the view
model and compiles (`resume/render.py:render_main`). There is no DB connection,
`get_resume_data` or override assembly per keypress any more, so the bench's
"data" stage is just the view model (`template_render`):

| | typical, 8 chars/s | typical, 20 chars/s | large, 8 chars/s | large, 20 chars/s |
|---|---:|---:|---:|---:|
| **Keypress → painted** (p50 / p95) | **11.0 / 12.7** | **10.6 / 11.8** | **22.7 / 25.0** | **21.6 / 22.1** |
| ↳ data (view model) | 0.2 / 0.2 | 0.2 / 0.2 | 0.4 / 0.5 | 0.4 / 0.5 |
| ↳ Typst engine | 5.6 / 6.4 | 5.5 / 6.3 | 16.3 / 18.0 | 15.5 / 16.1 |
| Max event-loop lag | 5.2 | 4.6 | 5.8 | 5.0 |

Headless "data" p95: 0.1 ms typical, 0.3 ms large (was DB connect 0.5 +
`get_resume_data` 0.3–0.7 + assemble + template). Typing p95 is within run-to-run
noise of the earlier numbers (two re-runs of typical at 8 chars/s: 12.2 and
12.0 ms). The engine dominates.

**ATS checker (1.1, 2026-12-06).** After each preview the PDF's text is
extracted (`pdf/extract.py`, QtPdf) and checked (`ats.check`). It runs as its own
pool task `CHECK_DELAY_MS` (25 ms) after the preview is handed over, and only if
nothing was edited meanwhile, so keypress → painted does not include it.

Headless, 50 warm runs (p50 / p95 ms):

| | typical | large |
|---|---:|---:|
| `ats_extract` (QtPdf page text) | 4.3 / 4.5 | 7.9 / 8.3 |
| `ats_rules` | 1.1 / 1.2 | 4.4 / 4.5 |
| **`ats`** (budget 20 / 30) | **5.5 / 5.7** | **12.4 / 12.7** |

Real `StepPreview`, 40 keystrokes (p50 / p95 ms):

| | typical, 8 chars/s | typical, 20 chars/s | large, 8 chars/s | large, 20 chars/s |
|---|---:|---:|---:|---:|
| **Keypress → painted** | **11.9 / 12.8** | **11.0 / 12.4** | **23.5 / 25.8** | **24.2 / 27.9** |
| ↳ Typst engine | 6.3 / 7.1 | 5.9 / 7.2 | 17.1 / 18.9 | 15.8 / 18.2 |
| ↳ Hand-off + load | 4.7 / 5.2 | 4.3 / 5.1 | 5.4 / 5.7 | 5.1 / 5.6 |
| ↳ Paint | 0.3 / 0.4 | 0.3 / 0.4 | 0.3 / 0.5 | 0.3 / 0.4 |
| ATS checks run | 40 / 40 | 40 / 40 | 40 / 40 | 19 / 40 |
| `ats` | 5.4 / 6.2 | 5.2 / 6.0 | 11.8 / 12.9 | 12.2 / 14.0 |
| Max event-loop lag | 5.5 | 5.2 | 6.8 | 9.3 |

The same machine without the checker (the 1.0 code, measured the same day):
11.7 / 12.7, 10.6 / 11.3, 21.5 / 25.6 and 21.2 / 23.9 ms keypress → painted,
max lag 4.4–5.5 ms. At 20 chars/s on the large resume, keys arrive while a
check runs, so `ats` checks are skipped for stale states (19 of 40 ran).

**Why the check waits.** QtPdf holds the GIL through each call (`getAllText`
of a large page is ~4 ms) and PDFium's global lock. Run as the tail of the
render task, the check overlapped the UI thread loading the same PDF:
hand-off + load went from 5 to 10–18 ms, and event-loop lag reached 21 ms.
Started right after the hand-off, it moved to the paint instead (0.3 → 12 ms).
Waiting `CHECK_DELAY_MS` lets the preview load and paint first. The bar is
dimmed when the next render starts, not on the keystroke, so `coalesce_wait`
stays at 0.1–0.2 ms.

**Extended checker tiers (2026-12-06,
`docs/plans/ats-checker-extended.md`).** The per-render check (`fast`) gained
three text rules and the compiler's section markers; two more tiers run off
the keystroke path:

- `settled`: `SETTLE_MS` (400 ms) after the fast report, if nothing changed:
  `pdf/read.py` (pure Python) + the structure, geometry and simulated-parser
  rules. It never dims the bar.
- `deep`: right after the settled tier, if nothing changed: ~8 variant
  renders + rasters, ~160–270 ms on the sample / typical fixture, ~660–800 ms
  on the large (4-page) one. An edit stops it at the next render, check or
  raster page.

The deep tier runs automatically (no button) for resumes of up to
`DEEP_MAX_PAGES` (2) pages. Max event-loop lag, `--typing`, 40 keys
("pause" = `--pause MS`, a pause after every 10 keys, so keys land while the
later tiers run):

| | typical (1 page) | large (4 pages) |
|---|---:|---:|
| deep tier off | 5.3–6.4 | 7.2–7.8 |
| deep, stopped only between variants: no pause / pause 470 ms | 10.5 / 42–57 | 31–32 / 33–38 |
| deep, `ats/cancel.py` checkpoints: no pause / pause 470–600 ms | 8.8 / 7.5–10.4 | (skipped) 7.5 / 10.3–10.6 |
| large with the page limit lifted, checkpoints on | | 32–44 (FAIL) |

Two causes. (1) Typing resumed into the deep tier: the worker's pure-Python
work (a variant's `read_pdf`, ~25 ms, and its settled rules, ~30 ms) ran on
after the edit and competed for the GIL with the UI and the keystroke's render
(its Typst compile went from 6 to 31 ms). Fixed by `ats/cancel.py`: the
worst gap between checkpoints is now ~5 ms. (2) On 4 pages, even with no
typing, the QtPdf calls (variant text extraction, page rasters) hold the GIL
and PDFium's global lock, which the preview also uses (variants only: ~31 ms,
rasters only: ~49 ms). Not cancellable, hence the page limit.

Headless, 50 warm runs (p50 / p95 ms):

| | typical | large |
|---|---:|---:|
| **`ats`** (fast, budget 20 / 30) | **5.8 / 6.0** | **14.7 / 15.3** |
| `ats_read` (pdf/read.py) | 9.6 / 10.5 | 29.6 / 33.7 |
| `ats_settled_rules` | 4.3 / 5.2 | 28.7 / 30.5 |
| **`settled`** (budget 60 / 90) | **14.0 / 14.9** | **58.5 / 63.1** |

Real `StepPreview`, 40 keystrokes at 8 chars/s: keypress → painted p95 14.2
(typical) / 26.4 ms (large), max event-loop lag 6.0 / 12.2 ms. The settled
tier ran once per run, after the last keystroke (typing at 8 chars/s never
pauses for 400 ms). The reader holds the GIL in short slices (regex, zlib), so
a keystroke during a settled check still renders; the lag numbers above
include the run where it overlapped.

Calibration corpus (`tests/test_ats_corpus.py --table`; every tier the editor
runs, deep included, scope all; "found" lists only the extended rules; the
extra findings of header-contact, hyphenated and placed-skills are correct and
listed in their `also`):

| case | expected | found (extended rules) | recall |
|---|---|---|---|
| default (5 layouts) | — | — | clean |
| glued | word-boundaries | word-boundaries | 1/1 |
| header-contact | header-footer | header-footer, parsed-contact | 1/1 |
| hyphenated | hyphenation | hyphenation, parsed-jobs | 1/1 |
| narrow-headings | template-robustness | template-robustness | 1/1 |
| no-title | pdf-metadata | pdf-metadata | 1/1 |
| outlined-text | text-as-graphics | text-as-graphics | 1/1 |
| placed-skills | section-order | overlap, section-order | 1/1 |
| rotated | rotated-text | rotated-text | 1/1 |
| sidebar | columns, reading-order, section-order, template-robustness | columns, section-order, template-robustness | 4/4 |
| tiny-text | tiny-text | tiny-text | 1/1 |
| white-text | hidden-text | hidden-text | 1/1 |
| wrong-link | link-targets | link-targets | 1/1 |

Precision gate: the built-in template on the sample, typical and large
fixtures × date formats MMM YYYY / YYYY / MM/YYYY × 9 layout variants (81
renders, deep tier on the default layout) gives no finding from any extended
rule. `tests/test_ats_corpus.py` now enforces part of it on every run: the
default case's 5 layouts, and sample / typical / large in the 3 date formats
(deep tier up to 2 pages).

The sections below are the original baseline and trial, kept for reference.

---

## 1. Target (Phase 1)

Reference: the `typical` fixture. `large` may use 1.5× the budget.
`tools/bench_preview.py` enforces these and exits 1 when one is missed.

| Metric | Target |
|---|---|
| **Keypress → updated page painted, p95** | **≤ 100 ms** (stretch: 50 ms) |
| Event-loop lag while typing (max) | ≤ 16 ms, so no dropped frames and typing never stutters |
| Staleness while typing at 8 chars/s | Never more than 1 render behind |

| Stage | Budget (ms) |
|---|---:|
| Debounce / coalesce wait | 16 |
| `_get_state` (UI) | 3 |
| Data: view model from the document (before 1.0: DB connect + `get_resume_data` + assemble + template) | 5 |
| **PDF engine** | **60** |
| Hand-off + `QPdfDocument` load | 6 |
| First page paint | 10 |

---

## 2. How a keypress travelled before the switch (measured)

### Headless: one render per call, 50 warm runs (p50 / p95 ms)

| Stage | WeasyPrint typical | WeasyPrint large | Typst typical | Typst large |
|---|---:|---:|---:|---:|
| DB connect (schema + migrate + stamp) | 0.4 / 0.5 | 0.4 / 0.5 | 0.5 / 0.5 | 0.4 / 0.5 |
| `get_resume_data` (N+1 queries) | 0.3 / 0.3 | 0.6 / 0.7 | 0.3 / 0.3 | 0.6 / 0.7 |
| Assemble | 0.0 / 0.1 | 0.1 / 0.1 | 0.0 / 0.1 | 0.1 / 0.1 |
| Template (Jinja / JSON view model) | 0.2 / 0.2 | 0.4 / 0.6 | 0.1 / 0.1 | 0.2 / 0.2 |
| **Engine** | **100 / 114** | **226 / 245** | **5.2 / 5.6** | **14.9 / 16.2** |
| ↳ WeasyPrint layout | 55 / 58 | 156 / 176 | n/a | n/a |
| ↳ WeasyPrint `write_pdf` (incl. font subsetting) | 45 / 58 | 67 / 75 | n/a | n/a |
| Cold first render (engine) | 154 | n/a | 12.9 | n/a |

### Real `StepPreview`: one key every 800 ms, so every key gets its own render (p50 / p95 ms)

| Stage | WeasyPrint typical | WeasyPrint large | Typst typical | Typst large |
|---|---:|---:|---:|---:|
| **Keypress → painted** | **623 / 672** | **754 / 802** | **512 / 538** | **524 / 552** |
| Debounce wait (`DEBOUNCE_MS = 500`) | 500 / 526 | 500 / 526 | 500 / 526 | 500 / 526 |
| `_get_state` | 0.1 / 0.2 | 0.2 / 0.3 | 0.1 / 0.1 | 0.2 / 0.3 |
| Thread-pool wait | 0.1 / 0.2 | 0.1 / 0.1 | 0.1 / 0.1 | 0.1 / 0.1 |
| Data (in worker) | 1.1 / 1.4 | 1.8 / 1.9 | 1.0 / 1.1 | 1.5 / 1.9 |
| **Engine** | **120 / 141** | **256 / 270** | **5.6 / 6.2** | **16.2 / 18.5** |
| Hand-off + temp file + `QPdfDocument` load | 2.8 / 3.0 | 3.4 / 3.6 | 4.6 / 5.0 | 5.6 / 6.3 |
| First paint | 0.6 / 0.7 | 0.7 / 0.9 | 0.5 / 0.7 | 0.7 / 0.9 |
| Save (chained after each render) | 0.2 / 0.3 | 0.3 / 0.4 | 0.2 / 0.3 | 0.3 / 0.4 |
| **Max event-loop lag** | 15.9 | **20.5 (8 frames dropped)** | 4.3 | 6.3 |

### Real `StepPreview`: continuous typing at 8 chars/s (30 keys, 125 ms apart)

| | WeasyPrint typical | WeasyPrint large | Typst typical | Typst large |
|---|---:|---:|---:|---:|
| Renders during 30 keystrokes | **1** | **1** | **1** | **1** |
| Keypress → painted, p50 / p95 (ms) | 2351 / 4101 | 2498 / 4248 | 2239 / 3990 | 2250 / 4000 |

**What this shows:**

1. **The trailing 500 ms debounce controls latency.** Every key restarts the
   timer, so while the user keeps typing *the preview never updates*: one render
   after they stop, 2–4 s late. Even with pauses between keys, 500 of the 512–800 ms
   is the debounce. The choice of engine does not change this.
2. **WeasyPrint misses the engine budget by 2–4×** (114 ms p95 typical, 245 ms large).
   It is pure Python, so it competes with the UI thread for the GIL. On `large` this
   dropped frames (20.5 ms lag) even with only one render in flight.
3. **Typst is about 20× faster** (5.6 / 16.2 ms p95) and its compile **releases the GIL**.
   Measured with identical loops: the UI thread keeps 99% of its throughput while
   Typst compiles, against 51% next to pure-Python work. Event-loop lag stays ≤ 6.3 ms.
4. **The plan expected per-render DB work to be costly; it is not.** Reconnecting
   (schema/migrate/stamp) plus the N+1 queries cost about 1–2 ms. In-memory assembly
   is therefore low priority.
5. The display side (hand-off, temp file, load, paint) is 3–6 ms. Paint is measured
   on the offscreen platform and may be higher on a real GPU and display.

### Where WeasyPrint's time goes (cProfile, 20 renders, typical)

- **About 31%:** `fontTools.varLib.instancer`. Noto Sans is a *variable* font, and
  WeasyPrint creates a static instance of it again on every render.
- Line breaking (`get_first_line`), percentage resolution, and glyph-table work in fontTools.
- Repeated every render: parsing the user-agent and author CSS, and creating an
  SSL context in the default URL fetcher (about 2.7 ms).

---

## 3. Typst trial (Phase 3, historical)

- **Engine:** `pdf/typst_engine.py`.
- **Template:** `templates/typst/default.typ` (now split into `templates/typst/default/`), a port of `default.html` + `default.css`.
- **How to switch:** set `RESUMEGEN_PDF_ENGINE=typst` (the default is still `weasyprint`).
  The switch was in `resume/generator.py::_render` (removed in 1.0). Any Typst error fell back to
  WeasyPrint for that render.
- **How data reaches the template:** one JSON string through `sys.inputs`. User text
  is never parsed as Typst markup.

### Gate

| Gate | Result |
|---|---|
| Engine p95 ≤ 60 ms (typical), ≤ 90 ms (large) | **PASS**: 6.2 ms / 18.5 ms (in the app) |
| Event-loop lag ≤ 16 ms | **PASS**: max 6.3 ms (WeasyPrint: 20.5 ms, FAIL) |
| Correctness suite | **PASS**: 5/5 (see below) |
| End-to-end ≤ 100 ms | **Not met yet**: blocked by the 500 ms debounce (Phase 2). Without the debounce, the measured Typst stages add up to about 12 ms (typical) / 24 ms (large) at p50 |

### Correctness (`tests/test_pdf_correctness.py`, both engines, both fixtures)

| Check | WeasyPrint | Typst |
|---|---|---|
| Every page A4 | PASS | PASS |
| Text extracts in document order (names, every bullet, dates) | PASS | PASS |
| All mailto / contact / org / school / project links clickable | PASS | PASS |
| Every font embedded | PASS | PASS |
| User text such as `#set page(width: 1pt) *bold* $x^2$ <b>tag</b> {{ jinja }}` stays literal | PASS | PASS |
| Page-1 pixels that differ from WeasyPrint (100 dpi) | n/a | 4.4% typical / 6.1% large |
| Page count | 1 / 3 | 1 / **4** |

**Notes on parity:**

- **The remaining pixel difference** is sub-pixel glyph placement (different text
  shapers). Line breaks matched on every line of the pages compared by eye
  (typical page 1, large page 2). The diff PNGs from the test cover page 1 of both.
- **Page count** (3 vs 4 on `large`) comes from an *existing quirk*.
  - `default.html` sets the page margins on `body`, so WeasyPrint applies them only
    to the top of page 1 and the bottom of the last page. Pages 2+ have text right
    at the paper edge.
  - Typst applies the margins to every page.
  - Confirmed: WeasyPrint with the same margins moved to `@page` also gives **4** pages.
  - So the Typst output is the correct one. The HTML template is left unchanged.
- **Missing fonts:**
  - WeasyPrint lets fontconfig pick a substitute (Arial → Noto Sans here). Typst would
    have used its bundled Libertinus Serif.
  - `_font_stack` now adds `fc-match`'s substitute when the chosen font is missing,
    so both engines use the same face (verified: Noto Sans for Arial).
  - Without `fc-match` (Windows/macOS) the template fonts are normally installed.
- **Extras in Typst output:**
  - The PDF is *tagged* (structure for accessibility). As with WeasyPrint's h1/h2,
    the name and section titles are real headings (PDF outline).
  - Files are about 2× larger: 34 KB vs 15 KB typical, 71 KB vs 22 KB large.

---

## 4. Phase 2 backlog, ranked by measured impact

Status: #1, #2 and #3 are done (see section 0). #6 is done by the 1.0 resume document (no DB reads per render). #5 is moot (WeasyPrint removed); #7 is moot (the HTML template is gone).

| # | Change | Measured gain | Effort |
|---|---|---|---|
| 1 | **Replace the 500 ms trailing debounce with latest-wins coalescing**: render at once when idle, re-render with the newest state when the current render finishes | −500 ms on every keypress; makes updates *during* typing possible (today: 1 render per burst) | Small, `StepPreview` only |
| 2 | **Make Typst the default engine** (keep WeasyPrint as the fallback) | Engine 120–256 → 6–18 ms; no GIL stalls | Done behind the switch; needs a decision, plus `typst` in requirements (done) |
| 3 | Separate save from render (own idle timer), and stop gating renders on `_is_processing` | Removes save (0.2–0.4 ms) from the chain; mostly simpler concurrency | Small–medium |
| 4 | `QBuffer` load + double-buffered `QPdfDocument`, keep scroll position | Hand-off 3–6 ms → about 2 ms; no flash or scroll jump | Small, `pdf/display.py` |
| 5 | If WeasyPrint is kept: cache `FontConfiguration` + parsed CSS, avoid the variable-font re-instancing (static font files), no URL fetcher | About 30–40% of WeasyPrint engine time (still above 60 ms) | Medium |
| 6 | In-memory assembly from `StepPreview._resume_data` | About 1–2 ms | Medium (cache invalidation) |
| 7 | Margins on `@page` in `default.html` (fixes pages 2+) | Correctness, not speed. Changes WeasyPrint output, so needs sign-off | Small |

With #1 + #2, the measured Typst stages add up to about **12 ms (typical) / 24 ms (large)**
at p50 (about 13 / 28 ms at p95) from keypress to painted, well inside the 100 ms target and the 50 ms stretch.
That number has to be re-measured after #1 lands.
