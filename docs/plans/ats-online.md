# Plan: Online ATS checks behind an anonymizer

> **For the implementing agent.** This document stands alone. It is meant to be executed in a separate worktree of the ResumeGen repo, branched from `ats` at `b070045` (the local ATS checker and template editor are in place).
>
> - Follow `AGENTS.md`: code style, `from __future__ import annotations`, parameterized SQL, no DB commit per keystroke.
> - Always run Python with `uv run python …`.
> - Do not run deployment or infra commands.
> - Work in the order of §10. Every step must leave all tests green.
> - §0 lists behaviour that **must not break**. Treat it as an acceptance checklist.
> - **No new dependencies.** Network code uses the standard library only (`urllib`), like `sync/client.py`.
> - **The only network traffic this plan adds is the one described in §2.** Tests use loopback servers only. If a step seems to need any other call, stop and ask the user.

## Context

The local checker (`ats/`) tells the user whether a PDF is parseable, but it is our own approximation. Commercial ATS checkers and resume-parsing services read resumes with their own extractors and parsers. Their verdicts are a useful second opinion, but sending a resume to them means sending personal data over the internet.

**Goal.** From the resume editor, the user presses **Check online…**. Then:
1. The app takes the application's resume document (`job_application.resume_doc`, its `main`).
2. It **anonymizes** every piece of personal information: contact details, organization / school / project names, URLs, locations, dates, and personal data found inside free text. The anonymized resume keeps the **structure and shape** of the real one, so the PDF rendered from it looks as close as possible to the real PDF: same sections, same line breaks, same page count, same kinds of characters.
3. The user **reviews and can edit** exactly what will be sent: the anonymized PDF, the outgoing text, every request. Nothing leaves the machine before the user confirms.
4. The app sends the anonymized resume to each selected provider: **one request and one response per provider**.
5. Each provider's response is turned into findings (warnings / errors, with how to fix them when possible), which are **mapped back** onto the real resume and shown like the local checker's findings.

**Why anonymizing works.** An ATS mostly depends on document structure and shape: what text is extractable, in which order, under which headings, with which date patterns and contact formats. Content matters too, which is why free text (bullets, summary, skills) is kept, with personal data inside it removed.

**Decisions (from the user):**
- **Anonymizing rule.** Every anonymized string keeps its structure: lowercase letters become lowercase letters, uppercase become uppercase, digits become digits, and every word keeps its length. The output must **not depend on the input string itself**, other than the properties that determine what the PDF will look like (§3.1).
- **Free text is kept**, but personal data inside it is detected and anonymized (mostly the summary, but also experience, projects and the rest; §3.4). The review step lets the user **edit** the outgoing text, to catch anything the anonymizer missed (§4).
- *(Superseded 2026-12-08: providers are built in only, see the end.)* **Providers are configurable** (a list of endpoints), and each one's **strategy is programmable**: how the request is built and how the response is read. Strategies are in-repo Python modules, plus a built-in declarative `generic_json` strategy configured in JSON. No code is loaded from outside the repo (§5).
- **Several providers in one check.** The user selects providers, reviews once, confirms once, and the app makes **one call per selected provider**. This is the one approved exception to "one call": no provider ever gets more than one request (§2).

**Decisions made in this plan** (change them here if needed):
- **Off by default.** Settings are stored per machine in `~/.resumegen_ats_online.json` (same pattern as `sync/config.py`), **never** in `app_settings`, which is synced. API keys live only there.
- **No DB or schema change**, so `APP_VERSION` stays 1.1. Online results are kept **in memory only**: once mapped back they contain real personal text, and they are a snapshot of one moment.
- **Dates are shifted, not kept.** The local checker's plan (`docs/plans/ats-checker.md` §4.3) said the anonymizer keeps dates. This plan changes that: all dates move by one random offset (§3.3). Update `ats/__init__.py` and AGENTS.md accordingly.
- **No vendor-specific adapters in v1.** Real vendor APIs must be checked against their documentation first. §5.5 explains how to add one.

---

## 0. Must not break

- **Everything in the local checker keeps working** unchanged: the bar, the panel, Show, the template editor, the offline guarantees of `ats/`, `pdf/extract.py`, `templates/files.py`, `resume/sample.py`, `ui/ats`, `ui/render_loop.py`, `ui/editor_frame.py`, `ui/template_editor`. The AST scan in `tests/test_ats.py` stays green.
- **With online checks disabled (the default), nothing changes:** no button, no config file written, no new import of a network module at startup.
- **The resume document is never modified** by an online check. Edits in the review step change only the outgoing copy. The application row is unchanged afterwards (byte-identical `resume_doc`).
- **Nothing is sent before the user confirms** on the review page, and what is sent is exactly what was shown (§4.4).
- **Live preview performance** of the resume editor is unchanged: `tools/bench_preview.py` budgets still pass.
- **Sync** is untouched: the config file is not synced and holds no data from the DB.

---

## 1. Terms

| Term | Meaning |
|---|---|
| **Provider** | One configured endpoint: name, URL, strategy, API key, options. |
| **Strategy** | Pure code that builds the provider's one request from a `Payload` and reads its one response into findings. |
| **Anonymized** | The anonymized copy of `main` plus the local reverse map and the ground truth. |
| **Outgoing** | The anonymized copy as the user has reviewed and edited it, the PDF rendered from it, and the requests built from it. |
| **Truth** | What an ATS should extract from the outgoing resume (name, email, jobs, dates, …), with each value's `Location`. |
| **Leak scan** | A local search of everything outgoing for original personal values. |

---

## 2. Network calls

This is the complete list. Anything else is a bug.

| When | What | How many |
|---|---|---|
| The user presses **Send** on the review page | One HTTPS request to each **selected** provider, one response read | **1 per selected provider** |

