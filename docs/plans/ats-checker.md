# Plan: Local ATS checker + template editor

> **For the implementing agent.** This document stands alone. It is meant to be executed in a separate worktree of the ResumeGen repo, branched from `develop` at `d6dabb6`.
>
> - Follow `AGENTS.md`: code style, `from __future__ import annotations`, parameterized SQL, no DB commit per keystroke.
> - Always run Python with `uv run python …`.
> - Do not run deployment or infra commands.
> - Work in the order of §9. Every step must leave all tests green.
> - §0 lists behaviour that **must not break**. Treat it as an acceptance checklist.
> - **Nothing in this plan may open a network connection** (§4). There are no new dependencies.

## Context

ResumeGen re-renders the resume preview on every keystroke. The flow is: `ui/wizard/step_preview.py` → a `QThreadPool` worker → `resume/render.py:render_main` → `pdf/typst_engine.py` (Typst). Nothing tells the user whether an ATS (applicant tracking system) can parse the PDF. An ATS extracts the PDF's text, splits it into sections by heading, and pulls out contact details, jobs and dates. A resume that looks fine can still lose content or scramble its order in that step.

**Goal.** An **ATS checker** that:
- is part of the resume generation pipeline and runs on every render, just like the preview;
- is static and local: no internet, no existing online checkers, no data leaving the machine;
- returns **pass / no pass**, and for each problem a finding that says what is wrong, why it matters and how to fix it;
- shows a **horizontal bar** (green / amber / red) under the editor header, and an **inline panel** with the details;
- applies to **resumes and templates**. That requires a new **template editor** with:
  - a user-friendly **Layout** form,
  - a **Source** (Typst) code editor with a **file selector** when a template has several files,
  - a live preview and the same ATS bar.

**Measured on this repo** (2 vCPU sandbox; `tools/perf_fixtures.py`: typical = 1 page, large = 4 pages):

| Step | typical | large |
|---|---|---|
| Typst compile (warm) | ~1.5–2 ms | ~3 ms |
| `view_model(main)` | 0.10 ms | 0.31 ms |
| QtPdf (PDFium, already in PySide6) text extraction, on a worker thread | ~5 ms | ~13 ms |
| Worst main-thread stall while the worker extracts in a loop | 5.4 ms | 7.1 ms |
| `Compiler.query("heading", field="body")` after a compile | < 0.1 ms | < 0.1 ms |
| New `typst.Compiler` sharing one `typst.Fonts()` + first compile | 3 ms | n/a |

So the checker fits in every render. Today's keypress → painted p95 is 12.7 / 25 ms against a 100 ms target (50 ms stretch).

**Verified typst-py 0.15.2 behaviour** (relied on in §5):
- `Compiler.query` queries the input of the **last compile**. Compiling from **bytes** (`compile(input=b"...")`) breaks a later query: `file not found … __typst_py_bytes__.typ`. **Always compile from a file path.**
- A compiler created with no input, compiled with `input=<path>, root=<dir>`, queries correctly.

**Decisions (from the user):**
- The template editor has **both** a Layout options form and a Typst **source editor**. When a template has several editable files, a **selector** chooses which one is in the editor.
- Use the same application editor view/wizard UI view layout for the template editor, you can add specific/different elements to the template editor as needed.
- Findings open in an **inline collapsible panel** in the editor. It updates as you type, and each finding has a **Show** button.
- **Job-posting keyword match is not part of the checker.** Commercial "ATS checkers" mix two things:
  1. **Parseability**: can an ATS extract and split up the resume correctly? This depends only on the resume and template, and it has a clear pass/fail. This plan.
  2. **Match rate**: how well the resume's keywords cover one job posting. That is relevance ranking, which recruiters use to search and rank candidates. It needs the posting text, it is a score rather than a pass/fail, and it differs for every job.

  Match rate is a separate later feature ("Job match"). It can reuse this plan's bar, panel and rule registry. It also needs a Job description field in wizard step 1: `job_application.job_posting_description` exists, but no UI sets it.
- **A later version adds online checks** that only ever receive a **anonymized** resume. Not built now. §4.3 fixes the constraints the design must keep.

**Decisions made in this plan** (change them here if needed):
- **Pass** means no `fail` finding. A `warn` finding shows amber but does not fail.
- **Download is never blocked.** The bar is the signal.
- **`APP_VERSION` → (1, 1).** Templates get two columns. A 1.0 client can still read the file and renders the built-in layout.
- **`DOC_VERSION` stays 1.** The new style keys are additive and filled in by `_normalize`. Bumping it would make 1.0 clients refuse synced documents.
- A **template picker** in the resume editor header (§7.5). Without it, a resume can't adopt a template other than its profile's or the default one.

---

## 0. Must not break

### 0.1 Checklist (each needs a test or a manual check in §10)

**Resume editor (`StepPreview`):**
- **Live preview stays latest-wins:**
  - it renders on the next event-loop turn;
  - while a render is in flight, it runs one follow-up render with the newest state;
  - the "Updating…", "Preview updated" and "Error: …" statuses keep working.
- The ATS check **must not delay the preview paint**: the PDF is delivered first, the report after it (§5.4).
- **Deferred save** (`SAVE_IDLE_MS`) saves the last state that rendered successfully. It is flushed on Download, Back and `hideEvent`. The **Save Application** button saves now.
- **Download PDF** is refused while a render is in flight or the state is dirty. It never consults the ATS result.
- **Section controls, per-item reset / save to library, Refresh from library, clone:** unchanged. `tests/test_entry_points.py` stays green.
- **The worker opens no DB connection.**

**PDF output:**
- **The built-in template is unchanged:**
  - With **default layout options** (every existing template and document) it produces the **same PDF** as today.
  - Every assertion in `tests/test_pdf_correctness.py` holds: A4, reading order, clickable links, embedded fonts, markup injection rendered literally, margins on every page.
