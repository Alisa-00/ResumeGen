# Trying Affinda and Eden AI with the sample resume

This is how to run the first real calls to the two built-in providers.
`tools/online_trial.py` sends **only the synthetic sample resume**
(`resume/sample.py`, "Alex Example"). It has no option to send anything else.
It saves what it sent and the raw responses, so the code that reads the
responses can be written against real data.

What goes where:

| Provider | Calls per sample (all to its own host) | Retention |
|---|---|---|
| Affinda (Resume Parser) | 1: `POST https://resume-parser.<region>/v1/resumes/parse` (multipart: only the PDF) | No document id comes back (retention accepted as is) |
| Eden AI | 3: `POST /v3/upload` (the PDF, `expires_in_days=1`) → `POST /v3/universal-ai` (`ocr/resume_parser/<parser>`) → `POST /v3/upload/delete` | The upload is deleted by the third call (it runs even if parsing failed), and it would expire after 1 day anyway |

Nothing is sent until you type `send` for that provider. API keys are never
printed and never written to the output folder.

## 1. Accounts

### Eden AI (start here: free sandbox key)

1. Sign up at <https://app.edenai.run/>.
2. Go to **API Keys**, create a key and choose the **Sandbox** type. A sandbox
   key is free: Eden AI answers with mock data in the real response format,
   and no parser is called. This tests the whole flow at no cost.
3. For real results later, create a normal (production) key. It needs
   credits: Affinda through Eden AI is about $0.07 per parse.

### Affinda

1. Sign up at <https://app.affinda.com/auth/register>. The free trial allows
   200 documents in 30 days. Note which app address you end up on:
   `app.affinda.com` (AU / Global), `app.us1.affinda.com` (US) or
   `app.eu1.affinda.com` (EU). This is your **region**: a key only works on its
   own instance.
2. Get a **Resume Parser** API key. Nothing else is needed: no workspace,
   no document type.

## 2. Enter them in ResumeGen

**Settings → Online checker**:

1. In the **Affinda** section, tick *Use Affinda*, then fill in the region
   and API key.
2. In the **Eden AI** section, tick *Use Eden AI*, then fill in the API key
   and pick the parser (default: Affinda).
3. Press **Save Online Checker Settings**.

The values are saved to `~/.resumegen_ats_online.json` (readable by you
only). They are not in the database, so they are never synced. "Enable online
ATS checks" doesn't need to be on for the trial. With it on, a ready Affinda
or Eden AI account is also offered by "Check online…" in the resume editor (an
anonymized copy you review first) and the template editor (the sample).

## 3. Run the trial

From the repository folder:

```bash
# see exactly what would be sent; sends nothing
uv run python tools/online_trial.py --provider edenai --dry-run

# Eden AI with the sandbox key: free
uv run python tools/online_trial.py --provider edenai

# Affinda: the sample as is, and an anonymized copy
uv run python tools/online_trial.py --provider affinda --variant both

# both providers in one run
uv run python tools/online_trial.py --provider affinda --provider edenai --variant both
```

Each run creates `online-trial-<date>-<time>/` in the current folder
(`--out DIR` to choose another). Open `sample-plain.pdf` /
`sample-anonymized.pdf` before typing `send`: they are the files that go out.
The folder then holds:

- `sample-<variant>.pdf` / `.txt`: what was sent, and its extracted text.
- `<provider>-<variant>-<step>-response.json`: each raw response.
- `trial-log.json`: each call with its URL, status, time, response headers,
  the request's non-secret headers (the key shows as `•••••• (hidden)`) and
  body hash.

Then tell me the folder's path. It contains only synthetic data and no keys,
and I'll read it to write the response reading for each provider.

### If something fails

| What you see | Likely cause |
|---|---|
| `not set up in Settings → Online checker (…)` | the provider isn't ticked, or a required field is empty |
| HTTP 401 / 403 from Affinda | wrong region for the key, or a wrong or expired key |
| HTTP 401 from Eden AI | wrong key |
| HTTP 402 / 403 from Eden AI with a production key | no credits left |
| `The request failed: timed out` | the parser took over 120 s; try again later |
| `redirected to …; not followed` | the host is wrong; check the region |

Revoke the keys when you no longer need them.

## 4. Automated tests (no network, no accounts)

These use loopback test servers only:

```bash
uv run python tests/test_ats_online.py     # accounts, request builders, trial tool (loopback)
uv run python tests/test_ats_online_ui.py  # settings tabs and account fields, review / send
uv run python tests/test_anonymize.py
uv run python tests/test_ats.py            # offline rule: no network imports
uv run python tests/test_matrix_ui.py --quiet
```