- **Not done:**
  - no redirect is followed: a 3xx response is an error ("The provider redirected to … ; not followed");
  - no retries (a failure is shown; **Check again** starts a new check with a new review and confirmation);
  - no "test connection" button, no update checks, no provider discovery, no telemetry, no cookies, no keep-alive reuse across providers.
- **Not an HTTP call, but network traffic all the same:** the operating system's DNS lookup of each provider's host, and the TLS handshake on the same connection. If the user's environment sets a proxy (`HTTPS_PROXY`), `urllib` sends the request through it; still one request. The review page says so when a proxy variable is set.
- **Provider types this design does not support**, because they need more than one call. Each would need the user's explicit approval and a change to this section:
  - **upload-then-poll** APIs (submit, get a job id, poll for the result);
  - **OAuth token exchange** (get a token, then call);
  - **web forms with CSRF tokens or sessions** (GET the page, then POST);
  - results returned **as a URL** to fetch;
  - anything needing a browser (JavaScript, captcha).

  Only API-key or no-auth endpoints that answer the upload in the same response fit.
- **One network module.** `ats_online/transport.py` is the only new module allowed to import `urllib`, `http`, `socket` or `ssl`. A repo-wide AST test lists every importer of those modules and allows only `sync/client.py` and `ats_online/transport.py` (and test files).

---

## 3. Anonymizing (`ats_online/anonymize.py`, `ats_online/pii.py`; Qt-free, no I/O)

### 3.1 Character anonymizing (the core rule)

`anonymize_text(text, ctx) -> str` replaces each character on its own:

| Character | Becomes |
|---|---|
| ASCII lowercase | a random ASCII lowercase letter **of the same width class** |
| ASCII uppercase | a random ASCII uppercase letter of the same width class |
| ASCII digit | a random digit; the first digit of a number stays non-zero if it was |
| Other letter (é, ß, Ж, 中 …) | a random letter of the same Unicode category and case, drawn from **the letters of that class that already occur in the document** |
| Anything else (space, punctuation, symbols, emoji) | unchanged |

- **Width classes** are a fixed table, the same for every font: narrow (`f i j l r t I J`), wide (`m w M W`), regular (everything else); digits are one class (tabular in most fonts). Choosing within the class keeps line widths, line breaks and the page count close to the real PDF.
- Drawing non-ASCII letters from the document's own letters keeps **font coverage and fallback** the same (a letter the font lacks would render differently).
- **Word lengths, whitespace and punctuation are kept**, so the text has the same shape.
- **Randomness:** `secrets.SystemRandom`, fresh for every check. Two checks of the same resume produce unrelated replacements, so they can't be correlated or diffed. Tests inject a seeded `random.Random`.

**Independence from the input.** The output depends on the input only through the per-character classes above (case, width class, digit, unchanged symbol): exactly the properties that shape the PDF. A test proves it: two inputs with the same class sequence (for example "Dave" and "Kate", both upper-regular + lower-regular×3) anonymize to **identical** output under the same seed.

**One more property is used: equality.** Within one check, the same token (a maximal run of letters and digits, compared case-folded) always gets the same replacement, with each occurrence's case pattern re-applied ("Acme" / "ACME" → "Qbrt" / "QBRT"). Without this, an employer named in a bullet would not match its job entry, and a provider comparing the two would report false problems. The doc says so explicitly: equality is the only input property used beyond shape.

**The mapping is injective and changes every token.** An anonymized token never equals another token's anonymize (re-draw on collision), never equals its own original when it has two or more characters, and never equals any original token of the document (so the reverse map is unambiguous).

### 3.2 Structured fields

`anonymize(main, rng=None, today=None) -> Anonymized` deep-copies `main` and anonymizes:

| Section / field | Rule |
|---|---|
| `contact.name`, `contact.location`, website `label` | §3.1 per token |
| `contact.email` | local part and domain labels per §3.1; the TLD is replaced by a real TLD of the same length (`com`/`net`/`org`, `io`/`co`/`de`, …) |
| `contact.phone` | separators, `+` and the country calling code (1–3 digits after `+`) kept; every other digit per §3.1. Keeping the country code is a small, documented leak: without it providers report "invalid phone number". |
| website `url`, `organization_website`, `school_url`, project `link` | §3.5 |
| experience `organization_name` | anonymized |
| experience `position_name` | **kept**: a job title is not personal on its own, and it is what ATS keyword matching reads |
| experience `organization_description`, `location` | anonymized |
| education `school`, `location` | anonymized; `degree`, `field` kept |
| education `gpa` | digits per §3.1 |
| projects `name` | anonymized |
| every `start_date` / `end_date` | §3.3 |
| free text: summary `text`, bullet `text`, project `text`, keywords, languages | kept, with personal data replaced (§3.4) |

Never leaves the machine: `uid`, `origin_id`, `source_profile_id`, and the style's `template_id`, `template_name` and `files`. Payloads that carry structured data (`view` JSON) are built from a whitelist of keys (§5.1).

### 3.3 Dates

> **Superseded (2026-12-08):** dates are no longer shifted; they are sent as typed. See "Direction update (2026-12-08)" at the end.

- One random shift of **12 to 72 months into the past**, the same for every date of the check (`Anonymized.date_shift_months`).
- Applied to every ISO-ish date in `main` (`YYYY-MM-DD`, `YYYY-MM`, `YYYY`; the formats `templates/templates.py:format_date` reads). The day is clamped to the new month's length.
- Order, durations and gaps between jobs are kept, and no date can land in the future. The template formats the shifted dates as usual, so the printed date style is unchanged.
- Years and month-year mentions in free text ("since 2019", "March 2021") get the same shift (§3.4).
- An unparseable date value is anonymized per §3.1.