- **User text is never parsed as Typst markup.** That includes every new layout string (heading labels, separator), which travels as data in `sys.inputs.data`.

**Templates:**
- **Existing template rows keep working unchanged:** `layout` NULL and `files` NULL mean today's output.
- **The Settings → Default template combo still lists templates**, including "— none —".
- **`snapshot_style` precedence is unchanged:** profile `resume_config.template_id`, then `app_settings.default_template_id`, then `STYLE_DEFAULTS`.

**Documents:**
- **1.0 documents load without errors.** They show no spurious "modified" marker and no spurious Refresh conflict, so `_normalize` must fill the new keys on **both** `origin.style` and `main.style`.
- **A clone still copies the document verbatim.**

**Sync / versions:**
- `test_sync.py` passes.
- The file is stamped 1.1.
- `is_compatible` rules are unchanged.
- Per-machine settings never go into `app_settings` (§4.3).

**Performance:**
- `tools/bench_preview.py` budgets still pass: keypress → painted p95 ≤ 100 ms (stretch 50 ms), loop lag max 16 ms.
- The new `ats` stage has its own budget (§5.5).

**Tests:**
- Every existing test command in `AGENTS.md` stays green.
- `tests/test_resume_doc_parity.py` compares the **pre-1.0 view-model keys**. Its `normalize()` must drop the new additive `style.layout` key, and a comment there must say so.

---

## 1. Terms

| Term | Meaning |
|---|---|
| **Rule** | One check, with an id, a scope, a default severity and a function `CheckInput -> Iterable[Finding]`. |
| **Finding** | One problem: rule id, severity, scope, title, message, hint and an optional location. |
| **Severity** | `fail` (the resume does **not pass**) or `warn` (risky, still passes). |
| **Scope** | `template` (caused by layout, typography or source) or `content` (caused by what the user wrote). The template editor runs only `template` rules. The resume editor runs all of them. |
| **Report** | All findings plus the ids of rules that passed. `passed` is true when there is no `fail` finding. |

---

## 2. The checker: `ats/` (new package, Qt-free, no I/O, no network)

### 2.1 Modules
```
ats/
├── __init__.py      # check(inp) -> Report ; re-exports model types
├── model.py         # Finding, Location, Report (+ to_json)
├── facts.py         # PdfFacts, TypstFacts, CheckInput, normalize(), required_strings()
├── headings.py      # standard heading synonyms per section kind
└── rules/
    ├── __init__.py  # RULES: list[Rule] (registry, like resume/sections/__init__.py)
    ├── _base.py     # Rule dataclass, helpers
    ├── parse.py     # rules over the extracted PDF text + Typst facts
    ├── template.py  # rules over style / layout
    └── content.py   # rules over main / the view model
```

### 2.2 Types (sketch)
```python
Severity = Literal["fail", "warn"]
Scope = Literal["template", "content"]

@dataclass(frozen=True)
class Location:
    kind: str                 # section kind ("contact", "experience", ...)
    uid: str | None = None    # main node uid (item / bullet / website)
    field: str | None = None  # node field ("email", "start_date", ...)

@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: Severity
    scope: Scope
    title: str        # short, shown in the bar ("Email missing")
    message: str      # what is wrong, concretely
    hint: str         # why it matters to an ATS + how to fix
    location: Location | None = None

@dataclass(frozen=True)
class Report:
    findings: tuple[Finding, ...]
    passed_rules: tuple[str, ...]
    @property
    def passed(self) -> bool: ...          # no "fail" finding
    def to_json(self) -> dict: ...          # stable, for tests and future providers

@dataclass(frozen=True)
class PdfFacts:            # from pdf/extract.py
    pages: tuple[str, ...]  # raw text per page, as PDFium extracts it
    page_size_pt: tuple[float, float] | None

@dataclass(frozen=True)
class TypstFacts:          # from pdf/typst_engine.py
    headings: tuple[str, ...]   # heading bodies flattened to text, document order
    image_count: int
    warnings: tuple[str, ...]   # this compile's warning messages

@dataclass(frozen=True)
class CheckInput:
    main: dict            # the document's main (locations, raw user text)
    view: dict            # resume/render.py:view_model(main)
    pdf: PdfFacts
    typst: TypstFacts
    scope: Literal["all", "template"]
```

### 2.3 `check(inp) -> Report`
- Runs every rule in `RULES` order. In `scope="template"` it runs only `template` rules.
- **It is deterministic:** no clock reads except `date-sanity`'s "today", which goes through `inp` (`CheckInput.today: date`), so tests can fix it.
- **A rule that raises becomes a `fail` finding**, `rule_id="checker-error"`, "Checker error in <rule>: <exception>", and the remaining rules still run. A checker bug must never break the preview.
- **Findings are sorted:** fail before warn, then by `RULES` order.
- Wrap the call in `trace.span("ats_rules")`.

### 2.4 Text normalization (`facts.normalize`)
Used for every text comparison. Move `_norm` from `tests/test_pdf_correctness.py` here and extend it:
1. Unicode NFKC. This also folds ligatures (ﬁ → fi).
2. Fold quotes and dashes: `’ ‘ ‚ ′` → `'`, `“ ” „ ″` → `"`, `– — ‒ −` → `-`.
3. Remove soft hyphens and zero-width characters (U+00AD, U+200B–U+200D, U+2060, U+FEFF).
4. Collapse all whitespace, including `\r\n` from PDFium, to one space, then strip.
5. `casefold()`. Templates may upper-case names and headings.

### 2.5 Required strings (`facts.required_strings(view) -> list[Expected]`)
`Expected(text, required: bool, anchor: bool, location: Location)`. Only **enabled** sections are included (`view["sections_enabled"]`), in `view["section_order"]`, and empty strings are skipped. Each entry carries the `Location` of the `main` node it came from: walk `main` with `resume/doc.py:iter_items` alongside the view lists. The view lists are 1:1 with `main` items in order.

