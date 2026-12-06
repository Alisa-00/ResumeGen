# Manual verification of 1.0 (resume documents) on a copy of real data

Opening a pre-1.0 database with this branch converts it in place to 1.0, and older
versions of the app can't open the result. Never point this branch at your real
database or at your real sync config.

## Where the real data lives

| What | Where | Risk |
|---|---|---|
| DB path | `~/.resume_orchestrator`, a text file containing the path | the app converts whatever database this path points to |
| Database | that path (plus `-wal` / `-shm` files next to it) | the 1.0 conversion is one-way |
| Sync config | `~/.resume_orchestrator_sync.json` | if it is present, the app pulls on start and **pushes on close** |
| SpacetimeDB snapshots | the server | a pushed 1.0 snapshot becomes the newest one, and 0.x machines refuse to pull it |
| PDF output folder | `app_settings.pdf_output_folder`, a setting stored in the database | Download writes into it and can overwrite existing PDFs |

The app finds all of these through `$HOME`. If you run it with a throwaway `HOME`,
it can't see your config, sync settings or server credentials.

## 1. Make an isolated copy

Close the app on this machine first.

```bash
REAL_DB="$(cat ~/.resume_orchestrator)"
T=/tmp/rg-verify                      # NOT inside Dropbox/iCloud/any synced folder
mkdir -p "$T/home" "$T/pdf"

# consistent copy (includes WAL contents); don't use plain cp on a live DB
sqlite3 "$REAL_DB" ".backup '$T/resume.db'"

# the copy's PDF output folder goes to scratch, so Download can't overwrite real PDFs
sqlite3 "$T/resume.db" "UPDATE app_settings SET pdf_output_folder='$T/pdf'"

# point the throwaway HOME at the copy; no sync config in it means sync stays off
echo "$T/resume.db" > "$T/home/.resume_orchestrator"
```

Check before going on:

- `ls -a "$T/home"` shows only `.resume_orchestrator`. Do **not** copy
  `.resume_orchestrator_sync.json` into it.
- `sqlite3 "$T/resume.db" "PRAGMA user_version"` prints `1`, which means 0.1.

## 2. Run the branch against the copy

```bash
cd <this worktree>
# HOME is swapped for this one command only; UV_CACHE_DIR keeps uv on its usual cache
REAL_HOME="$HOME"
HOME="$T/home" UV_CACHE_DIR="$REAL_HOME/.cache/uv" uv run python main.py
```

When it starts, the terminal prints
`[MIGRATE] converted applications to resume documents (backup: resume.db.pre-1.0-…)`.
Settings → Sync should show sync as **off** and the app version as **1.0**. If sync
shows as on, close the app immediately (it pushes on close only when sync is
configured) and recheck step 1.

Fonts installed only for your user (`~/.local/share/fonts`) aren't visible under
the throwaway `HOME`, so PDFs may use a fallback font. That doesn't affect these
checks.

## 3. Checks

1. Every existing application opens and its preview looks as it did before.
2. Create a new application, reopen an existing one, and clone one.
3. Applications view:
   - drag a card to another status;
   - edit company, position and URL in the details panel;
   - add, edit and delete a referral;
   - delete an application.
4. Download PDF. The file lands in `$T/pdf` and the details panel shows its path.
5. Edit a bullet. ↺ and ⤴ appear.
   - ↺ restores the text.
   - ⤴ updates the Experience view and a *new* application, but not other
     existing applications.
6. Refresh from library:
   - Add a bullet in the Experience view, then press **↻ Refresh from library** in
     an open resume. The new bullet is offered under "+ Add bullet point" but is
     not added to the resume.
   - Change, in the library, the text of a bullet you edited in that resume, then
     Refresh again. The dialog lists that bullet, and both "Keep mine" and "Use
     library version" behave as labelled.
7. Edit each section once (contact, summary, experience, education, projects,
   languages, keywords) and reorder or disable sections. Close the app, reopen it:
   everything you changed is still there.
8. Close the app and start it again. It must not print a second `[MIGRATE]` line,
   and there must be only one `resume.db.pre-1.0-*` file in `$T`.

Record the results in `TESTING.md` §8.

## 4. Afterwards

```bash
rm -rf /tmp/rg-verify
```

Your real database, `~/.resume_orchestrator*` and the server were never touched.
Make sure of these until 1.0 is released to **every** machine:

- **Don't run this branch with your real `HOME`.**
- **Don't press "Sync now".**
- **Don't run `prune_snapshots` on the server.** It deletes the older snapshots,
  which are the only ones 0.x clients can still pull.