### 3.4 Personal data inside free text (`ats_online/pii.py`)

Run on every kept free-text field (summary, bullets, project text, keyword and language names, organization descriptions when kept):

1. **Known values (automatic).** Every original structured value anonymized in §3.2, plus:
   - its core form without a legal suffix or a leading "The" ("Acme" from "Acme Inc.", "Acme GmbH"),
   - each token of the person's name (first name alone, last name alone),
   - each URL's host and handle, the email local part.

   Matched case-insensitively at word boundaries, longest first, and replaced with the consistent replacement (§3.1 equality).
2. **Patterns (automatic).** Emails, URLs and bare domains (`word.tld`), phone numbers (seven or more digits with the usual separators), `@handles`: anonymized per §3.2 rules. Years (`19xx`/`20xx`) and month-year mentions: shifted per §3.3.
3. **Suggestions (not automatic).** Capitalized tokens that are not at the start of a sentence, are not in the user's keywords (the `keywords` section and the origin's keyword library) and are not in a small built-in list of common technology and business terms (`ats_online/vocab.py`). These are likely names of people, clients or places. They are **highlighted in the review step** with a one-click **Anonymize**, not anonymized automatically: anonymizing "Python" or "AWS" would ruin the content check.

Each replacement is recorded as a span `(field path, start, end, kind)` with kind `known`, `pattern` or `suggestion`, for highlighting.

### 3.5 URLs

- Kept: the scheme, `www.`, the TLD (replaced per the email rule), and an allowlist of public platform hosts with their fixed path prefixes: `linkedin.com/in/`, `github.com/`, `gitlab.com/`, `stackoverflow.com/users/`, `x.com/`, `twitter.com/`, `medium.com/@`, `behance.net/`, `dribbble.com/`. Keeping these says only that the person uses the platform, and lets the provider recognise a LinkedIn or GitHub link.
- Everything else (other hosts, handles, paths, query strings) is anonymized per §3.1.
- A URL-shaped display text that equals the URL is anonymized to the same result, so link text and target still match.

### 3.6 Result

```python
@dataclass(frozen=True)
class Anonymized:
    main: dict                    # anonymized copy of main (uids kept: they stay local)
    reverse: dict[str, str]       # anonymized token / value -> original
    date_shift_months: int
    spans: tuple[Span, ...]       # what was replaced, for highlighting
    suggestions: tuple[Span, ...] # possible names left as typed
```

`Anonymized.truth` is computed from the outgoing `main` by `ats/truth.py:truth_from(view, main)` (§5.3), after the user's edits.

---

## 4. Review: check what will be sent, and edit it

### 4.1 Outgoing state (`ats_online/outgoing.py`, Qt-free)

```python
@dataclass
class Outgoing:
    anonymized: Anonymized
    main: dict             # anonymized.main plus the user's edits
    edits: dict[str, str]  # field path -> edited text (for Reset)
```

- Edits change **only** this copy. The resume document and the database are never written.
- Each field can be **reset** to its anonymized value, or **anonymized** entirely with §3.1 (useful for a bullet that is all personal detail).
- A user edit has no reverse mapping. Findings that quote edited text are shown as they come back.

### 4.2 Outgoing PDF

- Rendered with the resume's own style and template from the outgoing `main` via `resume/render.py:render_full`, on a worker, through `RenderLoop` with a new `check=False` flag (no local ATS check for the outgoing copy).
- The PDF's metadata comes from the template: the built-in `main.typ` does `#set document(title: data.contact.name, author: data.contact.name)`, so `/Title`, `/Author` and the XMP packet carry the **anonymized** name. The leak scan (§4.3) still checks the raw bytes, because a custom template could put anything there.
- The PDF is shown in a `PdfPreviewWidget` next to the field list, and re-rendered on every edit (latest wins).

### 4.3 Leak scan (`ats_online/leak.py`, Qt-free except the extraction it is given)

Looks for every **original** personal value in everything outgoing:

- **Needles:** every original value anonymized in §3.2 of 3 or more characters, each token of the person's name, the phone number's digit run (also with separators removed), the email local part, each URL handle, and every original token the user anonymized by hand in review.
- **Haystacks:**
  - every request's URL, non-auth headers and body bytes;
  - the outgoing PDF's **extracted text** (`pdf/extract.py:pdf_facts`, run on the worker);
  - the PDF's **raw bytes**, with every `FlateDecode` stream inflated (`zlib`), searched as UTF-8, Latin-1 and **UTF-16BE** (PDF text strings in `/Title`, `/Author` are often UTF-16).
- Comparison is on the normalized form (`ats/facts.py:normalize`) for text, and case-insensitive bytes for raw data.
- **Result:** a list of hits `(needle label, where, excerpt)`. Each hit can be fixed by editing, or acknowledged as **"Not private, send anyway"** (for example a common first name that also appears as a word).

### 4.4 Send gate

**Send to N providers** is enabled only when all of these hold:
1. at least one provider is selected;
2. the outgoing PDF render is current (no render in flight, no pending edit);
3. every request has been built from the current outgoing state;
4. the leak scan is clean, or every hit is acknowledged;
5. the user has ticked **"I reviewed what will be sent"**.

Any edit rebuilds the requests and clears the tick and the acknowledgements. **The request objects shown are the very objects sent**: they are frozen, and the page shows a short SHA-256 of each body. Send uses those objects; nothing is rebuilt after confirmation.

---

## 5. Providers and strategies

### 5.1 Strategy interface (`ats_online/strategies/_base.py`, pure, no I/O)