| View path | Required | Anchor (used by `reading-order`) |
|---|---|---|
| `contact.name` | yes | yes (first) |
| `contact.email`, `contact.phone` | yes | no |
| `contact.location`, `contact.websites[].label` | no | no |
| `summary` (first 80 chars) | yes | yes |
| `experiences[].position` | yes | **yes** |
| `experiences[].org` | yes | no |
| `experiences[].start` (formatted date) | yes | no |
| `experiences[].bullets[]` (each, full text) | yes | yes (after its job's position) |
| `experiences[].location`, `.org_desc` | no | no |
| `education[].degree`, `.school` | yes | `degree` yes |
| `education[].field` | no | no |
| `projects[].name` | yes | yes |
| `projects[].text` (first 80 chars) | no | no |
| `languages[].name` | yes | yes |
| `keywords[]` | yes | first keyword only |

Long strings are compared after normalization, so line wraps don't matter (hyphenation is off in the built-in template).

### 2.6 Heading synonyms (`ats/headings.py`)
`SYNONYMS: dict[str, tuple[str, ...]]`, keyed by section kind. Compare after `normalize()`, with trailing `:` stripped and `&` → `and`:
- `experience`: experience, work experience, professional experience, employment, employment history, work history, career history, relevant experience
- `education`: education, academic background, education and training, qualifications
- `keywords`: skills, technical skills, key skills, core skills, core competencies, competencies, areas of expertise, expertise, technologies
- `projects`: projects, personal projects, selected projects, key projects
- `languages`: languages, language skills
- `summary`: summary, professional summary, profile, professional profile, about, about me, objective, career objective

`contact` needs no heading.

---

## 3. Rule catalog

All thresholds are module constants next to their rule. "Locates" means the finding carries a `Location`.

### 3.1 Parse rules (`ats/rules/parse.py`), scope `template`

| id | Sev | Condition | Message / hint (summary) |
|---|---|---|---|
| `text-extractable` | fail | the normalized text of all pages has < 20 characters while `required_strings` is not empty | "No readable text in the PDF." The template draws text as shapes or images, or the font has no Unicode mapping. |
| `content-roundtrip` | fail (required) / warn (optional) | an `Expected` string is not a substring of the normalized full text. One finding per missing string (max 10, then "+N more"). Locates. | "'<first 40 chars>' is not in the text an ATS reads." The template doesn't print this field, or its glyphs don't map back to text. |
| `reading-order` | fail | the anchors don't appear in sequence: search each anchor from the previous anchor's position + 1, as in `test_text_in_reading_order`. Report the first break only. Locates. | "'<anchor>' is read out of order (after '<previous>')." Columns, tables, sidebars and absolutely placed text make parsers read lines in the wrong order. Use one column. |
| `glyph-mapping` | fail | the raw extracted text contains U+FFFD or a character of category `Co` / `Cs` / `Cc` (except `\t\r\n`) that does **not** occur in any normalized source string | "The PDF contains characters an ATS can't read (U+XXXX)." Icon fonts or fonts without a ToUnicode map. |
| `ligatures` | warn | the raw extracted text contains U+FB00–U+FB06 | Some parsers keep "ﬁ" as one character, so "profile" stops matching. Disable ligatures: `#set text(ligatures: false)`. |
| `standard-headings` | fail for `experience`, `education`, `keywords`; warn for `projects`, `languages` | Applies to each enabled section of those kinds that has items. No heading candidate maps to the kind. Candidates are `typst.headings`; if there are none, the extracted lines that equal a synonym. The message lists the unrecognized headings found. Locates (kind). | "No standard heading for Experience (found 'My Journey')." ATSs split resumes by known heading names. |
| `headings-tagged` | warn | `typst.headings` is empty but the text lines contain synonym headings | Section titles aren't real headings, so tagged-PDF readers and some parsers miss them. Use `heading()`. |
| `images` | warn | `typst.image_count > 0` | Text inside images is invisible to an ATS. Photos are discouraged in many countries. |

### 3.2 Template rules (`ats/rules/template.py`), scope `template`

Inputs: `view["style"]` (already clamped by `style_view` / `layout_view`) and `typst.warnings`.

| id | Sev | Condition |
|---|---|---|
| `font-size` | fail if < 8 pt, warn if < 10 pt | body `font_size` |
| `margins` | warn | any margin < 5 mm. Text at the edge may be cropped when printed, and some parsers drop it. 0 mm stays supported. |
| `font-family` | warn | the font is not in `COMMON_FONTS` (Arial, Helvetica, Calibri, Cambria, Georgia, Garamond, Times New Roman, Verdana, Tahoma, Trebuchet MS, Book Antiqua, Palatino, Liberation Sans/Serif, DejaVu Sans/Serif, Noto Sans/Serif, Lato, Roboto, Open Sans, Source Sans 3, Carlito, Caladea). **Or** a compile warning says the user's font family is unknown: "'X' isn't installed; the PDF uses 'Y'" (`Y` = `style.fonts[1]`). |
| `contrast` | warn | the layout `accent` colour has a WCAG contrast ratio < 4.5:1 on white. Low-contrast or white text is also how keyword stuffing is hidden, and ATS vendors flag it. |

### 3.3 Content rules (`ats/rules/content.py`), scope `content`

They read `main` (raw user values plus `uid`s) and the view. They skip disabled sections unless stated. All of them locate.

| id | Sev | Condition |
|---|---|---|
| `page-count` | warn | `len(pdf.pages) > 2` |
| `contact-name` | fail | the contact section is disabled (it then applies to the section as a whole), or `name` is empty |
| `contact-email` | fail | `email` is empty, or doesn't match `^[^@\s]+@[^@\s]+\.[^@\s]+$` |
| `contact-phone` | warn | `phone` is empty, or has fewer than 7 or more than 15 digits |
| `experience-present` | warn | the experience section is disabled or has no items |
| `job-fields` | fail | per job: empty `position_name`, empty `organization_name`, empty `start_date`, or empty `end_date` with `is_ongoing` false. One finding per field. |
| `date-sanity` | warn | an experience, education or project item has end < start, or start > `inp.today` (ISO dates; `YYYY` / `YYYY-MM` / `YYYY-MM-DD` as `format_date` accepts) |
| `date-format` | warn | `main.style.date_format` contains neither `MM` nor `MMM`. With years alone, an ATS can't compute months of experience. The hint points to Settings → Date format. |
| `education-fields` | warn | per item: empty `degree` or `school` |
| `skills-present` | warn | the keywords section is disabled or has no items |
| `bullets` | warn | a job with 0 bullets, an empty bullet, or a bullet longer than 300 characters |
| `special-chars` | warn | text in any user field contains category `Co` / `Cs`, `Cc` other than whitespace, emoji (`So` outside `ALLOWED_SYMBOLS` = `• ◦ ▪ – — ’ ‘ “ ” … © ® ™ € £ ¥ ° ± × ÷ → ✓`) or box drawing (U+2500–U+257F). One finding per field, naming the characters. |
| `links` | warn | a website / project / org / school URL that is non-empty and not `http://` or `https://`, or a website with an empty label |

---

## 4. Offline and privacy

### 4.1 Guarantees and how they are tested
- `ats/`, `pdf/extract.py`, `templates/files.py` and the new UI modules **import no** `socket`, `ssl`, `http`, `urllib`, `requests`, `httpx` or `ftplib`. `tests/test_ats.py` checks this with an **AST scan**, so it fails when such an import is added.
- `tests/test_ats.py` and `tests/test_ats_pdf.py` run full checks with `socket.socket`, `socket.create_connection` and `socket.getaddrinfo` patched to raise. Any network attempt fails the test.
- Resume data reaches Typst only via `sys_inputs`. It is **never written to disk** by the checker. The preview's temp PDF (`pdf/display.py`) is unchanged.

### 4.2 Typst packages
typst-py **downloads** `@preview/...` packages from the internet on import. A template must therefore be self-contained:
- Before compiling, `templates/files.py:check_offline(files)` rejects any string literal that starts with `"@` followed by `namespace/`, using the regex `"@[a-z0-9_-]+/`. Error: "Typst packages are downloaded from the internet. Templates must be self-contained: copy the code you need into a template file."
- This is a **static guard against accidents**, not a sandbox. Templates are the user's own content. Document that in `AGENTS.md`.
- Pass `package_path` / `package_cache_path` = an empty per-user directory to the Compiler, so a stray `@local` lookup never reads a system cache.

### 4.3 Future online checks (constraints only, nothing to build)
Write these into the `ats/__init__.py` docstring and `AGENTS.md`:
- Rules see only `CheckInput`, never the DB or the file system. Keep it that way.
- Online providers will be **opt-in, off by default**, configured **per machine** (like `sync/config.py`'s `~/.resume_orchestrator_sync.json`), **never** in `app_settings`, which is synced.
- An online provider will receive only a `AnonymizedInput`, produced locally by an anonymizer:
  - It replaces PII (name, email, phone, URLs, organization / school / project names, location) with consistent placeholders, keeping structure, dates and lengths.
  - It keeps the reverse map **locally**, so remote `Finding.location`s and texts map back.
- `Report.to_json()` and `Finding` must stay stable, serializable dataclasses, so remote results can be expressed as `Finding`s.

---

## 5. Pipeline

### 5.1 `pdf/typst_engine.py`
- **Template roots.**
  - The built-in template moves to `templates/typst/default/` (§6.3). `TYPST_TEMPLATE` → `BUILTIN_TEMPLATE_DIR` + `ENTRY = "main.typ"`.
  - `template_root(files: dict | None) -> Path` returns the built-in directory for `None`, else `templates.files.materialize(files)`.
- **One compiler** created with **no input** (`typst.Compiler(package_path=…, package_cache_path=…)`). Always compile with `input=<root>/main.typ, root=<root>`, **from a path, never bytes** (verified: bytes break `query`).
- **`compile_resume(data: dict, files: dict | None) -> Compiled`**, with `Compiled(pdf: bytes, typst: TypstFacts)`:
  - inside the existing `_lock`:
    - `check_offline(files)`;
    - materialize;
    - `compile_with_warnings(format="pdf", input=…, root=…, sys_inputs={"data": payload})`;
    - then `query("heading", field="body", format="json")` and `query("image", format="json")`;
  - outside the lock: flatten each heading body to text (recursive over `text` / `children` / `child` / `body`, joining `children` with "" and treating `space` as " ").
  - `_report(warnings)` still prints each distinct warning once. `TypstFacts.warnings` carries **this** compile's messages.
- **`render_pdf(data) -> bytes`** stays as a wrapper (`compile_resume(data, (data.get("style") or {}).get("files")).pdf`). The tests and the bench use it.
- **`layout_view(layout: dict | None) -> dict`**: validates and clamps every option in §6.3. Unknown keys are dropped, bad types fall back to the default, strings are length-capped. `style_view(style)` adds `"layout": layout_view(style.get("layout"))`. The view model does not carry `files`.
- **Typst errors.** A `typst.TypstError` reaches the UI with `message` + `hints` + `diagnostic`, so the source editor can show the line (§8.3). Keep raising it. `_Task` already turns exceptions into `error(str)`, so pass `str(e)` with the diagnostic included.

### 5.2 `pdf/extract.py` (new, QtPdf)
- `pdf_facts(pdf: bytes) -> PdfFacts`:
  - `QBuffer` + `QPdfDocument.load(buf)` (synchronous for a `QBuffer`; status must be `Ready`, else raise `ValueError`);
  - `getAllText(page).text()` per page;
  - `pagePointSize(0)`.
- Both objects are created **and destroyed on the calling (worker) thread**. Call `doc.close()` and drop the references before returning.
- **No `bounds()` and no `getSelectionAtIndex`.** They cost about +50% and aren't needed.
- Each `getAllText` call takes PDFium's global lock on its own, so a preview paint waits at most one page.
- `trace.span("ats_extract")`.
- Move `_load` / `_text` in `tests/test_pdf_correctness.py` to use it.

### 5.3 `resume/render.py` (stays Qt-free at import time)
- `Rendered(pdf: bytes, view: dict, typst: TypstFacts, main: dict)`.
- `render_full(main_json: str) -> Rendered`: `json.loads` once, `view_model`, then `compile_resume(view, main["style"].get("files"))`.
- `render_main(main_json) -> bytes` = `render_full(...).pdf` (compatibility).
- `check_rendered(r: Rendered, scope="all", today=None) -> Report`:
  - imports `pdf.extract` **lazily inside the function** (the same pattern as `Database._migrate_resume_doc`), so `test_matrix.py` and other Qt-free tests keep importing `resume.render` without Qt;
  - builds `CheckInput` and calls `ats.check`.

### 5.4 Worker flow: the preview first, the report second, latest wins
`ui/render_loop.py` (§7.4) runs one task per render:
1. Run `render_full(main_json)` and emit `rendered(token, Rendered)`. The UI loads the PDF and clears "render in flight", so the next render may start.
2. **If `token` is still the latest requested token** (an `int` the UI thread sets; reading an int is atomic in CPython), run `check_rendered(...)` and emit `checked(token, Report)`. Otherwise emit nothing. A newer render will produce a newer report.
3. The UI applies a report only if `token >= last_applied_report_token`.

While the latest report is pending, the bar shows the previous result dimmed with "checking…". On a render error, the bar shows "Not checked: preview failed".

### 5.5 Performance budget
- `tools/bench_preview.py`:
  - add stages `ats_extract` and `ats_rules` to the headless and typing runs;
  - `BUDGET_STAGES["ats"] = 20` ms (typical; large × `LARGE_FACTOR`);
  - **keypress → painted is measured as today, and must not include the ATS stage** (§5.4).
- Record the new numbers in `docs/perf/preview-baseline.md`, in a new "ATS checker" section.

---

## 6. Templates: data

### 6.1 Schema, version and Database API
- `resume_template` gets `layout TEXT` (JSON object; NULL = defaults) and `files TEXT` (JSON object `{relative path: source}`; NULL = the built-in template).
  - Add both to `SCHEMA_SQL` and to the `_migrate()` column list.
- `version.py`: `APP_VERSION = (1, 1)`.
- `Database`:
  - `get_template(id) -> dict | None`, with `layout` / `files` **parsed** (`None` when NULL; a `ValueError` naming the template when the JSON is damaged).
  - `upsert_template(..., layout: dict | None = None, files: dict | None = None, id=None)`. It validates with `templates.files.validate_files` and stores JSON (NULL for `None`). Keep the existing positional parameters, because `tools/perf_fixtures.py` calls it positionally.
  - `get_templates()` keeps returning raw rows. It is used by the Settings combo and the list.
  - Deleting a template is unchanged. Documents keep their snapshotted style.

### 6.2 Template files (`templates/files.py`, new, Qt-free)
- `ENTRY = "main.typ"`, `MAX_FILES = 20`, `MAX_FILE_BYTES = 256 * 1024`, `ALLOWED_SUFFIXES = (".typ", ".json", ".yaml", ".yml", ".csv", ".txt")`.
- `validate_files(files) -> None` raises `ValueError` with the offending name. It requires:
  - a dict of str → str;
  - `ENTRY` present;
  - names matching `^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*\.[a-z]+$` with an allowed suffix (no `..`, no leading `/`, no backslash);
  - at most `MAX_FILES` files, each at most `MAX_FILE_BYTES` UTF-8.
- `check_offline(files)`: §4.2.
- `builtin_files() -> dict[str, str]`: reads `templates/typst/default/*` (for "Customize source").
- `materialize(files) -> Path`:
  - the directory is `cache_dir() / sha256(canonical JSON of files)`;
  - when missing, write each file to a temp sibling directory and `os.replace` it into place (atomic);
  - directory mode 0700;
  - `cache_dir()` is `$XDG_CACHE_HOME/resumegen/templates`, else `~/.cache/resumegen/templates` (Windows: `%LOCALAPPDATA%\resumegen\templates`);
  - prune to the 20 most recently used directories (touch on use; prune when creating);
  - only template source goes there, **never resume data**.

### 6.3 Built-in template: multi-file split + layout options
Split `templates/typst/default.typ` into `templates/typst/default/` (delete the old file):
- `main.typ`: reads `sys.inputs.data`, `#import "theme.typ": *` and `#import "sections.typ": *`, page setup, document assembly loop.
- `theme.typ`: line-box helpers, colours, `weblink`, `section()`, `entry-header`, `divider`. It reads `data.style.layout` with `.at(key, default: …)`, so older or custom data never breaks.
- `sections.typ`: the `contact-block`, `experience`, `education`, `languages`, `projects` and `skills` blocks.

**Layout options** (view model `style.layout`; DB `resume_template.layout`; doc `style.layout`). The defaults reproduce today's PDF exactly:

| Key | Type / allowed | Default | Effect |
|---|---|---|---|
| `paper` | `"a4"` \| `"us-letter"` | `"a4"` | page size |
| `heading_labels` | object kind → str (≤ 40 chars) for experience, education, languages, projects, keywords, summary | Experience, Education, Languages, Projects, Skills, `""` | section titles. An empty summary label = no summary heading (today's behaviour). |
| `heading_upper` | bool | true | `upper()` on section titles |
| `heading_rule` | bool | true | the line under section titles |
| `accent` | `#rrggbb` | `#1a5fb4` | link colour |
| `name_scale` | number 1.0–2.5 | 1.6 | name size (em) |
| `contact_align` | `"center"` \| `"left"` | `"center"` | contact block alignment |
| `contact_separator` | str ≤ 3 chars | `""` (12 pt gap) | between contact items |
| `date_position` | `"right"` \| `"below"` | `"right"` | entry dates on the title line, or under it |
| `skills_style` | `"inline"` \| `"list"` | `"inline"` | `a \| b \| c`, or a bullet list |
| `bullet` | `"•"` \| `"–"` \| `"▪"` \| `"◦"` | `"•"` | list marker |

- Strings are inserted as data (`[#x]`), never evaluated.
- `test_pdf_correctness.py` gains a US Letter case and a non-default layout case (labels changed, `date_position: "below"`, `skills_style: "list"`). Both must keep reading order, links and margins.

### 6.4 Resume document (`resume/doc.py`)
- `STYLE_DEFAULTS` gains `"layout": {}` and `"files": None`. `STYLE_FIELDS` thus includes both, so Reset, the "modified" check and Refresh cover them.
- `style["template_id"]` and `style["template_name"]` are added as **informational** keys, not in `STYLE_FIELDS`.
- `snapshot_style(db, profile_id, template_id=None)`:
  - when `template_id` is given and the row exists, use it; else today's precedence;
  - copy `layout` / `files` (parsed) and record `template_id` / `template_name`.
- `build_origin` / `refresh`: pass `old_style.get("template_id")`, so a resume that picked a template (§7.5) keeps tracking **that** template.
- `_normalize`: `setdefault("layout", {})`, `setdefault("files", None)` on **both** `origin["style"]` and `main["style"]`, so 1.0 docs show no diff.
- `use_template(doc, db, template_id) -> None` (new; picker, §7.5):
  - `fresh = snapshot_style(db, profile_id, template_id)`;
  - keep `main.style.date_format`;
  - set `origin["style"] = fresh` and `main["style"] = copy of fresh`, with the date format kept.
- `DOC_VERSION` stays 1 (see Decisions). Add one sentence on this to the module docstring.
- `ui/wizard/refresh_dialog.py:_describe`: for dict or long values show a summary ("layout options changed", "template source changed (N files)"), never the source.

---

## 7. UI: ATS bar and panel, resume editor integration

### 7.1 `ui/ats/bar.py`: `AtsBar(QFrame)`
- A single-row strip, height ~28 px, full width, placed **between the header and the splitter**.
- Colours (Catppuccin Mocha, as used elsewhere):

| State | Colour | Text |
|---|---|---|
| pass | green `#a6e3a1` on `#1e1e2e` | "✓ ATS check passed · N checks" |
| warn | yellow `#f9e2af` | "⚠ Passes with N warnings" |
| fail | red `#f38ba8` | "✕ Not passing: N problems · <first two titles>" |
| unknown | grey `#6c7086` | "Not checked: preview failed" |
| checking | the previous state dimmed (opacity) | the same text + " · checking…" |

- A right-aligned flat button, "Details ▾" / "Hide ▴", emits `toggled(bool)`.
- `set_report(report: Report | None, checking: bool = False)`.

### 7.2 `ui/ats/panel.py`: `AtsPanel(QWidget)`
- A `QScrollArea` with one row per finding, fail before warn. Each row has:
  - a severity glyph, the **title** in bold, a scope tag ("Resume", or "Template 'Name'" from `main.style.template_name`);
  - the **message**;
  - a "How to fix:" **hint** (word-wrapped);
  - a **Show** button when `location` is set.
- At the bottom, a collapsed "Passed checks (N)" list of rule titles, for transparency.
- Signal `show_requested(Location)`. `set_report(report)` rebuilds the rows (there are few) and keeps the scroll position.
- In `StepPreview` it lives in a vertical `QSplitter` with the editor and preview splitter, hidden until toggled. Default height is 30% of the window.

### 7.3 `StepPreview` wiring
- `_build_ui`: header, then `AtsBar`, then a vertical splitter (`AtsPanel`, the existing horizontal splitter).
- Scheduling moves to `RenderLoop` (§7.4). On `rendered`, keep today's behaviour (`_pdf_bytes`, `preview.load_bytes`, `_unsaved_main`, save timer, status). On `checked`, call `bar.set_report` and `panel.set_report`.
- **Show(location):**
  - find the `SectionRow` with `row.key == location.kind` (in `_section_list.rows()`), then `row.expand()`;
  - if `uid` is set, find the descendant `SubItem` whose `node.get("uid") == uid` (`findChildren(SubItem)`), expand it, and `ensureWidgetVisible` it in the left scroll area;
  - for a bullet `uid`, expand its parent job first.
- Template-scope findings in the resume editor get the hint suffix: "Change the template with the Template picker, or edit it in Templates and use ↻ Refresh from library."

### 7.4 `ui/render_loop.py`: `RenderLoop(QObject)`
- Extract from `StepPreview`:
  - `COALESCE_MS`, `_render_timer`, `_render_in_flight`, `_dirty`, `_regen_token`, `_active_tasks`;
  - the `_Task` / `_Sig` worker;
  - `_on_change` → `request()`, `_regenerate`, `_render_next_if_dirty`.
- **API:**
  - `RenderLoop(get_main_json: Callable[[], str], scope: str, parent)`;
  - `request()`;
  - `idle() -> bool`;
  - signals `rendered(int, object)`, `checked(int, object)`, `failed(int, str)`.
- Keep the `trace` marks (`key`, `render_start`, `worker_start`, `get_state`, `ui_recv`) so `tools/bench_preview.py` keeps working.
- `tests/test_preview_scheduling.py`: `_idle(step)` becomes `step.render_loop.idle()`. Every existing assertion is otherwise unchanged.

### 7.5 Template picker (resume editor header)
- A `QComboBox` "Template:" left of "↻ Refresh from library", listing `db.get_templates()`. The current item is `main.style.template_id`. If that is `None`, show "(profile/default)".
- On change: `resume_doc.use_template(doc, db, id)` → `_on_change()`.
- It is undoable only by picking again. The style Reset (↺) restores `origin.style`, which is now the picked template.

---

## 8. UI: template editor (rewrite `ui/views/templates.py`; new `ui/template_editor/`)

### 8.1 Layout of the view
- **Left (~220 px):** a `QListWidget` of templates, with **+ New**, **Duplicate** and **Delete** below it.
  - New = default style + layout NULL + files NULL.
  - Duplicate copies every column (name + " (copy)").
  - Delete confirms, and keeps today's behaviour: documents keep their snapshot, and the Settings default falls back to "— none —" through the FK being cleared or ignored. Check the current behaviour and keep it.
- **Right, `TemplateEditor`:**
  - **Header:** a name field, a dirty marker "●", **Save** (primary), **Revert**, and "Preview data: [Sample resume ▾ | My library]".
  - `AtsBar` + `AtsPanel`, the same widgets as §7, with `RenderLoop(scope="template")`. "Show" on template findings switches to the Layout tab and focuses the related field: `font-size` → size, `margins` → margins, `standard-headings` → heading label of that kind, `contrast` → accent.
  - **Horizontal splitter:** `QTabWidget` [**Layout** | **Source**] on the left, `PdfPreviewWidget` on the right.
- With no template rows (a new DB): the list shows one unsaved "Default — Clean Minimal" (today's `_default_template_data()`), created on first Save.

### 8.2 Layout tab (`ui/template_editor/layout_form.py`)
- **Today's fields:** font family (`FONT_OPTIONS`), font size, the 4 margins, min/max bullets per job (keep the min ≤ max validation).
- **Then the §6.3 options:**
  - paper (combo);
  - one heading-label line edit per kind;
  - heading upper / rule (checkboxes);
  - accent (colour button → `QColorDialog`);
  - name size (spin);
  - contact align and separator;
  - date position, skills style, bullet (combos).
- Every edit writes into the editor's in-memory template dict and calls `render_loop.request()`. **No DB write.**
- If the template has custom `files`, a banner says: "This template's source is customized; these options apply only where its source reads `data.style.layout`."

### 8.3 Source tab (`ui/template_editor/source_view.py`)
- **Banner, built-in layout** (`files` is None): "Uses the built-in layout (read-only)." with **[Customize source]**. That copies `builtin_files()` into the template and makes the editor writable.
- **Banner, customized:** **[Revert to built-in]**. It confirms, then sets `files = None`.
- **File selector:** a `QComboBox` of file names (`main.typ` first, then sorted), with **+ File**, **Rename** and **Delete**.
  - `main.typ` can't be renamed or deleted.
  - Names are validated with `validate_files` rules, and the error appears inline.
  - Switching files keeps each file's text and cursor position.
- **Editor:** a `QPlainTextEdit` with a monospace font (`QFontDatabase.systemFont(FixedFont)`), tab = 2 spaces, no wrap.
  - `textChanged` → update `files[current]` → `render_loop.request()`.
- **Error strip under the editor:**
  - On `failed`, show the Typst message, its hints and the diagnostic's file:line. If the file is in the selector, the line is clickable and moves the cursor.
  - The preview keeps the last good PDF, and the bar shows "Not checked".
  - `check_offline` errors show here the same way.

### 8.4 Preview data
- `resume/sample.py` (new, Qt-free): `sample_main() -> dict`. It builds a deterministic synthetic `main` with every section kind enabled and every view field filled:
  - two jobs × 3 bullets, one ongoing;
  - org website and description;
  - two education items, three languages, two projects with links, eight keywords;
  - a contact with email, phone, location and two websites;
  - a 2-sentence summary;
  - `uid`s via `new_uid`;
  - **"Alex Example" / example.com data only**.

  Section dicts must have the same shape `initial()` produces, so `view_model` works unchanged.
- **"My library":** `resume_doc.build(db, None)["main"]`, built once per selection (DB read on the UI thread, at selection time only, not per keystroke).
- **Either way:** `main["style"] = template_style(template)`, using the same field mapping as `snapshot_style`, so the editor shows exactly what a resume would get.

### 8.5 Save, dirty state, consistency
- **Save:** validate (name not empty, min ≤ max bullets, `validate_files`, `check_offline`), then `db.upsert_template(...)` in `save_atomically` (`ui/widgets.py`). Clear the dirty marker and refresh the list label.
- **Leaving with unsaved changes** prompts Save / Discard / Cancel. That covers switching the list selection, leaving the view (`hideEvent`), and closing the window.
- Library views reload after a sync pull (`reload_views`). The editor must flush or prompt the same way. Check `AppWindow._apply_pull` and follow it.
- The Settings "Default template" combo already reloads its list on view creation. Make sure it is rebuilt after templates change (check `_populate_views` / `reload_views`).

---

## 9. Implementation order (each step leaves every test green)

1. **ATS core (Qt-free).**
   - `ats/` (§2, §3), `normalize` moved from the PDF tests.
   - `tests/test_ats.py`:
     - per rule, a passing and a failing hand-built `CheckInput`;
     - `Report.passed` / ordering / `to_json`;
     - checker-error isolation (a rule that raises);
     - the §4.1 AST import scan;
     - a socket-patched full run.
   - Add `ats.check` rows to `tests/test_matrix.py` (happy / zero / null / min / max inputs, for example an empty view and 100k-character strings).
2. **Pipeline.**
   - `Compiled` + the `TypstFacts` query, path-only compile, package dirs (§5.1);
   - `pdf/extract.py` (§5.2);
   - `render_full` / `check_rendered` (§5.3).
   - `tests/test_ats_pdf.py` (QtPdf offscreen):
     - the typical and large fixtures produce **no `fail`** (set `date_format` "MMM YYYY", as the fixture does);
     - clearing the email → `contact-email`;
     - a private-use character in a bullet → `special-chars`, and `glyph-mapping` stays quiet because the source contains it.
   - `tools/bench_preview.py` stages and budget (§5.5).
3. **Resume editor integration.**
   - `ui/render_loop.py`, `ui/ats/bar.py`, `ui/ats/panel.py`, `StepPreview` wiring and Show (§7.1–7.4).
   - Update `tests/test_preview_scheduling.py` (`_idle`). Add:
     - the preview arrives before the report;
     - stale reports are dropped;
     - fast typing produces one final report for the latest state.
   - `tests/test_entry_points.py`:
     - clearing the email turns the bar red with `contact-email`;
     - restoring it → no fail;
     - Show expands Contact.
4. **Template data + built-in split.**
   - §6.1–6.4: columns + migration, `APP_VERSION` 1.1, `templates/files.py`, `layout_view`, the multi-file built-in reading the layout options, the `doc.py` style keys / `use_template` / normalize, the `refresh_dialog` summary.
   - Tests:
     - `test_pdf_correctness.py`: every existing assertion + a US Letter case + a non-default layout case.
     - `test_ats_pdf.py`:
       - custom `files` with a two-column `grid` around the sections → `reading-order`;
       - a template that never prints the email → `content-roundtrip`;
       - heading label "My Journey" → `standard-headings` fail;
       - `#import "@preview/x:0.1.0"` → `check_offline` error with sockets patched.
     - `test_resume_doc.py`:
       - the snapshot carries `layout` / `files` / `template_id`;
       - Reset and Refresh cover them;
       - a 1.0 doc (no new keys) loads with no diff and no Refresh conflict;
       - `use_template`;
       - a clone copies verbatim.
     - `test_resume_doc_parity.py`: `normalize()` drops `style.layout` (with a comment).
     - `test_sync.py`: still green with 1.1.
     - `test_matrix.py`: `layout_view`, `validate_files`, `check_offline`, `snapshot_style`, `use_template`, `get_template` / `upsert_template` with layout and files.
5. **Template editor UI** (§8): `ui/template_editor/*`, the `TemplatesView` rewrite, `resume/sample.py`.
   - `tests/test_template_editor.py` (offscreen):
     - a Layout change re-renders and updates the bar, with no DB write until Save;
     - the file selector switches files and keeps their text;
     - Customize / Revert;
     - a Typst syntax error keeps the last preview, shows message and line, and the bar shows "Not checked";
     - a package import is refused;
     - Save persists layout and files;
     - the unsaved-changes prompt (stub `QMessageBox`);
     - Show focuses the field.
   - Add rows to `tests/test_matrix_ui.py` for the new user actions.
6. **Template picker** (§7.5). `tests/test_entry_points.py`: picking a template changes `main.style` and `origin.style`, re-renders, survives reopen, and Refresh tracks the picked template.
7. **Docs.**
   - `AGENTS.md`:
     - new "ATS checker" section: modules, rule registry, "Adding an ATS rule" steps, scopes / severities, the offline rule, the §4.3 constraints;
     - "Templates" section: multi-file layout, layout options contract, cache dir, package ban, path-only compile;
     - update the file structure, "Modifying the Resume Template" (now `templates/typst/default/`), the "Adding a New Resume Section" step 3, and the test command list.
   - `TESTING.md`: the manual checks from §10.
   - `docs/perf/preview-baseline.md`: §5.5 numbers.
   - Update the `TYPST_TEMPLATE` / `default.typ` mentions in docstrings: `resume/render.py`, `resume/sections/__init__.py`, `resume/sections/_base.py`, `templates/templates.py`, `pdf/typst_engine.py`.

---

## 10. Verification

```bash
uv run python tests/test_ats.py               # rules, report, offline guard (no Qt)
uv run python tests/test_ats_pdf.py           # checker on rendered PDFs (QtPdf, offscreen)
uv run python tests/test_template_editor.py   # template editor (offscreen)
uv run python tests/test_pdf_correctness.py
uv run python tests/test_preview_scheduling.py
uv run python tests/test_entry_points.py
uv run python tests/test_resume_doc.py
uv run python tests/test_resume_doc_parity.py
uv run python tests/test_clone.py
uv run python tests/test_sync.py
uv run python tests/test_matrix.py --quiet
uv run python tests/test_matrix_ui.py --quiet
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50 --chars 40
```

**Manual** (`uv run python main.py`, on a copy of a real DB). Record the results in `TESTING.md`.
1. **Email:** open an application and delete the email. The bar turns red within a keystroke, Details lists "Email missing", and Show opens Contact. Restore it and the bar returns to green or amber.
2. **Date format:** Settings → Date format YYYY, then a new application. The bar is amber with `date-format`.
3. **Heading label:** Templates → Duplicate, set the Experience heading label to "My Journey". The bar is red with `standard-headings`, and Show focuses the label field.
4. **Two columns:** Source → Customize source, then wrap the section loop in `main.typ` in `#grid(columns: 2, …)`. The bar is red with `reading-order`. Revert to built-in and the bar recovers.
5. **Package import:** add `#import "@preview/x:0.1.0": *`. An inline error appears and no network access happens. Run it with the network disabled, or watch `ss -tpn` for the Python process.
6. **Template picker:** pick the edited template in a resume via the picker. The template finding is tagged "Template '<name>'". Reopen the application and the template is kept.
7. **Perf:** type quickly in a bullet. The preview stays as responsive as before (bench numbers in §5.5), and the bar settles on the final state.

---

## 11. Out of scope / later
- **Job match** (keyword coverage against the job posting) as its own feature. It needs a Job description field in step 1, and it reuses `AtsBar` / `AtsPanel` and the rule registry (see Context).
- **Online checks** behind the anonymizer (§4.3).
- **A geometry-based reading-order check** (`getSelectionAtIndex` bounds). It would catch parsers that sort by position rather than by content stream.
- **Text in page header/footer detection.** Many ATSs skip header and footer areas.
- **Education dates in the view model and template.** `education.to_view` has no dates today. Adding them changes the parity goldens.
- **An ATS status per application** in the Applications list.
- **Non-text template assets** (images, fonts) in `files`.
