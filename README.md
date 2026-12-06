# ResumeGen

Tailor resumes for every job application from your master experience database.

## Overview
This application lets you maintain a single source of truth for all your work history, education, projects, skills, etc and use it to customize resumes for each job application.

- Maintain one source of truth for all your experiences, projects, education and more.
- Generate resumes based on a job posting's keywords and match it with your own experiences.
- Edit and fine-tune every detail with a real-time preview before exporting to PDF.


### Libraries
- PySide6 — UI
- SQLite — local database to keep all your personal data private in your own machine
- Typst (typst-py) — resume template and PDF rendering, fast enough to refresh the preview on every keystroke


## Requirements

- **Python 3.10+** (developed and tested on 3.12).
- **Python packages** (`requirements.txt`):
  - `PySide6` ≥ 6.7: the UI, including the QtPdf / QtPdfWidgets modules used for the preview.
  - `typst` (typst-py) ≥ 0.15.2, < 0.16: PDF rendering. It is pinned below 0.16 because minor releases can change Typst syntax.
- **SQLite 3.35+**: the `sqlite3` library your Python is linked against (check with `python -c "import sqlite3; print(sqlite3.sqlite_version)"`). Opening a pre-1.0 database runs a one-time conversion that drops columns, which older SQLite versions can't do.
- **Optional: fontconfig (`fc-match`)**: if the template's font isn't installed, the closest system match is used. Without it, Typst's fallback fonts are used.
- **Optional: sync server.** Cross-machine sync is off by default. The SpacetimeDB module in `server/` (Rust) has its own setup; see `server/README.md` and `DEPLOYMENT.md`.

## Install and run

```bash
# with uv (recommended)
uv venv && uv pip install -r requirements.txt
uv run python main.py

# or with pip
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Tests are plain scripts with no pytest needed; see `TESTING.md`, for example `uv run python tests/test_resume_doc.py`.