```python
@dataclass(frozen=True)
class Payload:
    pdf: bytes          # the outgoing PDF
    text: str           # its extracted text (pdf_facts pages joined)
    view: dict          # whitelisted, anonymized view model (no uids, ids, style)
    truth: Truth        # what an ATS should extract (§5.3)

@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes
    parts: tuple[PartInfo, ...]   # for the review page: name, content type, size, preview text
    secret_headers: frozenset[str] # shown redacted ("Authorization")

@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

@dataclass(frozen=True)
class RemoteIssue:
    code: str
    severity: Severity          # "fail" | "warn"
    title: str
    message: str
    hint: str
    location: Location | None = None
    tokens: tuple[str, ...] = ()  # outgoing tokens the issue is about (artifact filter)

class Strategy(Protocol):
    id: str
    title: str
    sends: frozenset[str]           # subset of {"pdf", "text", "view"}: shown in Choose
    def validate_options(self, options: dict) -> list[str]: ...
    def build_request(self, provider: Provider, payload: Payload) -> HttpRequest: ...
    def parse_response(self, provider: Provider, payload: Payload,
                       response: HttpResponse) -> list[RemoteIssue]: ...
```

- Strategies **never do I/O**: no network, no files. The AST scan covers `ats_online/` (all modules except `transport.py`).
- Strategies are registered in `ats_online/strategies/__init__.py:STRATEGIES` (`id → instance`), the same way rules are registered in `ats/rules/__init__.py`.
- A strategy that raises in `build_request` disables that provider for the check (shown on the review page); one that raises in `parse_response` gives that provider an error status. Neither breaks the dialog.
- The multipart file name is always `resume.pdf`, never the application's file name (which may contain the person's name).

### 5.2 `generic_json` strategy (declarative)

> **Superseded (2026-12-08):** there are no user-defined providers; `generic_json`, `jsonpath.py` and the provider editor were removed. Providers are built in, one implementation each. See "Direction update (2026-12-08, part 2)" at the end.

Configured per provider in `options`:

```json
{
  "request": {
    "method": "POST",
    "body": "multipart",                 // "multipart" | "pdf" | "json"
    "file_field": "file",                // multipart: the PDF part's name
    "form": {"language": "en"},          // multipart: extra fields
    "json": {"text": "{text}"},          // json body: {text} / {view} placeholders
    "headers": {"Authorization": "Bearer {api_key}"},
    "secret_headers": ["Authorization"]
  },
  "response": {
    "mode": "findings",                  // "findings" | "parsed"
    "findings": "data.issues[*]",        // path to the list
    "fields": {"code": "id", "severity": "level", "title": "title",
               "message": "message", "hint": "suggestion"},
    "severity_map": {"error": "fail", "critical": "fail", "*": "warn"},
    "parsed": {"name": "data.name", "email": "data.emails[0]",
               "jobs": "data.positions[*]",
               "job": {"title": "title", "org": "company", "start": "start", "end": "end"},
               "skills": "data.skills[*].name"}
  }
}
```

- **Paths:** a minimal dotted syntax with `[n]` and `[*]` (`ats_online/jsonpath.py`, about 40 lines, no dependency). A missing path is an empty result, not an error.
- **`findings` mode:** each item becomes a `RemoteIssue`; unknown severities map to `warn`.
- **`parsed` mode:** the extracted fields become a `ParsedResume` and go to the comparator (§5.3), which produces the findings. This mode suits resume-parsing APIs, which return what they extracted rather than advice.
- `validate_options` checks the shape and reports errors in the provider dialog (§7.2).

### 5.3 Ground truth and comparator (`ats/truth.py`, `ats/parsed.py`; shared)

These modules are offline, Qt-free and shared with `docs/plans/ats-checker-extended.md` (its simulated parser uses the same comparator). **Whichever plan lands first creates them**; the other reuses them.

- `truth_from(view, main) -> Truth`: name, email, phone, URLs, and per job / education entry its title, organization, start, end and `Location`s; skills; section headings in order.
- `ParsedResume`: the same fields, as extracted by a parser (all optional).
- `compare(parsed, truth) -> list[Issue]`: field-level issues, each with the truth's `Location`:
  - name / email / phone not found or different;
  - job count different; for each matched job, title, employer or dates wrong;
  - education entries missing;
  - skills recall below 80 %.

  Matching is on `normalize`d text; dates compare by year and month. Jobs are matched by best text similarity, so one missing job does not shift all the others.

### 5.4 Back to the real resume

`ats_online/deanonymize.py`:
- **Artifact filter.** Drop issues that are expected false positives of anonymizing: spelling or unknown-word issues, and "company / school / location not recognized" issues, whose `tokens` (or quoted words) are all anonymized tokens.
- **Text.** Replace anonymized tokens in `title`, `message` and `hint` with their originals (longest first, word boundaries). Shift back dates in the text (`YYYY-MM`, `Mon YYYY`, `YYYY`) by the check's offset, on a best-effort basis.
- **Location.** Kept as given (the outgoing `main` has the same `uid`s, which never left the machine), or `None`.
- **Finding.** `Finding(rule_id=f"online:{provider.id}:{code}", severity, scope="content", title, message, hint, location)`. One `Report` per provider.

### 5.5 Adding a provider strategy

1. Read the vendor's API documentation. Confirm the endpoint takes the resume and answers in **the same response** (§2). If not, stop: it needs the user's approval.
2. *(Removed 2026-12-08: no `generic_json`.)*
3. Write the provider's account fields (`accounts.py`), requests and reader (`providers/<vendor>.py`) and strategy (`strategies/builtin.py`) implementing `Strategy`, register it, and add tests that feed recorded (hand-written, anonymized) responses to `parse_response`. Never call the vendor from tests.

---

## 6. Configuration (`ats_online/config.py`)

