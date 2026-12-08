# Plan: Extending the offline ATS checker

> **For the implementing agent.** This document stands alone. It is meant to be executed in the ResumeGen repo on top of `ats` at `b070045` (the local ATS checker and template editor are in place; see `docs/plans/ats-checker.md` and the "ATS checker" section of `AGENTS.md`).
>
> - Follow `AGENTS.md`: code style, `from __future__ import annotations`, parameterized SQL, no DB commit per keystroke.
> - Always run Python with `uv run python …`.
> - Do not run deployment or infra commands.
> - Work in the order of §9. Every step must leave all tests green.
> - §0 lists behaviour that **must not break**. Treat it as an acceptance checklist.
> - **Nothing in this plan may open a network connection. There are no new dependencies** (standard library, PySide6 and typst-py only).

## Context

The checker (`ats/`) runs after every preview render. It reads the PDF's text with QtPdf (PDFium), compares it with the resume document and the Typst compile, and reports pass / warn / fail. It answers "is the text there, in the right order, under standard headings?".

Real ATS pipelines differ from that in ways the checker cannot see today:
- they use **other extractors** (pdftotext / Poppler, PDFBox, Tika, pdf.js, pdfminer). Some read text in **content-stream order**, some sort by **position**, some drop text in the **page header / footer**, some read **link annotations** or the **tag structure**;
- after extraction they **parse**: find the contact block, split sections by heading, split jobs by date ranges, assign titles and employers. A PDF whose text is complete can still be parsed wrong;
- they can be tripped by things invisible in a preview: **hidden text** (white or invisible), **hyphenated** words, **merged words**, fonts without a Unicode map, text drawn as outlines.

**Goal.** Apply new techniques to verify ATS parseability **and correctness** (does a parser get the right values?) more deeply, still offline and static:

| # | Technique | What it adds |
|---|---|---|
| 1 | Shared ground truth + comparator | "What should a parser extract?" as data, field by field |
| 2 | Text-level rules | Hyphenation and word-boundary damage in the extracted text |
| 3 | Independent PDF reader | A second extractor: content-stream order, fonts, colours, sizes, positions, links, metadata, tag structure |
| 4 | Geometry rules | Header/footer bands, columns, rotation, text outside the page, tiny text, overlaps |
| 5 | Simulated ATS parser | Field-level correctness: what a basic parser would read as each job's title, employer and dates |
| 6 | Compiler probe | Where the compiler placed each section, without guessing from the text |
| 7 | Fixture matrix + metamorphic relations | Template robustness: does the template still parse with long titles, many pages, Unicode, empty sections? |
| 8 | Raster checks | Text drawn as graphics; the real contrast of text against the page |
| 9 | Calibration corpus | Measured recall and precision of the checker on crafted bad templates |

**Measured on this repo** (typst-py 0.15.2, 2 vCPU sandbox):
- Typst's PDF output: PDF 1.7 with a classic `xref` table, **no object streams**, every stream `FlateDecode`, fonts `Type0` / `CIDFontType2` with `Identity-H` encoding and a `ToUnicode` CMap, **tagged** (`/StructTreeRoot`, `/Lang`, `H1` for the name, `H2` per section heading, `L`/`LI`/`LBody`, `Link`), decoration in `/Artifact` marked content, link annotations with `/URI`. Text is drawn as `BT … /fN size Tf 1 0 0 -1 0 0 Tm [(…)]TJ ET` inside `q 1 0 0 -1 x y cm … Q`, colour set by `cs`/`scn`. A small pure-Python reader can read all of it.
- QtPdf geometry: `getAllText(page).bounds()` returns ~50 rectangles per page with no mapping to the text. Per-line `getSelectionAtIndex` costs **~17 ms per page**: too slow for every render. **Geometry comes from the PDF reader (technique 3) instead.**
- Typst: `context metadata((kind: …, pos: here().position()))<ats>` placed in a document gives each marker's page, x and y through `Compiler.query("<ats>", field="value")` in **< 0.1 ms**, and leaves the PDF bytes unchanged (compared with timestamps and IDs masked). `query("place")` is refused ("place is not locatable").

