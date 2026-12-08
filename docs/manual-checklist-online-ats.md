# Manual checklist: online ATS checker and anonymizer

Everything built for "Check online…" so far: settings, the Affinda and Eden AI
accounts, the anonymizer and its field rules, the review page (edit,
anonymize all, anonymize selection, summary suggestions, leak scan), sending,
results, and the template editor's check on the sample resume (§8b, §8c are
new on 2026-12-08, with 4.17–4.21). The automated
suites cover the logic (TESTING.md §10). This list covers what only a person
can judge: how it looks, how it reads, and how it behaves on your real data.

Tick each box. Write anything odd under **Notes** at the end, with the step
number.

---

## 0. Test sandbox: your real data is never at risk

`tools/test_sandbox.py` runs the app on a **copy** of your working database.
It runs in a separate home folder, so all four per-user files resolve inside
the sandbox:

| What | Real (never written) | In the sandbox |
|---|---|---|
| Which database is opened | `~/.resume_orchestrator` | points at the copy |
| Sync settings | `~/.resume_orchestrator_sync.json` | **sync off**, no token: nothing is pulled over the copy or pushed from it |
| Online checker settings, API keys | `~/.resumegen_ats_online.json` | empty, or a copy (`--copy-online-config`) |
| Template cache | `~/.cache/resumegen` | `sandbox/cache` |

Before every run, the tool asks the app's own path code where it would read
and write. It stops if any answer is outside the sandbox or if sync could
run. Your user fonts are linked in, so PDFs look as they normally do.

**0.1 Set up.** Close ResumeGen first.

```bash
cd <repo>
uv run python tools/test_sandbox.py setup
```

- [ ] It prints **Backup:** `<your db>.test-backup-<time>`, next to your real
      database and read-only. This is your safety copy, and it stays after cleanup.