> **Superseded (2026-12-08):** there are no user-defined providers; the file holds `enabled`, `accounts` (per built-in provider) and `last_selection`; an old `providers` list is ignored. Providers are built in, one implementation each. See "Direction update (2026-12-08, part 2)" at the end.

`~/.resumegen_ats_online.json`, per machine, never synced:

```json
{
  "enabled": false,
  "providers": [
    {"id": "my-parser", "name": "My parser", "url": "https://parser.example/v1/parse",
     "strategy": "generic_json", "enabled": true, "api_key": "", "options": {...}}
  ],
  "last_selection": ["my-parser"]
}
```

- `OnlineConfig.load(path=None)` / `save(path=None)`: the same pattern as `sync/config.py` (tolerant of a missing or damaged file, unknown keys dropped, wrong types back to defaults, atomic write, `chmod 0600` before the replace).
- **Loading the config never creates the file.** It is written only when the user changes the settings.
- `id` is unique, `[a-z0-9-]{1,40}`; `url` must be `https://` (plain `http://` only for `localhost` / `127.0.0.1`, for testing); `strategy` must be registered.
- API keys are never logged, never shown in full (the field is a password field), and never put into requests except through the strategy's headers.

---

## 7. UI

### 7.1 Resume editor

- `ui/wizard/step_preview.py:_build_header`: a **Check online…** button next to the Template picker, **hidden** unless the config is enabled and has at least one enabled provider. The config is read when the editor is shown (cheap file read), not per keystroke.
- After a check, the button reads **Online: N issues** (or "Online: passed") and reopens the results; it reads **Online: N issues (older version)** once `main` has changed since the check (compare the `main` JSON hash).
- Results are kept in the `StepPreview` instance only. Closing the application forgets them.

### 7.2 Settings

> **Superseded (2026-12-08):** there are no user-defined providers; the tab has the master toggle and one account section per built-in provider (no provider table, no Add / Edit / Remove). Providers are built in, one implementation each. See "Direction update (2026-12-08, part 2)" at the end.

`ui/views/settings.py`: an **Online ATS checks** group under Sync:
- a master toggle (off by default) with a one-line explanation ("An anonymized copy of your resume is sent only when you press Send");
- the provider table (name, host, strategy, enabled);
- Add / Edit / Remove. The edit dialog has name, URL, strategy combo, API key (password field), options (a JSON text box validated by `strategy.validate_options` on OK).
- No "test connection" button (§2).

### 7.3 The dialog (`ui/ats/online_dialog.py`)

A modal `QDialog` with three pages (`QStackedWidget`):

1. **Choose.** A checklist of enabled providers (last selection remembered in the config). Each row shows the host and what it receives (`strategy.sends`: "PDF", "text", "structured data"). Next anonymizes (§3) and goes to Review.
2. **Review.**
   - Left: the outgoing fields, grouped by section. Each field shows the text that will be sent, editable, with spans highlighted (anonymized: green; suggestion: amber, with a Anonymize button; unchanged personal value found by the leak scan: red). Per field: Reset, Anonymize all.
   - Right: the outgoing PDF (`PdfPreviewWidget`).
   - Below: per provider, the request: method, URL, headers (secret headers redacted), parts with content type and size, a **View** button for text bodies, and the body's short hash. A note when a proxy variable is set.
   - The leak scan's result, with each hit's "Edit" (focus the field) and "Not private, send anyway".
   - "I reviewed what will be sent" and **Send to N providers** (§4.4).
3. **Results.** Per provider: a status (sending… / done in 1.2 s / error: message), then its findings in an `AtsPanel` (`ui/ats/panel.py`). Show calls `StepPreview.show_location` and raises the editor. **Check again** goes back to Choose and starts over: a new anonymize, a new review, a new confirmation.

- Cancel during sending stops waiting; the dialog says the requests may already have been received.
- The anonymize and the leak-scan needles hold original values; they live in the dialog only and are dropped when it closes.

### 7.4 Sending (`ats_online/run.py` + a QRunnable per provider)

- `run.prepare(main, providers, rng) -> Outgoing` (Qt-free).
- `run.build_payload(outgoing, pdf, text) -> Payload` and `run.build_requests(payload, providers) -> list[(Provider, HttpRequest)]` (Qt-free).
- One `QRunnable` per selected provider: `transport.send(request)` then `strategy.parse_response(...)` then `deanonymize`, all on the worker; it emits `(provider_id, Report | error)`. Requests run in parallel; each has its own 30 s timeout.

---

## 8. Transport (`ats_online/transport.py`)

```python
def send(request: HttpRequest, budget: CallBudget, timeout: float = 30.0) -> HttpResponse:
```

- `budget.spend()` first: a `CallBudget` allows exactly one call and raises on a second (a programming error).
- An opener built with `urllib.request.build_opener(_NoRedirect)`, with no `HTTPCookieProcessor`. `_NoRedirect.redirect_request` returns `None`, so a 3xx raises `HTTPError`, reported as "redirected to … ; not followed".
- HTTPS only, except `http://localhost` / `127.0.0.1` / `::1` (tests). Default TLS verification (`ssl.create_default_context()`); never disabled.
- The response is read up to `MAX_RESPONSE_BYTES = 2 MiB`; a longer one is an error. Non-2xx statuses are returned to the strategy (some APIs explain errors in the body), and the strategy decides.
- A generic `User-Agent: ResumeGen` and no other identifying header.
- Errors (`URLError`, timeout, TLS) become `TransportError(message)`, shown as the provider's error status.

---

## 9. Offline and privacy guarantees, and how they are tested