**Decisions made in this plan** (change them here if needed):
- **Three check tiers** (§2): `fast` (every render, as today), `settled` (once typing pauses), `deep` (on demand). Pure-Python work on a worker holds the GIL and stalls the UI thread (AGENTS.md, "Preview performance"), so heavier techniques must not run per keystroke.
- **New rules start as `warn`.** A rule becomes `fail` only when the calibration corpus (technique 9) shows it catches real breakage with no false positives on the default template.
- **Precision gate:** the built-in template with the sample resume (`resume/sample.py`) and the perf fixtures (`tools/perf_fixtures.py`) must produce **zero** new findings.
- **Rules still see only `CheckInput`.** New facts are computed outside the rules (in `resume/render.py` and `pdf/`) and passed in.
- **Unknown means silent.** When the PDF reader meets something it does not understand (a custom template's exotic output), the rules that need it skip. A reader limitation is never reported as a resume problem.

---

## 0. Must not break

- **Everything listed in `docs/plans/ats-checker.md` §0** (live preview latest-wins, deferred save, Download, template editor, sync, offline guarantees).
- **The preview is never delayed by a check.** `tools/bench_preview.py --typing` budgets still pass: keypress → painted p95 ≤ 100 ms, loop lag max 16 ms.
- **The built-in template's PDF stays byte-identical** with default layout options (timestamps and IDs masked), including after the probe markers of technique 6.
- **Existing rule ids, titles, severities and `Report.to_json()` are unchanged.** New rules add ids; nothing is renamed.
- **The fast-tier report appears as fast as today.** Settled and deep findings are added later and never dim the bar.
- **A checker bug never breaks the preview** (`checker-error` isolation covers every tier).

---

## 1. Terms

| Term | Meaning |
|---|---|
| **Tier** | When a rule runs: `fast`, `settled`, `deep` (§2). |
| **Truth** | What a parser should extract from this resume, field by field, with `Location`s (§3). |
| **Run** | One piece of text the PDF draws with one font, size, colour and position (§5). |
| **Probe** | Marker metadata the template emits so the checker knows where each section landed (§8.1). |
| **Corpus** | Crafted templates with known ATS problems, used to measure the checker (§8.4). |

---

## 2. Check tiers

| Tier | When | Facts it adds | Rules |
|---|---|---|---|
| `fast` | `CHECK_DELAY_MS` after each preview handoff (today's check task) | PDFium text, Typst facts, probe markers | today's rules, technique 2 |
| `settled` | `SETTLE_MS` = 400 ms after the fast report, if nothing changed | `PdfDoc` (technique 3) | techniques 3, 4, 5, 6 |
| `deep` | **Deep check** button in the ATS bar (both editors) | fixture matrix renders, page rasters | techniques 7, 8 |

- `@rule(..., tier="fast")`: a new keyword, default `fast`. `ats.check(inp, tier=…)` runs the rules of `inp.scope` and that tier.
- `CheckInput` gains optional facts: `doc: PdfDoc | None` (settled), `deep: DeepFacts | None` (deep). A rule of a tier gets the facts of that tier.
- `resume/render.py`: `check_rendered(rendered, scope, today, tier="fast")`; `check_settled` builds `PdfDoc` with `pdf/read.py`; `check_deep` renders fixtures and rasters.
- `Report.merge(other) -> Report`: findings concatenated and re-sorted (fail first, then rule order), passed rules unioned.
- **`ui/render_loop.py`:**
  - after a fast report is applied and nothing changed, start `_settle_timer` (`SETTLE_MS`); its task runs the settled tier and emits `checked(token, fast.merge(settled))`;
  - a change cancels a pending settle; a stale settled report is dropped like a stale fast one;
  - `checking()` still means "the fast report for the newest state has not arrived", so the bar never dims while settling;
  - `deep_check()` runs the deep tier on the newest rendered state if idle, and emits `checked(token, current.merge(deep))`; the deep findings stay until the next change.
- **`ui/ats/bar.py`:** a **Deep check** button (emits `deep_requested`); while it runs the button reads "Checking…" and is disabled.
- **Bench:** `tools/bench_preview.py` stages `ats_read` (PDF reader), `ats_settled`, with budgets; the typing bench must stay within today's loop-lag budget with the settled tier enabled.

---

## 3. Ground truth and comparator (`ats/truth.py`, `ats/parsed.py`)

Shared with `docs/plans/ats-online.md` (its online "parsed" mode uses the same comparator). **Whichever plan lands first creates them.**

```python
@dataclass(frozen=True)
class Value:
    text: str
    location: Location

@dataclass(frozen=True)
class JobTruth:
    uid: str | None
    title: Value | None
    org: Value | None
    start: str | None      # printed start date ("Jan 2020")
    end: str | None        # printed end date, or "Present"
    start_ym: tuple[int, int | None] | None   # (year, month) from the ISO value
    end_ym: tuple[int, int | None] | None     # None: ongoing or empty

@dataclass(frozen=True)
class Truth:
    name: Value | None
    email: Value | None
    phone: Value | None
    urls: tuple[Value, ...]
    jobs: tuple[JobTruth, ...]
    education: tuple[EduTruth, ...]     # degree, school, dates
    skills: tuple[Value, ...]
    headings: tuple[tuple[str, str], ...]  # (kind, printed heading) in order

def truth_from(view: dict, main: dict) -> Truth: ...
```

```python
@dataclass(frozen=True)
class ParsedJob:
    title: str | None
    org: str | None
    start: tuple[int, int | None] | None
    end: tuple[int, int | None] | None   # None also for "Present"
    ongoing: bool
    raw: str                             # the text block the job was read from

@dataclass(frozen=True)
class ParsedResume:
    name: str | None
    email: str | None
    phone: str | None
    urls: tuple[str, ...]
    sections: tuple[str, ...]            # kinds found, in order
    jobs: tuple[ParsedJob, ...]
    education: tuple[ParsedEdu, ...]
    skills: tuple[str, ...]

def compare(parsed: ParsedResume, truth: Truth) -> list[Issue]: ...
```

`compare` matches on `normalize`d text and on (year, month) for dates. Jobs are matched to truth jobs by best similarity (a missing job does not shift the others). Issues carry the truth's `Location`:
- contact: name / email / phone not found, or read differently;
- jobs: count differs ("an ATS would read 3 jobs, the resume has 4"); per matched job: title, employer, start or end read wrong or missing;
- education: entries missing;
- skills: fewer than 80 % read as separate skills.

---

## 4. Text-level rules (technique 2, `fast`, `ats/rules/parse.py`)

- **`hyphenation`** (warn, "Words are not split across lines"):
  - PDFium marks a hyphen it added at a line end as U+FFFE (see `ats/facts.py:_FOLD`); the source text has `-` only where the user typed one. A raw-text line ending in U+FFFE, or in `-` where the joined word appears in the expected strings **without** a hyphen, is a split word.
  - Many ATS keep the hyphen and the break ("develop- ment"), so the keyword is lost.
  - Hint: turn off hyphenation in the template (`set text(hyphenate: false)`), or use left-aligned (not justified) text.
- **`word-boundaries`** (warn, "Words are separated"):
  - Every token of the expected strings (letters/digits runs of 3 or more characters) must appear as a token of the extracted text. A token found only glued to its neighbour ("2020Software", "EngineerExample") or only split ("Engi neer") is reported once per field, with the field's `Location`.
  - Causes: a template that places pieces with `place` / `move` / `h(…)` without a space, or a font with bad spacing data.

---

## 5. The PDF reader (technique 3, `pdf/read.py`, settled tier)

A small, read-only, pure-Python PDF reader (standard library `zlib`, `re`). It is **not** a general PDF library: it reads what a Typst PDF contains and gives up cleanly on anything else.

### 5.1 What it reads

- **Objects** via the classic `xref` table (with a fallback scan of `N 0 obj` when the table is damaged); indirect references; dictionaries, arrays, names, strings (literal and hex), numbers, `null`, booleans.
- **Streams** with `/Filter /FlateDecode` (or none). Anything else: that stream is "unsupported".
- **Pages** from the page tree (`/Kids`, inherited `/MediaBox`, `/Resources`).
- **Fonts**: `Type0` + `CIDFontType2` (Identity-H, 2-byte codes, `/W` widths), simple `TrueType` / `Type1` (1-byte codes, `/Widths`), `Type3` (flagged), `ToUnicode` CMaps (`bfchar`, `bfrange`, including array ranges), `/FontFile*` presence (embedded).
- **Content streams**: an operator interpreter for the graphics state (`q`, `Q`, `cm`), text (`BT`, `ET`, `Tf`, `Tm`, `Td`, `TD`, `T*`, `TL`, `Tc`, `Tw`, `Tz`, `Ts`, `Tr`, `Tj`, `TJ`, `'`, `"`), fill colour (`g`, `rg`, `k`, `cs`/`scn`/`sc` for DeviceGray/RGB/CMYK and the page's `/ColorSpace` resources that map to them), marked content (`BDC`/`BMC`/`EMC`, keeping `/Artifact` and `/MCID`), and `Do` for form XObjects (recursively, with a depth cap) and image XObjects (counted, with their bounding boxes).
- **Annotations**: `/Link` with `/A /URI` and its `/Rect`.
- **Document**: `/Info` (`/Title`, `/Author`), `/Lang`, `/StructTreeRoot` (types `/S` with the role map, children in order, MCID references to pages).

### 5.2 What it produces

```python
@dataclass(frozen=True)
class Run:
    page: int
    text: str             # through ToUnicode; "" when unmapped
    unmapped: int         # glyphs with no Unicode mapping
    x: float; y: float    # baseline start, PDF points, origin top-left of the page
    width: float          # advance width (font widths, Tc, Tw, Tz, TJ adjustments)
    size: float           # effective font size (Tf size × text matrix scale × CTM scale)
    angle: float          # degrees, from the text matrix × CTM
    font: str             # resource name
    color: tuple[float, float, float] | None   # fill colour as RGB 0–1 (None: pattern / unknown)
    render_mode: int      # Tr (3 = invisible)
    artifact: bool        # inside /Artifact marked content
    mcid: int | None
    order: int            # position in content-stream order

@dataclass(frozen=True)
class PdfDoc:
    pages: tuple[PageInfo, ...]       # size, runs, images, links
    fonts: tuple[FontInfo, ...]       # name, subtype, embedded, has_tounicode
    info: dict[str, str]              # Title, Author
    lang: str | None
    structure: tuple[StructNode, ...] # tag tree, pre-order: (type, depth, text of its MCIDs)
    unsupported: tuple[str, ...]      # what could not be read (filters, fonts, ...)
```

- `read_pdf(pdf: bytes) -> PdfDoc`. Raises `PdfReadError` only when the file is not a PDF at all. Partial failures go to `unsupported`.
- Limits: at most 50 pages, 2 MiB of inflated content per page, form XObject depth 8. Past a limit: `unsupported`.
- Pure Python, no Qt: it runs on the check worker in the settled tier. Typical (1 page) and large (4 pages) fixtures must read within the `ats_read` budget (§2).

### 5.3 Rules on `PdfDoc` (`ats/rules/structure.py`, settled tier)

Every rule returns nothing when the facts it needs are in `unsupported`.

| Rule id | Severity | What it checks |
|---|---|---|
| `stream-order` | warn | The order of the expected strings' **first appearance** in the content stream matches the view order. Several ATS extractors read text in stream order rather than by position. Uses the same anchor logic as `reading-order`, on runs joined in `order`. |
| `hidden-text` | warn | Non-artifact runs with text that is invisible: `Tr 3`; fill colour within 5 % of white on a white page; effective size under 1 pt; or the run outside the page box. ATS read hidden text and may flag the resume as keyword stuffing. |
| `font-unicode` | warn | Every font used by non-artifact text has a `ToUnicode` map (or a standard encoding) and is not `Type3`; no run has unmapped glyphs. Extends `glyph-mapping` to extractors that don't guess. |
| `link-targets` | warn | Each contact website / email that is printed and linked has a link whose target matches it (`mailto:` + email; the URL's host and path). A mismatched link can be read as the contact detail. |
| `pdf-metadata` | warn | `/Title` is present and is not a file name or "Untitled"; `/Lang` is set. Some ATS show the title and use the language for parsing. |
| `structure-tags` | warn | When the PDF is tagged: each section heading the view prints is tagged `H`/`H1`–`H6`, and the order of tagged headings matches the view's section order. Untagged PDFs: skipped (`headings-tagged` already covers headings). |

---

## 6. Geometry rules (technique 4, `ats/rules/geometry.py`, settled tier)

From the `Run`s (no QtPdf geometry: too slow per render, see Context).

| Rule id | Severity | What it checks |
|---|---|---|
| `header-footer` | warn | Contact details (name, email, phone) drawn only in the top or bottom band of a page (above the first or below the last body run, within the template's margin, or inside `/Artifact` marked content with `/Type /Pagination`). Many ATS drop page headers and footers. |
| `outside-page` | warn | Non-artifact text fully or partly outside the page's MediaBox. |
| `columns` | warn | Body text (non-artifact, size ≥ 6 pt) laid out in two or more columns: runs on the same baseline band whose x-ranges are separated by a wide gap, over more than a third of a page's lines, where the left and right pieces belong to **different** sections (by the probe or by the expected strings). A date pushed to the right of a job title is one section, so it is not a column. Position-sorting ATS interleave columns. |
| `rotated-text` | warn | Non-artifact runs drawn at an angle other than 0°. Many ATS drop or anonymize rotated text. |
| `tiny-text` | warn | Non-artifact text under 6 pt effective size (the `font-size` rule checks only the style's nominal size; a custom template can shrink pieces). |
| `overlap` | warn | Two non-artifact runs whose boxes overlap by more than half the smaller one (text drawn over text). |

---

## 7. Simulated ATS parser (technique 5, `ats/simparse.py`, settled tier)

A deterministic, heuristic parser that reads the **PDFium lines** (`CheckInput.lines` order, which is what most extractors give) the way a basic ATS does. It does not look at the resume document.

1. **Contact block:** the lines before the first recognised heading. Name: the first line that is not an email / phone / URL. Email, phone and URLs by regex anywhere in the block (then in the whole text as a fallback, as many ATS do).
2. **Sections:** a line is a heading when `ats/headings.py:kind_for` recognises it (allowing a trailing colon). The text up to the next heading belongs to that section; unrecognised headings fold into the previous section.
3. **Jobs** (experience section): a **date range** is a match of the date patterns the template can print (`YYYY`, `MM/YYYY`, `MMM YYYY`, `Month YYYY`, with `–`/`-`/`to` and `Present`/`Current`/`Now`). Each date range starts a job; the job's text runs from the line holding the title (the line with the date range, or the line before it when the date line holds nothing else) to the next job. Title and employer: the date line's text with the date removed, split on the separators `|`, `·`, `—`, `,`, ` at `, else the next non-bullet line. Bullet lines (starting with a bullet glyph) are description.
4. **Education:** the same splitting on dates; degree and school from the first lines.
5. **Skills:** the skills section's text split on `,`, `;`, `|`, `•`, `·` and line breaks.

The result is a `ParsedResume`, compared with the `Truth` (§3):

| Rule id | Severity | Examples |
|---|---|---|
| `parsed-contact` | warn | "A basic ATS would read your name as 'Senior Engineer'" |
| `parsed-jobs` | warn | "An ATS would find 3 jobs; the resume lists 4 (jobs 2 and 3 run together)"; "Job 2: start date not recognised ('Spring 2020')"; "Job 1: employer read as 'Remote'" |
| `parsed-education` | warn | "Education entry 'MSc Physics' not found" |
| `parsed-skills` | warn | "Only 5 of 12 skills read as separate items (separator '/')" |

The parser is calibrated so the built-in template with every date format the app offers parses **exactly** (precision gate). Its heuristics are documented in the module docstring so the findings can be explained.

---

## 8. Compiler probe, fixture matrix, raster, corpus

### 8.1 Compiler probe (technique 6)

- The built-in template defines `ats-mark(kind)` in `theme.typ` (`context [#metadata((kind: kind, pos: here().position()))<ats-section>]`), and `main.typ` calls it before the contact block and before each section in the loop. A marker has no size, so the PDF is unchanged (verified; the byte-identity test covers it).
- `pdf/typst_engine.py:compile_resume` adds `query("<ats-section>", field="value")` to its queries: `TypstFacts.sections: tuple[SectionMark, ...]` = `(kind, page, x, y)` in document order. A custom template without markers gives `()`, and the rules that need it skip.
- Rules (`fast`, since the facts come with the compile):
  - **`section-order`** (warn): the markers' document order matches the view's `section_order` (a template that moves sections with `place` or a sidebar shows up here, independently of the extractor).

### 8.2 Fixture matrix and metamorphic relations (technique 7, deep tier)

`resume/fixtures.py` (Qt-free): variants of the **current** resume (or the sample in the template editor) that stress a template:
- **minimal** (contact + one job), **long** (titles and employers that wrap; 3+ pages), **unicode** (accented names, a non-Latin employer), **empty optional sections**, **long URLs**.

Each variant is rendered with the same style and template and checked with the fast and settled tiers (scope `template`). A finding present in a variant but not in the original becomes a deep finding: "The template breaks with long job titles: text is read out of order".

Metamorphic relations, checked on the extracted text of pairs of renders:
- **Adding a bullet** to the first job keeps the order of everything else.
- **Swapping two sections** in `main` swaps them in the extracted text.
- **A synonym heading** ("Work History" for "Experience") keeps the simulated parser's sections.

A broken relation is one finding (`template-robustness`, warn) naming the relation and the variant.

### 8.3 Raster checks (technique 8, deep tier)

- Each page is rendered with `QPdfDocument.render` at 72 dpi to a `QImage` (on the worker).
- **`text-as-graphics`** (warn): dark ink in large areas that no run (§5) covers, and no image or vector rule explains (horizontal rules are thin and excluded): likely text drawn as outlines or images, which an ATS cannot read.
- **`ink-contrast`** (warn): for each run's box, the contrast between the darkest pixels (the text) and the median of the box's border pixels (the background) is below 3:1. This complements `contrast`, which only knows the style's colours: a custom template can set any colour or background.

### 8.4 Calibration corpus (technique 9)

`tests/ats_corpus/<case>/` holds crafted templates (`main.typ` plus helpers), each with a `case.json`: `{"expect": ["rule-id", …], "absent": ["rule-id", …]}`. Cases:

| Case | Expected |
|---|---|
| `sidebar` (contact and skills in a left column) | `reading-order`, `columns`, `section-order` |
| `header-contact` (contact in the page header) | `header-footer` |
| `white-text` (keywords in white) | `hidden-text` |
| `tiny-text` (4 pt footer of keywords) | `tiny-text` |
| `rotated` (a rotated section label) | `rotated-text` |
| `hyphenated` (justified, hyphenated bullets) | `hyphenation` |
| `glued` (date placed without a space) | `word-boundaries` |
| `no-tags` / `wrong-link` | `link-targets` |
| `default` (the built-in template) | none of the new rules |

`tests/test_ats_corpus.py` renders each case with the sample resume, runs every tier, and asserts `expect` ⊆ found and `absent` ∩ found = ∅. It prints a recall / precision table, recorded in `docs/perf/preview-baseline.md`.

---

## 9. Implementation order (each step leaves every test green)

1. **Truth and comparator** (§3). `tests/test_ats.py`: `truth_from` on the sample; `compare` with a perfect parse (no issue) and with each kind of error.
2. **Tiers** (§2): rule `tier`, `check(inp, tier)`, `Report.merge`, `CheckInput.doc` / `deep`, `RenderLoop` settled task and `deep_check`, `AtsBar` Deep check button, bench stages. `tests/test_preview_scheduling.py`: the settled report arrives after the fast one and is dropped when stale; the bar does not dim while settling.
3. **Text rules** (§4) + tests (passing and failing cases).
4. **PDF reader** (§5.1, §5.2): `pdf/read.py`, `tests/test_pdf_reader.py` (the sample and fixtures: every expected string read from the runs, fonts with ToUnicode, links, `/Title`, `/Lang`, headings in the structure tree; damaged / truncated / non-PDF input never raises past `PdfReadError`; limits). Then the structure rules (§5.3) + tests.
5. **Geometry rules** (§6) + tests (hand-built `PdfDoc`s, and rendered custom templates in `tests/test_ats_pdf.py`).
6. **Simulated parser** (§7) + tests: parse the sample and both perf fixtures under every date format exactly; failing cases per rule.
7. **Compiler probe** (§8.1): markers in the built-in template, `TypstFacts.sections`, `section-order`. Byte-identity check of the default PDF (masked).
8. **Deep tier** (§8.2, §8.3): `resume/fixtures.py`, `check_deep`, raster rules, the button in both editors. Tests: deep findings for a sidebar template; none for the default.
9. **Corpus** (§8.4): `tests/ats_corpus/`, `tests/test_ats_corpus.py`.
10. **Docs:** `AGENTS.md` ("ATS checker": tiers, new modules, adding a rule with a tier, the PDF reader's scope; file structure; test commands), `TESTING.md` (manual checks below), `docs/perf/preview-baseline.md` (reader / settled timings, corpus table).

---

## 10. Verification

```bash
uv run python tests/test_ats.py
uv run python tests/test_ats_pdf.py
uv run python tests/test_pdf_reader.py
uv run python tests/test_ats_corpus.py
uv run python tests/test_preview_scheduling.py
uv run python tests/test_template_editor.py
uv run python tests/test_entry_points.py
uv run python tests/test_pdf_correctness.py
uv run python tests/test_matrix.py --quiet
uv run python tests/test_matrix_ui.py --quiet
# plus every other test in AGENTS.md
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50 --chars 40
```

**Manual** (`uv run python main.py`). Record results in `TESTING.md`.
1. Type in a bullet: the bar updates as fast as before; a moment after typing stops, settled findings (if any) appear without the bar dimming.
2. Templates → Duplicate → Source: set `#set text(hyphenate: true)` and `#set par(justify: true)`. `hyphenation` appears once a long bullet wraps.
3. Wrap the contact block in `#set page(header: …)`: `header-footer` appears.
4. Colour one skill white: `hidden-text` appears.
5. A sidebar template: `columns` and `section-order` appear. Press Deep check: the robustness findings appear, and disappear at the next edit.
6. The default template with your real data: no new findings.

---

## 11. Out of scope / later

- OCR of rasterised pages (needs a dependency).
- Emulating specific commercial ATS parsers (their behaviour is not public; see `docs/plans/ats-online.md` for checking against real services).
- DOCX output and its checks.

---

## 12. As implemented (2026-12-06)

Implemented on `ats` in the order of §9; every suite in §10 passes, the bench
budgets hold, the default PDF is byte-identical (masked compare, 12 cases), and
the precision gate holds (sample, typical, large × 3 date formats × 9 layout
variants, deep tier on the default layout: no extended finding). Differences
from the text above:

- **Comparator:** `compare(parsed, truth)` returns a `Comparison(contact, jobs,
  education, skills)` (`.all()`), one list per `parsed-*` rule. Jobs are
  compared only when every job prints a start date.
- **Simulated parser:** reads the extracted page text (`CheckInput.text`
  lines). A job's header is the date line's text, joined with the wrapped line
  above it (two lines when the dates stand alone), so long titles that wrap
  don't split jobs. `EMAIL` is anchored at run starts (linear on long runs).
- **Compiler probe:** markers are always compiled (no second, check-only
  compile with `sys.inputs.ats_probe`): they have no size, so the PDF is
  unchanged and the query costs < 0.1 ms. Only `section-order` uses them;
  `columns` tells sections apart by the expected strings (`KindIndex`: full
  summary / project texts, no dates).
- **Geometry:** from `pdf/read.py` (runs, fills, strokes), not from QtPdf
  selections (~17 ms per page, rejected). `columns` pairs line segments whose
  baselines share a band: a gutter of 1 font size on different baselines, 3 on
  the same one (a right-aligned date is no column). `hidden-text` samples nine
  points of the glyph box, so a rule line crossing the text doesn't hide it.
- **Raster:** 36 dpi, composited on white (QtPdf renders a transparent page).
  Only `text-as-graphics`; `ink-contrast` was dropped (the reader's colours +
  `PageInfo.background()` give `hidden-text` without pixels).
- **Deep tier:** eight variants (long-titles, many-pages, accents, minimal,
  long-urls, extra-bullet, swap-sections, synonym-heading). No Deep check
  button (user decision): it runs automatically right after the settled
  tier, for resumes of up to 2 pages (`ui/render_loop.py:DEEP_MAX_PAGES`;
  the app targets 1-page resumes), ~0.2 s. An edit cancels it within ~5 ms
  (`ats/cancel.py` checkpoints). On 4 pages its QtPdf calls stalled the UI
  ~30 ms, so longer resumes skip it (`docs/perf/preview-baseline.md`).
- **Corpus:** `case.json` = `about`, `expect`, optional `patch`
  (`{file: [[old, new]]}` on the built-in files), `absent: "extended"` and
  `layouts` (the default case). Cases: sidebar, header-contact, white-text,
  tiny-text, rotated, hyphenated, glued, wrong-link, no-title, placed-skills,
  default. `no-tags` was not built (Typst always tags). The corpus runs the
  fast and settled tiers; the deep tier is covered by `tests/test_ats.py` and
  the scheduling tests. Results: every expected rule found (table in
  `docs/perf/preview-baseline.md`).
- **Coverage follow-up (2026-12-06):** `text-as-graphics` fired on every
  glyph when the reader couldn't read a page (`content` / `fonts` in
  `unsupported`): it now stays silent, and `deep_facts` doesn't raster such
  pages (`ats/rules/deep.py:RASTER_NEEDS`). It also could not see outlined
  text, because every filled path counted as explained ink: the reader now
  marks letter-shaped fills (`Fill.glyph_like`) and the raster ignores them.
  The corpus runs the deep tier, has an `also` list (any other extended
  finding fails), and gained `outlined-text` and `narrow-headings`; the date-format
  precision gate and the default PDF's byte identity
  (`tests/golden/default-pdf.json`) are now tests.
- **Tests:** settled rules are tested on the sample's real `PdfDoc` with
  edited runs / fills / links (`tests/test_ats.py`), not on hand-built
  templates in `tests/test_ats_pdf.py`. Matrix rows: `pdf.read_pdf`,
  `ats.simparse.parse`, `ats.check(settled)`.
