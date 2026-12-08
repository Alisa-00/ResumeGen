"""
tools/test_sandbox.py
Run ResumeGen on a COPY of your working database, for manual testing,
without risking the real data. Nothing real is ever modified.

    uv run python tools/test_sandbox.py setup [--copy-online-config]
    uv run python tools/test_sandbox.py run                      # the app, on the copy
    uv run python tools/test_sandbox.py run tools/online_trial.py ...  # any script
    uv run python tools/test_sandbox.py check                    # paths + real files
    uv run python tools/test_sandbox.py cleanup                  # delete the sandbox

How it isolates the copy: the app finds every per-user file through the home
folder (Path.home()) or $XDG_CACHE_HOME:

    ~/.resume_orchestrator              which database file is "the" database
    ~/.resume_orchestrator_sync.json    sync settings (server, token)
    ~/.resumegen_ats_online.json        online checker settings, API keys
    ~/.cache/resumegen/                 template file cache

``run`` starts the app with HOME (and XDG_CACHE_HOME) pointing into the
sandbox, so all four resolve there: the database pointer names the copy,
sync is OFF (the copy can never be pushed over your real snapshot, and
nothing is pulled over it), and the online checker starts from no settings
unless you pass --copy-online-config. Before every run the app's own path
code is asked where it would read and write; any answer outside the sandbox
stops the run. User fonts are linked in, so PDFs render as they do normally.

``setup`` also makes a backup of the real database next to it
(<db>.test-backup-<time>, read-only, via SQLite's backup API, WAL included)
and records a SHA-256 of every real file; ``check`` and ``cleanup`` compare
against it. ``cleanup`` deletes only the sandbox folder (it must hold this
tool's manifest); the backup stays. Undoing everything = ``cleanup``: the
real files were never touched.

Linux / macOS. Standard library only; no network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import site
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOL = "resumegen-test-sandbox"
MANIFEST = "MANIFEST.json"
DB_POINTER = ".resume_orchestrator"
SYNC_CONFIG = ".resume_orchestrator_sync.json"
ONLINE_CONFIG = ".resumegen_ats_online.json"
DB_NAME = "resume_orchestrator.db"
# Real folders linked into the sandbox home (read-only use): user fonts, so the
# copy's PDFs use the same fonts as the real app.
FONT_LINKS = (".local/share/fonts", ".fonts", ".config/fontconfig", "Library/Fonts")
DEFAULT_DIR = Path.home() / "resumegen-test-sandbox"


class SandboxError(Exception):
    pass


# ── files ────────────────────────────────────────────────────────────────


def sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def real_db_path(home: Path, given: Path | None) -> Path:
    if given is not None:
        path = given.expanduser()
    else:
        pointer = home / DB_POINTER
        if not pointer.is_file() or not pointer.read_text().strip():
            raise SandboxError(f"{pointer} doesn't name a database: pass --db PATH")
        path = Path(pointer.read_text().strip()).expanduser()
    if not path.is_file():
        raise SandboxError(f"The database {path} doesn't exist")
    return path.resolve()


def real_files(home: Path, db: Path) -> dict[str, Path]:
    """The real files whose content setup records and check compares."""
    return {str(p): p for p in (db, Path(f"{db}-wal"), home / DB_POINTER,
                                home / SYNC_CONFIG, home / ONLINE_CONFIG)}


def open_read_only(path: Path) -> sqlite3.Connection:
    """Open a database without changing anything next to it. Without a -wal
    file everything is in the main file: ``immutable`` reads it as is and
    creates no -wal / -shm (a plain read-only open of a WAL database would).
    With one (the app is running, or didn't checkpoint), a read-only open
    that includes its content; the files exist already."""
    has_wal = Path(f"{path}-wal").exists()
    mode = "mode=ro" if has_wal else "mode=ro&immutable=1"
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?{mode}", uri=True)


def copy_db(src: Path, dst: Path) -> None:
    """A consistent copy (WAL content included); the source is only read."""
    source = open_read_only(src)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def db_summary(path: Path) -> dict:
    """integrity_check, user_version and the row count of every table."""
    conn = open_read_only(path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name")]
        counts = {t: conn.execute('SELECT COUNT(*) FROM "{}"'.format(t.replace('"', '""')))
                  .fetchone()[0] for t in tables}
    finally:
        conn.close()
    return {"integrity": integrity, "user_version": version, "rows": counts}


# ── setup ────────────────────────────────────────────────────────────────


def setup(sandbox: Path, home: Path, db_arg: Path | None, copy_online: bool) -> dict:
    sandbox = sandbox.expanduser().resolve()
    db = real_db_path(home, db_arg)
    if sandbox.exists():
        raise SandboxError(f"{sandbox} already exists: run cleanup first, or pass --dir")
    if db.is_relative_to(sandbox) or sandbox == home.resolve() or db.parent == sandbox:
        raise SandboxError("The sandbox must be a new folder, away from the real database")
    before = {name: sha256(p) for name, p in real_files(home, db).items()}

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = db.with_name(f"{db.name}.test-backup-{stamp}")
    copy_db(db, backup)
    os.chmod(backup, 0o400)

    sandbox_home, data = sandbox / "home", sandbox / "data"
    for folder in (sandbox, sandbox_home, data, sandbox / "cache"):
        folder.mkdir(mode=0o700, parents=folder is sandbox)
    copy = data / DB_NAME
    copy_db(db, copy)
    (sandbox_home / DB_POINTER).write_text(str(copy))
    sync = {"sync_enabled": False, "server_url": "", "module_name": "", "identity_token": ""}
    _write_private(sandbox_home / SYNC_CONFIG, json.dumps(sync, indent=2))
    if copy_online and (home / ONLINE_CONFIG).is_file():
        _write_private(sandbox_home / ONLINE_CONFIG, (home / ONLINE_CONFIG).read_text())
    for rel in FONT_LINKS:
        if (home / rel).exists():
            (sandbox_home / rel).parent.mkdir(parents=True, exist_ok=True)
            (sandbox_home / rel).symlink_to(home / rel)

    real, backup_summary, copy_summary = db_summary(db), db_summary(backup), db_summary(copy)
    for name, summary in (("backup", backup_summary), ("copy", copy_summary)):
        if summary != real or summary["integrity"] != "ok":
            raise SandboxError(f"The {name} doesn't match the real database: {summary}")
    manifest = {"tool": TOOL, "created": stamp, "real_home": str(home), "real_db": str(db),
                "backup": str(backup), "copy": str(copy), "real_files": before,
                "online_config_copied": copy_online and (home / ONLINE_CONFIG).is_file(),
                "db": real}
    _write_private(sandbox / MANIFEST, json.dumps(manifest, indent=2))
    if {name: sha256(p) for name, p in real_files(home, db).items()} != before:
        raise SandboxError("A real file changed during setup (was the app running?)")
    return manifest


def _write_private(path: Path, text: str) -> None:
    path.write_text(text)
    os.chmod(path, 0o600)


# ── run / check ──────────────────────────────────────────────────────────


def load_manifest(sandbox: Path) -> dict:
    path = sandbox.expanduser().resolve() / MANIFEST
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError):
        raise SandboxError(f"No sandbox at {sandbox} (run setup first)") from None
    if manifest.get("tool") != TOOL:
        raise SandboxError(f"{path} wasn't written by this tool")
    return manifest


def sandbox_env(sandbox: Path) -> dict[str, str]:
    sandbox = sandbox.expanduser().resolve()
    env = dict(os.environ)
    real_home = Path.home()
    env.update(HOME=str(sandbox / "home"), USERPROFILE=str(sandbox / "home"),
               XDG_CACHE_HOME=str(sandbox / "cache"), RESUMEGEN_TEST_SANDBOX=str(sandbox))
    if "XAUTHORITY" not in env and (real_home / ".Xauthority").is_file():
        env["XAUTHORITY"] = str(real_home / ".Xauthority")  # X11 display access
    env.update(python_paths())
    return env


def python_paths() -> dict[str, str]:
    """The installed packages this Python sees now, under the real HOME.
    Python finds per-user packages (pip install --user) through HOME; with
    HOME in the sandbox they'd vanish (e.g. "No module named 'typst'"). So
    the per-user package folder is named explicitly (PYTHONUSERBASE, which
    also runs its .pth files), and this process's module search path is
    passed on (PYTHONPATH). Only where code is found: no data, no settings."""
    here = Path(__file__).resolve().parent
    search = [str(REPO)] + [p for p in sys.path if p and Path(p).resolve() != here]
    out = {"PYTHONPATH": os.pathsep.join(dict.fromkeys(search))}
    if "PYTHONUSERBASE" not in os.environ and site.ENABLE_USER_SITE is not False:
        out["PYTHONUSERBASE"] = site.getuserbase()
    return out


# Asks the app's own code where it reads and writes, inside the sandbox env.
_PROBE = """
import json, main
from sync.config import CONFIG_PATH as SYNC, SyncConfig
from ats_online.config import CONFIG_PATH as ONLINE, OnlineConfig
from templates.files import _cache_root
print(json.dumps({"db": str(main.resolve_db_path().resolve()), "sync": str(SYNC),
                  "sync_ready": SyncConfig.load().is_ready(), "online": str(ONLINE),
                  "online_active": OnlineConfig.load().is_active(),
                  "cache": str(_cache_root())}))
"""


def verify_paths(sandbox: Path) -> dict:
    """The app's paths, as its own code resolves them in the sandbox env;
    raises if any of them is outside the sandbox or sync could run."""
    sandbox = sandbox.expanduser().resolve()
    manifest = load_manifest(sandbox)
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=REPO, env=sandbox_env(sandbox),
                         capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        hint = ""
        if "ModuleNotFoundError" in out.stderr:
            hint = (f"\nPython ({sys.executable}) can't find a package with HOME in the "
                    "sandbox. Does `uv run python main.py` work from this folder? "
                    f"Packages it was told about: PYTHONUSERBASE={python_paths().get('PYTHONUSERBASE')}")
        raise SandboxError(f"Path check failed:\n{out.stderr[-2000:]}{hint}")
    paths = json.loads(out.stdout.strip().splitlines()[-1])
    problems = [f"{key}: {paths[key]} is outside the sandbox"
                for key in ("db", "sync", "online", "cache")
                if not Path(paths[key]).resolve().is_relative_to(sandbox)]
    if Path(paths["db"]) != Path(manifest["copy"]):
        problems.append(f"db: {paths['db']} is not the copy {manifest['copy']}")
    if Path(paths["db"]) == Path(manifest["real_db"]):
        problems.append("db: the REAL database")
    if paths["sync_ready"]:
        problems.append("sync would run")
    if problems:
        raise SandboxError("Not safe to run:\n  " + "\n  ".join(problems))
    return paths


def compare_real(manifest: dict) -> list[str]:
    """Real files whose content differs from what setup recorded."""
    return [name for name, digest in manifest["real_files"].items()
            if sha256(Path(name)) != digest]


def run(sandbox: Path, args: list[str]) -> int:
    paths = verify_paths(sandbox)
    print(f"[sandbox] database: {paths['db']}")
    print(f"[sandbox] sync: off · online checks: {'on' if paths['online_active'] else 'off'}")
    command = [sys.executable, *(args or ["main.py"])]
    return subprocess.run(command, cwd=REPO, env=sandbox_env(sandbox)).returncode


def check(sandbox: Path) -> int:
    manifest = load_manifest(sandbox)
    paths = verify_paths(sandbox)
    print("Inside the sandbox (as the app resolves them):")
    for key in ("db", "sync", "online", "cache"):
        print(f"  {key:7} {paths[key]}")
    print(f"  sync ready: {paths['sync_ready']} · online checks on: {paths['online_active']}")
    copy = db_summary(Path(manifest["copy"]))
    print(f"Copy: integrity {copy['integrity']}, version {copy['user_version']}, "
          f"rows {sum(copy['rows'].values())} (real at setup: {sum(manifest['db']['rows'].values())})")
    backup = Path(manifest["backup"])
    print(f"Backup: {backup} ({'present' if backup.is_file() else 'MISSING'}, "
          f"integrity {db_summary(backup)['integrity'] if backup.is_file() else '-'})")
    changed = compare_real(manifest)
    if changed:
        print("Real files changed since setup (expected only if you used the REAL app "
              "or Settings outside the sandbox):")
        for name in changed:
            print(f"  {name}")
    else:
        print("Real files: unchanged since setup.")
    return 0


# ── cleanup ──────────────────────────────────────────────────────────────


def cleanup(sandbox: Path, yes: bool) -> int:
    sandbox = sandbox.expanduser().resolve()
    manifest = load_manifest(sandbox)
    if Path(manifest["real_db"]).is_relative_to(sandbox) or sandbox == Path(
            manifest["real_home"]).resolve():
        raise SandboxError("Refusing: the real data is inside this folder")
    changed = compare_real(manifest)
    print(f"Deletes {sandbox} (the copy, its settings{', API keys' if manifest.get('online_config_copied') else ''}).")
    print(f"Keeps the backup {manifest['backup']}.")
    print("Real files unchanged since setup." if not changed else
          f"Note: real files changed since setup: {', '.join(changed)}")
    if not yes and input("Type delete to continue: ").strip() != "delete":
        print("Nothing deleted.")
        return 1
    shutil.rmtree(sandbox)
    print("Sandbox deleted. The app (run normally) uses your real database as before.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR,
                        help=f"the sandbox folder (default {DEFAULT_DIR})")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup", help="back up the real database and make the sandbox")
    s.add_argument("--db", type=Path, help="the real database (default: from ~/.resume_orchestrator)")
    s.add_argument("--copy-online-config", action="store_true",
                   help="start with a copy of ~/.resumegen_ats_online.json (API keys)")
    sub.add_parser("run", help="run the app (or: run SCRIPT ARGS…, python -c …) on the copy; "
                              "everything after run goes to python, default main.py")
    sub.add_parser("check", help="show the sandbox paths and compare the real files")
    c = sub.add_parser("cleanup", help="delete the sandbox (the backup stays)")
    c.add_argument("--yes", action="store_true", help="don't ask")
    argv = list(sys.argv[1:] if argv is None else argv)
    passed: list[str] = []
    if "run" in argv:  # everything after "run" goes to python as is (--dir comes before)
        at = argv.index("run")
        argv, passed = argv[:at + 1], [a for a in argv[at + 1:]]
        if passed[:1] == ["--"]:
            passed = passed[1:]
    args = parser.parse_args(argv)
    try:
        if args.command == "setup":
            m = setup(args.dir, Path.home(), args.db, args.copy_online_config)
            print(f"Backup:  {m['backup']}\nCopy:    {m['copy']}\n"
                  f"Rows:    {sum(m['db']['rows'].values())} in {len(m['db']['rows'])} tables, "
                  f"version {m['db']['user_version']}\nNow: uv run python tools/test_sandbox.py run")
            return check(args.dir)
        if args.command == "run":
            return run(args.dir, passed)
        if args.command == "check":
            return check(args.dir)
        return cleanup(args.dir, args.yes)
    except SandboxError as e:
        print(f"[sandbox] {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