| Guarantee | Test |
|---|---|
| Only `sync/client.py` and `ats_online/transport.py` import network modules | AST scan over the repo (`tests/test_ats_online.py`) |
| `ats_online/` except `transport.py` is offline | Added to the `OFFLINE_PATHS` scan in `tests/test_ats.py` |
| Disabled by default; no file written on load | `OnlineConfig.load` on a temp home; button hidden in `StepPreview` |
| One call per selected provider, no redirect | Loopback `http.server` counting connections; a 302 server whose target is never hit |
| Nothing is sent before confirmation | Dialog test with a recording fake transport: zero calls until Send |
| What is sent is what was shown | The recorded request bodies equal the reviewed objects' bytes |
| No original value in outgoing data | Leak scan on the typical / large fixtures and the sample: zero hits after anonymizing |
| The resume is never modified | `resume_doc` bytes equal before and after a full check |

---

## 10. Implementation order (each step leaves every test green)

1. **Anonymizer and dates** (§3.1–3.3, §3.5, §3.6): `ats_online/__init__.py`, `anonymize.py`. `tests/test_anonymize.py`: class preservation, shape-only output (same-shape inputs → identical output under one seed), consistency, injectivity, never equal to the original, dates shifted into the past with durations and order kept, email / phone / URL shapes, reverse map round-trip.
2. **Personal data in free text** (§3.4): `pii.py`, `vocab.py`. Tests: known values (full, core, name tokens), patterns, years shifted, suggestions not auto-anonymized, keywords never suggested.
3. **Shared truth and comparator** (§5.3): `ats/truth.py`, `ats/parsed.py`, unless the extended-checker plan already added them. Tests in `tests/test_ats.py`.
4. **Strategies** (§5.1, §5.2): `strategies/_base.py`, `generic_json.py`, `jsonpath.py`, `deanonymize.py` (§5.4). Tests with hand-written responses: findings mode, parsed mode through the comparator, artifact filter, de-anonymizing text, dates and locations.
5. **Leak scan** (§4.3): `leak.py`. Tests: needles in bodies, headers, extracted text, raw PDF streams, UTF-16BE metadata; auth headers excluded.
6. **Config** (§6): `config.py`. Tests: defaults, damaged file, unknown keys, `0600`, no file written on load, validation.
7. **Transport** (§8): `transport.py`. Loopback tests: one connection, redirect not followed, timeout, size cap, HTTPS required for non-loopback hosts, budget refuses a second call. Repo-wide network-import scan. `tools/fake_ats_server.py` (loopback only) for the manual checks.
8. **Orchestration** (§7.4): `run.py`, `outgoing.py`, `RenderLoop(check=False)`. Full flow with a fake transport: calls == selected providers, nothing before Send, bodies equal the reviewed ones.
9. **Dialog** (§7.3), **editor button** (§7.1), **Settings** (§7.2). `tests/test_ats_online_ui.py` (offscreen): button hidden by default and shown when configured; an edit clears the tick and rebuilds the requests; an unacknowledged leak disables Send; results' Show focuses the field in the editor; the application row is unchanged.
10. **Matrix rows** in `tests/test_matrix.py` (anonymize, pii, leak scan, jsonpath, generic_json, config) and `tests/test_matrix_ui.py` (dialog actions).
11. **Docs.**
    - `AGENTS.md`: a new "Online ATS checks" section (modules, §2 network list, anonymizing rules, adding a strategy, privacy tests); update the §4.3 bullets in "ATS checker" (dates are shifted now); file structure; test commands.
    - `ats/__init__.py` docstring: the updated constraints.
    - `docs/ats-online-providers.md`: example `generic_json` configs (generic only, no real vendor claims).
    - `TESTING.md`: the manual checks of §11.

---

## 11. Verification

```bash
uv run python tests/test_anonymize.py
uv run python tests/test_ats_online.py
uv run python tests/test_ats_online_ui.py
uv run python tests/test_ats.py
uv run python tests/test_ats_pdf.py
uv run python tests/test_entry_points.py
uv run python tests/test_matrix.py --quiet
uv run python tests/test_matrix_ui.py --quiet
# plus every other test in AGENTS.md
QT_QPA_PLATFORM=offscreen uv run python tools/bench_preview.py --typing --interval 125 50 --chars 40
```

**Manual** (`uv run python main.py`, on a copy of a real DB, with a local test server: `uv run python tools/fake_ats_server.py`, a loopback-only `http.server` that logs each request and answers a fixed JSON). Record results in `TESTING.md`.
1. With online checks off, no button appears and `~/.resumegen_ats_online.json` does not exist.
2. Add the local server as a provider (`http://127.0.0.1:…`, `generic_json`). The button appears.
3. Check online: the review page shows a PDF that looks like the real one (same sections, similar line breaks, same page count) with no readable personal data. The server has received nothing.
4. Put a client's name in a bullet: it is highlighted as a suggestion; Anonymize it. Type your own surname into the summary: the leak scan flags it and Send is disabled.
5. Send: the server logs exactly one request; its body equals what the review page showed (compare the hash).
6. Results show the findings with real names; Show opens the right field.
7. Point the provider at a URL that redirects: an error says the redirect was not followed, and the target logs nothing.

---

## 12. Out of scope / later

- Vendor-specific strategies (§5.5), each checked against the vendor's documentation.
- Multi-call providers (§2): only with the user's approval.
- Keeping online results across sessions (they hold personal text; would need a decision on where and how).
- Running online checks from the template editor (on the sample resume, which needs no anonymizing).

---

## As implemented (2026-12-07)

Built in the order of §10; all suites in AGENTS.md pass, plus
`tests/test_anonymize.py`, `tests/test_ats_online.py`, `tests/test_ats_online_ui.py`
and the new matrix rows. No network call was made outside 127.0.0.1. The
manual checks of §11 are listed in `TESTING.md` §10 and have **not** been run.

Deviations and additions:

- **One more confirmation.** After "I reviewed what will be sent" and Send, a
  Yes/No box lists the hosts once more (default No). Declining sends nothing.
- **Non-ASCII pools** (§3.1): a script with fewer than 8 letters in the
  document is topped up from a built-in alphabet of that script
  (`anonymize.SCRIPT_ALPHABETS`), so a short name still has candidates.
- **Numbers when every number is taken**: if no unused replacement of an all-digit
  token exists (1000 numbered bullets use every 3-digit number), a number that
  also occurs elsewhere is allowed (never the original itself) and kept out of
  the reverse map. Any other impossibility is a `AnonymizeError` (fail closed).
- **Unlisted fields are anonymized** (`anonymize.FIELD_RULES`): a field added to a
  section later is never sent as typed.
- **Website labels** are anonymized but are not leak-scan needles (labels such as
  "GitHub" are not personal); `vocab.NOT_PERSONAL` words (remote, hybrid, …)
  are never needles.
- **Strategy interface**: `sends(options)` is a method (what is sent depends
  on the options); `HttpRequest.headers` is a tuple of pairs with
  `secret_headers`; `Payload` is built from the rendered `main` snapshot, not
  the live outgoing dict. In `parsed` mode only the areas with a configured
  path raise issues. A response gives at most 200 findings of 2000 characters.
- **Leak scan**: request URLs are also scanned percent-decoded; streams are
  located by `/Length`; font programs (`/FontFile*` targets) and images are
  skipped; any stream that cannot be read is a hit ("unchecked data").
- **Proxy**: `config.proxy_note()` (not in `transport`, so the review page
  loads no network module); loopback URLs never go through a proxy.
- **Lifetime**: the anonymized copy and the needles are dropped when results are
  in, on Back, Check again and Close.
- **Editor button**: created only when online checks are enabled (in
  `showEvent`), so with them off the editor's header is unchanged.
- **Bench** (`tools/bench_preview.py --typing --interval 125 50 --chars 40`,
  this machine): `handoff_load` p95 on the typical fixture at 125 ms was
  5.7–5.9 ms on `02be3ad` and 6.0–6.2 ms with this work (budget 6); the
  editor's remaining per-keystroke change is one `is not None` check, so the
  gap looks like run-to-run spread, but it is unconfirmed. The large fixture's
  event-loop-lag budget (16 ms) fails on `02be3ad` too (19–25 ms).

## Direction update (2026-12-07, from the user)

Decided after the provider experiments (sample data only):

- **Pipeline**: Check online → read the resume JSON → anonymize the personal
  fields → render the PDF → the user reviews it and can edit and regenerate →
  the approved PDF and data feed the requests. The user's approval is the
  gate: **no leak scan after approval**.
- **Providers**: one implementation per provider (base64, JSON, multipart,
  several calls to its own host: whatever it needs) instead of the
  declarative `generic_json`. First: **Affinda** and **Eden AI**
  (`ats_online/accounts.py`, `ats_online/providers/`, `tools/online_trial.py`).
  Textkernel and RChilli need more research (access is through sales, and
  their ResumeQuality findings need vendor approval). ATS Screener (LLM-written
  scores) and cv-mirror-mcp (covered by the offline checker) are dropped.
- **Anonymizer**, still to be implemented:
  - The word anonymizer runs only over fields **predefined / configured as
    personal**: name, phone, email, address / location, URLs, company names,
    school and project names, etc. It never picks strings itself: no
    capitalized-word suggestions, no pattern search in free text, and a field
    that isn't listed is sent as it is.
  - Phase 1: the user edits the words to anonymize on the review page. Phase 2:
    selecting words in the UI.
  - **Not deterministic**: fresh OS randomness (`secrets.SystemRandom`) per
    check, each letter drawn at random. Within one check a word maps to one
    random token (kept in memory only, to map results back); across checks
    it differs.
  - The width classes (i/j, f/l/r/t, m/w, the rest) are secondary and may be
    loosened.
  - Partial resemblance ("Lisbon" → "Lisbkb") is acceptable as long as every
    word is anonymized.
- **Settings**: tabs Templates, Generator, Sync, Online checker (with each
  built-in provider's account fields), About. Credentials only in the local
  0600 file.

## Direction update (2026-12-08, from the user)

Decided after the Eden AI engine experiments (sample data only): parsers
glued unknown letter-garbled words onto their neighbours (a garbled
"Remote" became part of the employer, garbled schools were cut short).

- **Name**: the garbler is now the **anonymizer** (`ats_online/anonymize.py`,
  `deanonymize.py`, `AnonymizeContext`, `Anonymized`, `tests/test_anonymize.py`).
- **Stand-in words** (`ats_online/standins.py`): locations are replaced by
  other real places ("Lisbon, Portugal" → e.g. "Berlin, Malaysia"), person
  names by real first / last names, and employer / school names by sample
  company words in the spirit of "NoNameCorp" (Globex, Initech, Contoso...),
  each picked from lists of different lengths.
- **Same length for every word**, everywhere; **width** is considered too
  (the stand-in is drawn from the few closest in width).
- **Skills are not anonymized. Dates are left unchanged.** (§3.3 is gone.)
- **"Remote" is not anonymized** (nor "Hybrid", "Worldwide", ...).
- Confirmed by the user after review:
  - generic organization words ("University", "of", "Institute", "Labs",
    "Corp", ...) are kept, unless the name has nothing else;
  - a word keeps its first stand-in everywhere (the person's last name
    "Example" also becomes the same stand-in inside "Example Corp");
  - words a list can't serve (non-Latin scripts, digits, short all-caps
    acronyms, a pool used up) fall back to letter-by-letter replacement;
  - contact details (email, phone, URLs), project names, employer
    descriptions and website labels stay letter by letter.