- [ ] It prints **Copy:** `~/resumegen-test-sandbox/data/resume_orchestrator.db`.
- [ ] The row counts and version of the backup and the copy match the real
      database (the tool checks this and stops if they don't).
- [ ] The check block shows `db`, `sync`, `online` and `cache` all under
      `~/resumegen-test-sandbox/`, and `sync ready: False`.
- [ ] `Real files: unchanged since setup.`

Options: `--db PATH` if `~/.resume_orchestrator` doesn't name your database,
and `--dir PATH` (before the command) for another sandbox folder.
`--copy-online-config` starts with your current online settings and API keys.
Leave it off for the first pass: §1 tests starting from nothing.

**0.2 Run the app on the copy:** `uv run python tools/test_sandbox.py run`

- [ ] The first lines say `[sandbox] database: …/resumegen-test-sandbox/data/…`
      and `sync: off`.
- [ ] Settings → Sync shows sync as not set up. **Don't set it up in the sandbox.**
- [ ] Settings → About lists the sandbox paths, not your real ones.

**0.3 At any time:** `uv run python tools/test_sandbox.py check` shows the
paths again and compares your real files with their state at setup. They
should stay unchanged unless you used the normal app in between.

Tip: create a **test application** in the sandbox for the edge cases (§6).
It only exists in the copy.

---

## 1. Off by default, storage, secrets

- [ ] 1.1 With nothing configured, open a resume in the editor: **no
      "Check online…" button**. `ls ~/resumegen-test-sandbox/home/` has no
      `.resumegen_ats_online.json`.
- [ ] 1.2 Settings has the tabs Templates, Generator, Sync, Online checker,
      About. Opening Online checker writes no file.
- [ ] 1.3 The Online checker tab says the feature is off by default, that an
      anonymized copy is shown to you and sent only when you approve, and
      that everything on the tab is saved only on this computer.

## 2. Settings → Online checker → Providers

- [ ] 2.1 Tick *Use Affinda* with no API key, then Save: refused with "API
      key is required".
- [ ] 2.2 The Region list offers AU / Global, US and EU. Pick yours, paste
      the key and Save: "Saved on this computer…".
- [ ] 2.3 Reopen Settings: the region is kept, and the key status shows only
      the last 4 characters.
- [ ] 2.4 `ls -l ~/resumegen-test-sandbox/home/.resumegen_ats_online.json`
      shows `-rw-------`.
- [ ] 2.5 The key is not in the database:
      `grep -c "<key>" ~/resumegen-test-sandbox/data/resume_orchestrator.db`
      prints 0.
- [ ] 2.6 The Eden AI section: tick *Use Eden AI*, paste the key, pick a parser
      (Affinda, Extracta, Klippa, OpenAI), Save. Its note says three calls
      (upload, parse, delete). No custom provider list, no Add / Edit /
      Remove.
- [ ] 2.7 Tick *Enable online ATS checks*, Save, and open a resume: the
      **Check online…** button appears.

## 3. Settings → Online checker → Anonymizer (field rules)

- [ ] 3.1 Groups Contact, Experience, Education, Projects, Summary,
      Skills / Keywords, Languages, with one dropdown per field (31 in all),
      dates included.
- [ ] 3.2 Each dropdown marks one choice "(default)". The defaults:
  - Name: person name.
  - Locations: place.
  - Employer and School: organization.
  - Email, Phone, websites: their own shapes.
  - Job title, Degree, Field, Start / End, Skills: send as typed.
  - Bullets, Summary, Projects text, Languages: free text.
  - GPA: digits.
  - Website label, Project name, Employer description: every letter.
- [ ] 3.3 Set **Contact · Location** to *Send as typed* and **Experience ·
      Job title** to *Every letter and digit replaced*, then Save. The file
      has `"field_rules": {"contact": {"location": "keep"}, "experience":
      {"position_name": "text"}}`: only your changes.
- [ ] 3.4 Check online → Next: your real location appears as typed. Job
      titles are letter-replaced (same lengths and capitals). Everything
      else follows its default.
- [ ] 3.5 Set **Contact · Name** to *Send as typed*: the review shows your
      real name in the header **and** wherever it is repeated in bullets.
      The settings text warns about this.
- [ ] 3.6 Set Experience · Start to *Digits only*: the years change and the
      month names stay. Set it back.
- [ ] 3.7 **Restore defaults** + Save: `field_rules` is `{}` and the review
      is back to normal.
- [ ] 3.8 Edit the file by hand to add `"contact": {"name": "magic"}` and a
      made-up field, then reopen Settings: both are ignored and the defaults
      shown. The next Save drops them.

## 4. Choosing providers, then the review page: the anonymized copy

- [ ] 4.0a Check online: the first box is **Run all online checks (N
      provider(s) set up)**. The first time, it is ticked, and every provider
      below it is ticked and greyed out.
- [ ] 4.0b Untick it: the providers can be ticked one by one, and Next is
      disabled with none ticked. Tick it again: all are ticked; untick: your
      own picks come back.
- [ ] 4.0c Your choice is remembered: close the dialog and open Check online
      again (after Next once). "Run all" or your picks are as you left them.
      The config file has `"select_all": true / false`.

Check online → **Next: prepare the anonymized copy**. Use a real application.

**The PDF next to the fields**
- [ ] 4.1 Same template, sections, order and page count as your real resume.
      Line breaks are close (each word keeps its length; width is matched
      where possible).
- [ ] 4.2 Nothing readable is personal: name, phone, email, websites,
      employers, schools, cities.

**Names** (from name lists)
- [ ] 4.3 Your name becomes a real-looking name with the same word lengths
      ("Alex Example" → e.g. "Emil Mendoza"). First names stay first names,
      surnames surnames.
- [ ] 4.4 Particles stay: "de la", "van der", "bin". Hyphenated names stay
      hyphenated.

**Places** (real places)
- [ ] 4.5 "City, Country" becomes another real city and country of the same
      lengths ("Lisbon, Portugal" → e.g. "Dallas, Malawi"). A country code
      stays a code ("PT" → e.g. "BR").
- [ ] 4.6 Multi-word places: "New York" → e.g. "San Jose". "Mexico City,
      Mexico" keeps "City" and replaces both "Mexico"s with the same country.
- [ ] 4.7 "Remote", "Hybrid", "On-site", "Anywhere" and "Worldwide" stay as
      typed. In "Greater London Area", "Greater" and "Area" stay and "London"
      is replaced.
- [ ] 4.8 Known limit: "United Kingdom" / "United States" are replaced word
      by word (no real place has that shape). Note if it reads badly.

**Employers and schools** (sample company names)
- [ ] 4.9 Employers become sample names of the same lengths (Globex,
      Initech, Contoso…).
- [ ] 4.10 Generic words stay when there is another word: "University",
      "of", "Institute", "Labs", "Corp", "Inc", "GmbH", "SE". "University of
      Porto" → "University of Xxxxx".
- [ ] 4.11 Short all-caps acronyms (IBM, KU) are letter-replaced, still
      all-caps.

**Kept as typed**
- [ ] 4.12 Job titles, degrees, fields of study, skills.
- [ ] 4.13 Dates, exactly as typed, in every date format you use
      (year-only, "Sep 2018", "09/2018", "Present").

**Contact details**
- [ ] 4.14 Email: the same shape (lengths, dots) and a real TLD
      (`.com` / `.pt` …), not yours.
- [ ] 4.15 Phone: `+`, country code and separators kept, digits replaced.
- [ ] 4.16 Websites: `https://`, `www.` and platform hosts (linkedin.com,
      github.com) kept; your handle / domain replaced.

**Free text** (summary, bullets, project text). For 4.18–4.21, put in your
summary (in the sandbox) a name, a phone, a city or country, an email, a URL
and a handle, each **twice**; copy the same sentence into a bullet.
- [ ] 4.17 Your own name, employer, school and city are replaced where they
      repeat in any free text (summary **and** bullets), with the **same**
      stand-in as in their own field.
- [ ] 4.18 In the **summary**: every email, URL, phone number and @handle is
      replaced, each time by the same replacement, same length, capitals,
      digits and punctuation kept.
- [ ] 4.19 In the **summary**: other capitalized words (client names, people,
      a country) are **amber** suggestions at each mention, with an
      "Anonymize “…”" button under the field. They are sent as typed unless
      you click it.
- [ ] 4.20 In the **bullet**: only your own values typed as in their field are
      replaced; someone else's email / URL / phone / handle and names stay
      as typed and nothing is amber. Your own phone typed differently (e.g.
      with brackets) is a **red leak-scan hit** (§7), not sent silently.
- [ ] 4.21 Product, technology and skill names from your library are not
      suggested.

## 5. The review page: editing

- [ ] 5.1 Type in a field: the PDF regenerates and the field keeps your text.
- [ ] 5.2 **Reset** puts the field back to the anonymized text.
- [ ] 5.3 **Anonymize all** letter-replaces every word of that field (same
      lengths and capitals).
- [ ] 5.4 An amber suggestion's **Anonymize** button replaces that word
      everywhere. It is no longer suggested afterwards.
- [ ] 5.5 **Anonymize selection** is greyed out until text is selected.
- [ ] 5.6 Select part of a word ("riy" in "Priya") and press **Anonymize
      selection**: the whole word is replaced, in every field it appears in.
- [ ] 5.7 Select a phrase across words ("ACME Widgets"): both words are
      replaced everywhere the phrase appears.
- [ ] 5.8 In 5.6 / 5.7: the same length per word, capitals stay capitals
      ("ACME" → four capitals), lowercase stays lowercase, digits stay
      digits, spaces / hyphens / apostrophes kept. The same word always gets
      the same replacement, also in other fields.
- [ ] 5.9 Right-click a selection: the menu has **Anonymize "…"
      everywhere**, showing the whole words. It does the same as the button.
      Without a selection the entry is greyed out.
- [ ] 5.10 After an anonymize step, the PDF regenerates with the change.

## 6. Edge cases: a test application in the sandbox

Make a test application (or edit the library in the sandbox) with these.
Check each in the review.

- [ ] 6.1 Two first names + two surnames ("Maria Luísa Duarte Ferreira"):
      two first-name stand-ins, then two surname stand-ins, lengths kept.
- [ ] 6.2 One first name + two surnames ("José García López").
- [ ] 6.3 A multi-word surname with particles ("Ana de la Fuente"): "de la"
      stays.
- [ ] 6.4 A multi-word first name ("Mary Ann Smith").
- [ ] 6.5 A location that is only a city ("Leuven"): a city. Only a country
      ("Brazil"): a country. A local spelling ("Brasil"): never replaced by
      "Brazil".
- [ ] 6.6 A school whose name contains the city ("KU Leuven"): the city word
      gets the same stand-in as the location.
- [ ] 6.7 Year-only dates (2019 – 2021) and mixed date formats across jobs:
      all sent exactly as typed.
- [ ] 6.8 Accented names ("Luísa") get a stand-in of the same length. A name
      in a non-Latin script (e.g. Cyrillic or Greek) is replaced with letters
      of that same script.

## 7. Leak scan and the Send gate

- [ ] 7.1 Type your real surname into any field on the review page: the
      **Leak scan** lists it in red, and Send is disabled.
- [ ] 7.2 **Edit** jumps to the field. Fix it: the hit disappears.
- [ ] 7.3 Do it again, tick **Not private, send anyway**: the hit is
      acknowledged.
- [ ] 7.4 Send stays disabled until **I reviewed what will be sent** is
      ticked.
- [ ] 7.5 Any edit after ticking clears the tick **and** the
      acknowledgements.
- [ ] 7.6 The request shown names the host (`resume-parser.<region>.affinda.com`),
      shows the Authorization header masked, and a body hash. Eden AI shows
      "3 requests": 1. the upload (the PDF), 2. parse and 3. delete, both
      "built from the upload's response" with `<file_id from the upload's
      response>` in their JSON (View 'json'), all to `api.edenai.run`.
- [ ] 7.7 Press Send: **"Send?"** lists each host and its calls ("Eden AI
      (…) (api.edenai.run): 3 requests: upload…, parse it, delete the
      upload"). **No** sends nothing and returns to the review.

## 8. Sending to Affinda: a real network call, your approval

This sends the **anonymized** copy you reviewed to your Affinda account. For
the first send, consider a test application with made-up data.

- [ ] 8.1 Send → Yes: "Sending…", then **Online check results**.
- [ ] 8.2 The table lists what Affinda read next to your **real** values
      (✓ / ≈ / ✗): name, contact, each job's title / employer / dates,
      education, skills. No stand-in names appear anywhere in the results.
- [ ] 8.3 Findings below the table (if any) are about your real resume,
      with a "How to fix" hint.
- [ ] 8.4 Double-click a row, or press Show on a finding: the editor opens
      that field.
- [ ] 8.5 The editor button reads "Online: N issues" or "Online: passed".
      After you edit the resume it adds "(older version)".
- [ ] 8.6 **Check again** starts a new review with fresh stand-ins: names
      differ from last time.
- [ ] 8.7 The resume itself is unchanged: close the editor and reopen the
      application. Nothing from the anonymized copy is in it.
- [ ] 8.8 Without network (Wi-Fi off), Send gives an error result, not a
      hang or a retry.

## 8b. Sending to Eden AI: three real calls, your approval

Set up Eden AI (2.6). A real key is billed per parse (~$0.07 with Affinda as
the parser); a Sandbox key is free and answers with made-up data.

- [ ] 8b.1 Check online lists **Eden AI (<parser>)** next to Affinda; "Run all"
      counts both. Pick only Eden AI, Next, review, Send → Yes.
- [ ] 8b.2 Results: the same table as Affinda's, headed by the provider name;
      the findings say "Eden AI (<parser>) read …". Real values only.
- [ ] 8b.3 In the Eden AI app (app.edenai.run → Files, if shown), the upload
      is gone: the delete ran.
- [ ] 8b.4 A failed parse (e.g. no credit, or an unknown parser typed in the
      settings) shows an error result naming the HTTP status; the upload is
      still deleted.
- [ ] 8b.5 Both providers at once: two result boxes, each with its own table.

## 8c. Template editor: Check online… (the sample resume)

- [ ] 8c.1 Settings → Templates: with online checks enabled, the template
      editor's header has **Check online…** (before Revert); with them off,
      it has none.
- [ ] 8c.2 Switch the preview to *My library*, then Check online: the dialog
      says the **sample resume** (Alex Example) is sent, and the review's
      fields and PDF are the sample's, with **this template as edited**
      (change a heading first, unsaved: the review PDF shows it).
- [ ] 8c.3 Nothing is green (nothing anonymized) and the leak scan is clean.
- [ ] 8c.4 Type your own name into a heading label (Layout), then Check
      online → Check again → Next: a **red** leak-scan hit names your name;
      Send stays disabled until you fix or acknowledge it. Undo the label.
- [ ] 8c.5 Send → **"Send?"** says "The sample resume with this template".
      Results: about the sample; the button reads "Online: N issues" /
      "Online: passed", "(older version)" after a template edit, and back to
      "Check online…" when you open another template.

## 9. Nothing else changed

- [ ] 9.1 The ATS bar under the editor still works: pass / warn / fail,
      Details, Show.
- [ ] 9.2 **↓ Download PDF** is your real resume, not the anonymized one.
- [ ] 9.3 The template editor and its preview work as before.
- [ ] 9.4 With online checks off again (untick, Save), the button disappears.

## 10. Optional: the trial tool on the sandbox's settings

`tools/online_trial.py` sends the synthetic "Alex Example" sample only.

- [ ] 10.1 `uv run python tools/test_sandbox.py run tools/online_trial.py --provider affinda --dry-run`
      writes the request it would send and sends nothing.
- [ ] 10.2 The same with `--provider edenai --dry-run`: three calls listed.

## 11. Finish

```bash
uv run python tools/test_sandbox.py check     # real files: unchanged since setup
uv run python tools/test_sandbox.py cleanup   # type: delete
```

- [ ] 11.1 `check` says the real files are unchanged.
- [ ] 11.2 `cleanup` deletes `~/resumegen-test-sandbox` (the copy, its
      settings, any API key entered there) and keeps the backup.
- [ ] 11.3 Start the app normally (`uv run python main.py`): your real
      database, real settings, sync as before.
- [ ] 11.4 Delete the backup `<db>.test-backup-<time>` yourself when you no
      longer want it. It is read-only, so remove it with `rm -f`.

### Only if something went wrong: restore from the backup

The tool never writes your real files, so this should never be needed. If
the real database was damaged by something else:

1. Close ResumeGen.
2. `cp <db> <db>.broken` (keep the damaged one).
3. `cp <db>.test-backup-<time> <db> && chmod 600 <db>`
4. `rm -f <db>-wal <db>-shm` (they belong to the damaged file).
5. Start the app. If sync is on, its next push uploads the restored database.

---

## Notes

| Step | What happened |
|---|---|
| | |
