"""
tests/test_test_sandbox.py
tools/test_sandbox.py on a fake "real" home: the backup and the copy match the
real database, the app's own path code resolves into the sandbox, sync is off,
the real files are never changed (even when the app writes to its database),
unsafe states are refused, and cleanup deletes only the sandbox.

    uv run python tests/test_test_sandbox.py
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tools import test_sandbox as S  # noqa: E402
from tools.perf_fixtures import build_fixture  # noqa: E402


def fake_real_home(tmp: Path) -> tuple[Path, Path]:
    """A home with a database, sync ON (pointing at a server) and online checks ON."""
    home = tmp / "realhome"
    (home / "Dropbox").mkdir(parents=True)
    db = home / "Dropbox" / S.DB_NAME
    build_fixture(db, "typical")
    (home / S.DB_POINTER).write_text(str(db))
    (home / S.SYNC_CONFIG).write_text(json.dumps({
        "sync_enabled": True, "server_url": "https://sync.invalid", "module_name": "m",
        "identity_token": "real-token"}))
    (home / S.ONLINE_CONFIG).write_text(json.dumps({
        "enabled": True, "accounts": {"affinda": {"enabled": True, "region": "api.eu1.affinda.com",
                                                  "api_key": "aff-secret-0123456789"}}}))
    return home, db


def expect(exc: type[BaseException], fn, *args):
    try:
        fn(*args)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} didn't raise {exc.__name__}")


# Writes into whatever database the app would open: must be the copy.
WRITE_TO_APP_DB = """
import sqlite3, main
path = main.resolve_db_path()
conn = sqlite3.connect(path)
conn.execute("CREATE TABLE sandbox_probe (x)")
conn.commit()
print(path)
"""


def test_setup_run_check_cleanup() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        home, db = fake_real_home(tmp)
        before = {p: S.sha256(p) for p in home.rglob("*") if p.is_file()}
        sandbox = tmp / "sandbox"
        m = S.setup(sandbox, home, None, copy_online=False)
        backup, copy = Path(m["backup"]), Path(m["copy"])
        assert backup.parent == db.parent and stat.S_IMODE(backup.stat().st_mode) == 0o400
        assert copy.is_relative_to(sandbox) and S.db_summary(copy) == S.db_summary(db)
        assert sum(m["db"]["rows"].values()) > 0 and m["db"]["integrity"] == "ok"
        assert stat.S_IMODE(sandbox.stat().st_mode) == 0o700

        paths = S.verify_paths(sandbox)
        assert Path(paths["db"]) == copy and not paths["sync_ready"]
        assert not paths["online_active"], "online settings not copied: off"
        for key in ("sync", "online", "cache"):
            assert Path(paths[key]).is_relative_to(sandbox), key

        assert S.run(sandbox, ["-c", WRITE_TO_APP_DB]) == 0
        assert "sandbox_probe" in S.db_summary(copy)["rows"]
        assert "sandbox_probe" not in S.db_summary(db)["rows"], "the real database untouched"
        assert S.compare_real(m) == [] and S.check(sandbox) == 0

        expect(S.SandboxError, S.setup, sandbox, home, None, False)  # exists
        (sandbox / "home" / S.DB_POINTER).write_text(str(db))  # tampered: the real DB
        assert "REAL" in str(expect(S.SandboxError, S.verify_paths, sandbox))
        expect(S.SandboxError, S.run, sandbox, ["-c", WRITE_TO_APP_DB])

        assert S.cleanup(sandbox, yes=True) == 0 and not sandbox.exists()
        assert backup.is_file(), "the backup stays"
        after = {p: S.sha256(p) for p in home.rglob("*") if p.is_file() and p != backup}
        assert after == before, "no real file changed"


def test_copied_online_config_and_refusals() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        home, db = fake_real_home(tmp)
        sandbox = tmp / "sb"
        S.setup(sandbox, home, None, copy_online=True)
        copied = sandbox / "home" / S.ONLINE_CONFIG
        assert stat.S_IMODE(copied.stat().st_mode) == 0o600
        paths = S.verify_paths(sandbox)
        assert paths["online_active"] and not paths["sync_ready"]
        sync = json.loads((sandbox / "home" / S.SYNC_CONFIG).read_text())
        assert sync["identity_token"] == "" and not sync["sync_enabled"], "no real token"

        other = tmp / "not-a-sandbox"
        other.mkdir()
        expect(S.SandboxError, S.cleanup, other, True)
        (other / S.MANIFEST).write_text('{"tool": "something else"}')
        expect(S.SandboxError, S.cleanup, other, True)
        assert other.exists()
        expect(S.SandboxError, S.setup, tmp / "x", home, tmp / "missing.db", False)
        (home / S.DB_POINTER).write_text("")
        expect(S.SandboxError, S.setup, tmp / "y", home, None, False)
        assert S.cleanup(sandbox, yes=True) == 0


def test_wal_content_copied_and_wal_left_alone() -> None:
    """The app is open: recent changes are only in the -wal file. The copy has
    them; the real -wal is not changed; no file is created next to the DB."""
    import sqlite3
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        home, db = fake_real_home(tmp)
        app = sqlite3.connect(db)
        app.execute("PRAGMA wal_autocheckpoint=0")
        app.execute("CREATE TABLE only_in_wal (x)")
        app.execute("INSERT INTO only_in_wal VALUES (1)")
        app.commit()
        wal = Path(f"{db}-wal")
        assert wal.stat().st_size > 0
        files = sorted(p.name for p in db.parent.iterdir())
        wal_hash = S.sha256(wal)
        m = S.setup(tmp / "sb", home, None, copy_online=False)
        assert S.db_summary(Path(m["copy"]))["rows"]["only_in_wal"] == 1
        assert S.db_summary(Path(m["backup"]))["rows"]["only_in_wal"] == 1
        assert S.sha256(wal) == wal_hash
        assert sorted(p.name for p in db.parent.iterdir() if ".test-backup-" not in p.name) \
            == files
        app.close()


def test_packages_found_through_home_stay_visible() -> None:
    """A package installed per user (found through HOME, like pip --user) is
    still importable by the app in the sandbox, where HOME is elsewhere."""
    import site
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        home, _db = fake_real_home(tmp)
        mods = tmp / "realhome-site-packages"
        mods.mkdir()
        (mods / "only_in_real_home.py").write_text("VALUE = 42\n")
        sys.path.append(str(mods))
        try:
            S.setup(tmp / "sb", home, None, copy_online=False)
            code = "import only_in_real_home as m, os; assert m.VALUE == 42; print(os.environ['HOME'])"
            assert S.run(tmp / "sb", ["-c", code]) == 0
            env = S.sandbox_env(tmp / "sb")
            assert env["HOME"] != str(Path.home())
            if site.ENABLE_USER_SITE is not False and "PYTHONUSERBASE" not in os.environ:
                assert env["PYTHONUSERBASE"] == site.getuserbase(), "the real per-user folder"
        finally:
            sys.path.remove(str(mods))


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as e:  # noqa: BLE001 - report any failure as FAIL
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL {test.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