- Edge cases the user asked to cover (`tests/test_anonymize.py` EDGE_CASES,
  rendered and leak-scanned in `tests/test_ats_online.py`): year-only and
  mixed date formats; names with 2 first + 2 last names, 1 + 2, particles
  ("de la", "van der", "bin ... Al"), hyphenated first / last names; places
  that are a city, a country, city + code, multi-word cities and countries
  ("New York", "United Kingdom", "Rio de Janeiro", "Mexico City, Mexico"),
  "Greater ... Area", "Remote (EU)", local country names ("Brasil").
  Known limit: a multi-word name with no real same-shape stand-in is
  replaced word by word ("United Kingdom" → two country names).

## Direction update (2026-12-08, part 2, from the user)

- **No custom providers.** Removed: `strategies/generic_json.py`,
  `ats_online/jsonpath.py`, the provider table and `ProviderDialog` in
  Settings, `Provider.problems()` / `to_json()`, the `providers` list of the
  config file (an old one is ignored, and dropped at the next save),
  `docs/ats-online-providers.md` and the fake server's command-line mode.
  Each provider gets its own implementation (`accounts.py`,
  `providers/<id>.py`, `strategies/builtin.py`); the tests use Affinda with
  `tools/fake_ats_server.py` on loopback.
- **Affinda**: retention is not a concern for the user. The Resume Parser
  answers on all three regions' hosts (`resume-parser.affinda.com`,
  `.us1.`, `.eu1.`: HTTP 401 "Authentication credentials were not provided"
  on `POST /v1/resumes/parse` without a key, while an unknown path gives a
  404 page; checked 2026-12-08). Only EU has parsed a resume.
- **Eden AI**: decided later (it needs three calls per check and a reader).

Still open:

1. **Anonymizer vs the 2026-12-07 rule** ("never picks strings itself; an
   unlisted field is sent as typed"). Today:
   - every field of every section kind is listed in `FIELD_RULES`
     (hard-coded in `anonymize.py`, not a setting), so "unlisted → anonymized"
     only applies to fields added later or unknown keys;
   - `pii.py` still searches free text for emails, URLs, domains, phone
     numbers and @handles, and suggests capitalized words (amber, never
     replaced unless the user clicks);
   - replacing the resume's own known values where free text repeats them
     (the person's name, employer, city) is kept either way: it is not
     picking.
   The user decides which of the three to remove.
2. ~~Phase 2, select to anonymize~~: done, see part 3.
3. Commit (the user commits).

## Direction update (2026-12-08, part 3, from the user)

- **Select to anonymize** (done): each field on the review page has an
  "Anonymize selection" button and a right-click entry "Anonymize “…”
  everywhere". A partial selection is widened to whole words
  (`outgoing.whole_words`). The words are replaced in every field by the
  letter rule: same length, capitals stay capitals, lowercase stays
  lowercase, digits stay digits, punctuation and spaces kept, the same word
  always gets the same replacement (a word that already has a stand-in keeps
  it). They are remembered for the leak scan (`Outgoing.manual`).
- **Field rules are a setting** (done): Settings → Online checker →
  Anonymizer lists every field of every section with a dropdown of the
  rules (`anonymize.RULES`: send as typed, person name, place,
  organization, letters, email, phone, web address, digits, free text), the
  default marked, plus "Restore defaults". Saved in
  `~/.resumegen_ats_online.json` as `field_rules`, only the entries that
  differ from `FIELD_RULES`; unknown fields or rules are dropped on load.
  The dates are listed too (default: sent as typed). A field set to "Send
  as typed" is no longer searched for in other fields. A field the list
  doesn't have (one added later without an entry) is still anonymized.
- Open item 1 above now reduces to the free-text patterns (emails, URLs,
  domains, phones, handles) and the capitalized-word suggestions: still the
  user's decision.

## Direction update (2026-12-08, part 4, from the user)

- **Free-text detection only in the summary** (closes open item 1): the
  patterns (emails, URLs, domains, phones, @handles) and the capitalized-word
  suggestions run on the summary only (`pii.DETECT_IN`). The resume's own
  values are still replaced in every free-text field (bullets, project
  text, languages): that is not picking. Anything else in a bullet is sent as
  typed unless the user selects it on the review page; the leak scan still
  flags the user's own values typed differently (a phone's digits).
  Tested with summaries that name, each twice, a name, a phone, a city /
  country, an email, a URL and a handle, the user's own and someone else's
  (`tests/test_anonymize.py::test_summary_repeated_mentions`).
- **US / AU Affinda regions**: real endpoints, nothing more to check.
- **Eden AI is a "Check online…" provider** with its own code
  (`providers/edenai.py` steps + `read`, `strategies/builtin.py`
  `EdenAiStrategy`), which approves its three calls (upload, parse, delete;
  all to api.edenai.run). A check may now be several calls
  (`run.send_steps`): every call to the provider's own host (checked when
  built and again when sent), exactly one carries the resume and is built
  before the review; later calls are shown with a placeholder for the
  upload's file id; after a failure only cleanup calls run (the delete); a
  failed delete is a note on the result. The confirmation lists each
  provider's calls. The reader handles Eden AI's standard schema (current
  job: "Present", empty, or the day of the parse).
- **Online check in the template editor** (§12 "later", now done): "Check
  online…" in the template editor's header sends the synthetic sample
  rendered with the template as edited (whatever the preview shows),
  through the same dialog (`sample=True`): nothing anonymized
  (`anonymize.as_typed`), and the leak scan looks for the library's
  personal values, except those the sample itself contains, so a template
  printing the user's name is caught before Send. Results in memory, on the
  editor's button ("(older version)" after an edit, reset on another
  template).
- **Other providers** (Textkernel, RChilli, …): deferred.
