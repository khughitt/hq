"""Native registry paths, protected database reads and checkpoint overlap."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from harness_evidence import sqlite_store


def subject():
    assert importlib.util.find_spec("harness_evidence.crush_store") is not None, "Crush store reader is missing"
    from harness_evidence import crush_store
    return crush_store


def make_db(path, count=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.executescript("""
        CREATE TABLE sessions(id TEXT PRIMARY KEY, parent_session_id TEXT, title TEXT,
                              message_count INTEGER, created_at INTEGER, updated_at INTEGER);
        CREATE TABLE messages(id TEXT, session_id TEXT, role TEXT, parts TEXT,
                              is_summary_message INTEGER, created_at INTEGER);
        CREATE TABLE generation(n INTEGER PRIMARY KEY, value INTEGER, padding BLOB);
        INSERT INTO sessions VALUES ('s', NULL, 'A session', 1, 10, 11);
        INSERT INTO messages VALUES ('m', 's', 'user', '[{"type":"text","data":{"text":"hello"}}]', 0, 10);
    """)
    db.executemany("INSERT INTO generation VALUES (?, 1, zeroblob(5000))", [(n,) for n in range(count)])
    db.commit()
    return db


def inventory(directory):
    return {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in directory.iterdir()}


def write_registry(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"projects": [
        {"path": str(project), "data_dir": str(data_dir), "last_accessed": "fixture"}
        for project, data_dir in entries
    ]}))


def test_discover_prefers_overrides_and_dedupes_project_alias(tmp_path):
    read = subject()
    root = tmp_path / "xdg"
    registry = root / "crush" / "projects.json"
    assert read.registry_dir(tmp_path, {}) == tmp_path / ".local/share/crush"
    assert read.registry_dir(tmp_path, {"XDG_DATA_HOME": str(root)}) == registry.parent
    assert read.registry_dir(tmp_path, {"XDG_DATA_HOME": str(root), "CRUSH_GLOBAL_DATA": str(tmp_path)}) == tmp_path
    project = tmp_path / "project"
    database = project / ".crush/crush.db"
    with closing(make_db(database)):
        pass
    alias = tmp_path / "alias"
    alias.symlink_to(project, target_is_directory=True)
    dead = tmp_path / "moved"
    write_registry(registry, [(alias, ".crush"), (project, database.parent), (dead, ".crush")])
    found = read.discover(registry)
    assert found.present
    present, missing = [s for s in found.stores if s.identity], [s for s in found.stores if not s.identity]
    assert [(s.database, s.cwd) for s in present] == [(database, project)]
    assert {r.workspace for r in present[0].registrations} == {alias, project}
    assert [s.database for s in missing] == [dead / ".crush/crush.db"]


def test_shared_custom_db_has_no_unambiguous_workspace(tmp_path):
    read = subject()
    database = tmp_path / "custom ?#%" / "crush.db"
    with closing(make_db(database)):
        pass
    registry = tmp_path / "projects.json"
    write_registry(registry, [(tmp_path / "a", database.parent), (tmp_path / "b", database.parent)])
    store, = read.discover(registry).stores
    assert store.database == database and store.cwd is None


def test_missing_registry_is_distinct_from_invalid_store(tmp_path):
    read = subject()
    registry = tmp_path / "projects.json"
    assert not read.discover(registry).present
    registry.write_text('{"projects":[{"path":4,"data_dir":".crush"}]}')
    with pytest.raises(sqlite_store.SQLiteStoreError, match="projects.json"):
        read.discover(registry)
    (tmp_path / ".crush/crush.db").mkdir(parents=True)
    write_registry(registry, [(tmp_path, ".crush")])
    with pytest.raises(sqlite_store.SQLiteStoreError, match="regular"):
        read.discover(registry)


def namespace(read, monkeypatch, tmp_path, setup=""):
    """Run real worker code; use the mounted boundary for candidate qualification."""
    real = sqlite_store._worker_command
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    calls = []

    def command(scratch_fd, mounts=()):
        scratch = Path(os.readlink(f"/proc/self/fd/{scratch_fd}"))
        if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") == "1":
            argv = real(scratch_fd, mounts)
        else:
            for source, target in mounts:
                os.link(source, scratch / target)
            argv = sqlite_store._python_command()
        marker = argv.index("-c") + 1
        if setup:
            argv[marker] = argv[marker].replace("entry()", setup + "\nentry()")
        calls.append(scratch)
        return argv

    monkeypatch.setattr(sqlite_store, "_worker_command", command)
    return calls


def test_cold_and_hot_metadata_share_one_worker_without_mutating_stores(tmp_path, monkeypatch):
    read = subject()
    calls = namespace(read, monkeypatch, tmp_path)
    cold = tmp_path / "cold ?#%" / "crush.db"
    hot = tmp_path / "hot" / "crush.db"
    with closing(make_db(cold)):
        pass
    with closing(make_db(hot)) as writer:
        writer.execute("UPDATE sessions SET title='Hot WAL title'")
        writer.commit()
        before = [inventory(path.parent) for path in (cold, hot)]
        assert read.sessions(()) == {} and calls == []
        rows = read.sessions((cold, hot))
        assert [rows[db][0].title for db in (cold, hot)] == ["A session", "Hot WAL title"]
        assert len(calls) == 1
        assert len(read.read_sessions(hot)[0].messages) == 1
        assert read.sessions((hot,), session_id="missing")[hot] == ()
        assert inventory(cold.parent) == before[0]
        assert not list(cold.parent.glob("*-*"))
        if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") == "1":
            assert inventory(hot.parent) == before[1]


def test_failed_namespace_does_not_open_native_sqlite(tmp_path, monkeypatch):
    read = subject()
    db = tmp_path / "native/crush.db"
    with closing(make_db(db)):
        pass
    before = inventory(db.parent)
    monkeypatch.setattr(sqlite_store, "_worker_command", lambda *_: ["/usr/bin/false"])
    with pytest.raises(sqlite_store.SQLiteStoreError, match="worker"):
        read.sessions((db,))
    assert inventory(db.parent) == before


def test_unavailable_lease_does_not_leave_partial_artifact(tmp_path, monkeypatch):
    read = subject()
    namespace(read, monkeypatch, tmp_path, """
import errno
from harness_evidence import _sqlite_reader as worker
def occupied(*args):
    raise BlockingIOError(errno.EAGAIN, 'writer owns store')
worker._lease = occupied
""")
    db = tmp_path / "native/crush.db"
    with closing(make_db(db)):
        pass
    before = inventory(db.parent)
    dest = tmp_path / "result.db"
    with pytest.raises(sqlite_store.SQLiteStoreError, match="lease|writer"):
        read.backup(db, dest)
    assert not dest.exists() and inventory(db.parent) == before


def test_checkpoint_overlaps_protected_backup(tmp_path, monkeypatch):
    read = subject()
    calls = namespace(read, monkeypatch, tmp_path, """
from pathlib import Path
from harness_evidence import _sqlite_reader as worker
import time
original = worker._check_backup
def pause(deadline, status, remaining, total):
    original(deadline, status, remaining, total)
    if remaining and not Path('held').exists():
        Path('held').touch()
        while not Path('continue').is_file():
            if time.monotonic() >= deadline:
                raise TimeoutError('overlap fixture stalled')
            time.sleep(0.005)
worker._check_backup = pause
""")
    source = tmp_path / "native/crush.db"
    output = tmp_path / "result.db"
    n = 400
    with closing(make_db(source, n)) as writer:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("UPDATE generation SET value=2")
        writer.commit()
        writer.execute("PRAGMA busy_timeout=0")
        with ThreadPoolExecutor(max_workers=1) as executor:
            reading = executor.submit(read.backup, source, output)
            stop = time.monotonic() + 8
            while not (calls and (calls[0] / "held").exists()):
                if reading.done():
                    reading.result()
                    pytest.fail("backup completed before the checkpoint fixture could enter")
                assert time.monotonic() < stop, "backup never reached the overlap barrier"
                time.sleep(0.005)
            try:
                writer.execute("UPDATE generation SET value=3")
                writer.commit()
                checkpoint = writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                assert checkpoint[0] in (0, 1) and not reading.done()
                print(f"Checkpoint during protected backup: {checkpoint}")
                writer.execute("UPDATE generation SET value=4")  # Uncommitted.
            finally:
                (calls[0] / "continue").touch()
            try:
                reading.result(timeout=10)
            except sqlite_store.SQLiteStoreError as error:
                assert error.reason in ("busy", "changed") and not output.exists()
                return
        with closing(sqlite3.connect(output)) as saved:
            assert saved.execute("SELECT n, value FROM generation ORDER BY n").fetchall() == [(i, 2) for i in range(n)]
            assert saved.execute("PRAGMA integrity_check").fetchone() == ("ok",)


@pytest.mark.parametrize("change", ["lease break", "sidecar arrival", "replacement"])
def test_cold_stage_refuses_changes_under_lease(tmp_path, monkeypatch, change):
    read = subject()
    calls = namespace(read, monkeypatch, tmp_path, """
from pathlib import Path
from harness_evidence import _sqlite_reader as worker
import time
acquire = worker._lease
def pause(handle):
    acquire(handle)
    Path('held').touch()
    stop = time.monotonic() + 3
    while not Path('continue').is_file():
        if time.monotonic() >= stop:
            raise TimeoutError('staging fixture stalled')
        time.sleep(0.005)
worker._lease = pause
""")
    source = tmp_path / "native/crush.db"
    output = tmp_path / "result.db"
    with closing(make_db(source)):
        pass
    before = inventory(source.parent)
    with ThreadPoolExecutor(max_workers=1) as executor:
        reading = executor.submit(read.backup, source, output)
        stop = time.monotonic() + 3
        while not (calls and (calls[0] / "held").exists()):
            if reading.done():
                reading.result()
                pytest.fail("staging completed without the lease barrier")
            assert time.monotonic() < stop, "staging never took the lease"
            time.sleep(0.005)
        try:
            if change == "lease break":
                with pytest.raises(BlockingIOError):
                    os.close(os.open(source, os.O_WRONLY | os.O_NONBLOCK))
            elif change == "sidecar arrival":
                source.with_name("crush.db-wal").touch()
            else:
                source.rename(tmp_path / "replaced.db")
                source.write_bytes(b"replacement")
            changed_by_fixture = inventory(source.parent)
        finally:
            (calls[0] / "continue").touch()
        with pytest.raises(sqlite_store.SQLiteStoreError, match="lease|store"):
            reading.result(timeout=5)
    assert not output.exists()
    assert inventory(source.parent) == changed_by_fixture
    if change == "lease break":
        assert changed_by_fixture == before


def test_hot_backup_requires_success_and_keeps_native_files(tmp_path, monkeypatch):
    read = subject()
    namespace(read, monkeypatch, tmp_path)
    source = tmp_path / "native/crush.db"
    registry = source.parent / "projects.json"
    dest = tmp_path / "result.db"
    with closing(make_db(source)) as writer:
        write_registry(registry, [(tmp_path, source.parent)])
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("UPDATE generation SET value=2")
        writer.commit()
        writer.execute("UPDATE generation SET value=3")
        before = inventory(source.parent)
        read.backup(source, dest)
        with closing(sqlite3.connect(dest)) as copied:
            assert copied.execute("SELECT n,value FROM generation ORDER BY n").fetchall() == [(0, 2), (1, 2), (2, 2)]
        if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") == "1":
            assert inventory(source.parent) == before


def test_backup_refuses_valid_non_crush_sqlite(tmp_path, monkeypatch):
    read = subject()
    namespace(read, monkeypatch, tmp_path)
    source = tmp_path / "native/crush.db"
    source.parent.mkdir()
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE unrelated (id TEXT)")
    dest = tmp_path / "result.db"
    with pytest.raises(sqlite_store.SQLiteStoreError, match="sessions|schema"):
        read.backup(source, dest)
    assert not dest.exists()


def test_backup_refuses_redirected_destination(tmp_path, monkeypatch):
    read = subject()
    calls = namespace(read, monkeypatch, tmp_path)
    real = sqlite_store._worker_command
    alias = tmp_path / "archive"
    target = tmp_path / "admitted"
    target.mkdir()
    alias.symlink_to(target, target_is_directory=True)
    source = tmp_path / "native/crush.db"
    with closing(make_db(source)):
        pass
    before = inventory(source.parent)

    def redirect(scratch, *mounts):
        cmd = real(scratch, *mounts)
        alias.unlink()
        alias.symlink_to(source.parent, target_is_directory=True)
        return cmd

    monkeypatch.setattr(sqlite_store, "_worker_command", redirect)
    with pytest.raises(sqlite_store.SQLiteStoreError, match="destination"):
        read.backup(source, alias / "result.db")
    assert len(calls) == 1 and inventory(source.parent) == before
    assert not (target / "result.db").exists()


def wait_for_marker(future, calls, marker):
    limit = time.monotonic() + 5
    while not (calls and (calls[0] / marker).exists()):
        if future.done():
            future.result()
            pytest.fail(f"worker finished before {marker}")
        assert time.monotonic() < limit, f"worker did not reach {marker}"
        time.sleep(0.005)


@pytest.mark.parametrize("change", ["directory swap", "wal removal"])
def test_hot_inputs_cannot_switch_during_sqlite_open(tmp_path, monkeypatch, change):
    read = subject()
    calls = namespace(read, monkeypatch, tmp_path, """
from pathlib import Path
import sqlite3
import time
def wait(marker):
    deadline = time.monotonic() + 4
    while not Path(marker).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(marker)
        time.sleep(0.005)
connect = sqlite3.connect
def pause(*args, **kwargs):
    Path('held').touch()
    wait('swapped')
    db = connect(*args, **kwargs)
    db.execute('BEGIN')
    db.execute('SELECT 1 FROM sessions LIMIT 1').fetchone()
    db.execute('COMMIT')
    Path('sqlite-open').touch()
    if Path('expect-restore').exists():
        wait('restored')
    return db
sqlite3.connect = pause
""")
    native = tmp_path / "native"
    database = native / "crush.db"
    alternate = tmp_path / "alternate"
    original = tmp_path / "original"
    with closing(make_db(database)), closing(make_db(alternate / "crush.db")) as writer:
        writer.execute("UPDATE sessions SET title='different session store'")
        writer.commit()
        with ThreadPoolExecutor(max_workers=1) as executor:
            reading = executor.submit(read.sessions, (database,))
            wait_for_marker(reading, calls, "held")
            markers = calls[0]
            if change == "directory swap":
                (markers / "expect-restore").touch()
                native.rename(original)
                alternate.rename(native)
                (markers / "swapped").touch()
                try:
                    wait_for_marker(reading, calls, "sqlite-open")
                finally:
                    native.rename(alternate)
                    original.rename(native)
                    (markers / "restored").touch()
                assert reading.result(timeout=5)[database][0].title == "A session"
            else:
                wal = database.with_name("crush.db-wal")
                lost = tmp_path / "removed.wal"
                wal.rename(lost)
                (markers / "swapped").touch()
                try:
                    with pytest.raises(sqlite_store.SQLiteStoreError):
                        reading.result(timeout=5)
                finally:
                    lost.rename(wal)


def test_production_worker_uses_readonly_root_and_private_scratch(tmp_path, monkeypatch):
    read = subject()
    monkeypatch.setattr(sqlite_store.shutil, "which", lambda _: "/usr/bin/bwrap")
    source = tmp_path / "native/crush.db-wal"
    view = Path("0/crush.db-wal")
    with sqlite_store.directory(tmp_path) as fd:
        args = sqlite_store._worker_command(fd, ((source, view),))
        bindings = [args[i + 1:i+3] for i, token in enumerate(args) if token == "--bind-fd"]
        assert bindings == [[str(fd), "/dev/hq-sqlite"]]
    mounts = [args[i + 1:i+3] for i, token in enumerate(args) if token == "--ro-bind"]
    assert mounts == [["/", "/"], [str(source), str(Path("/dev/hq-sqlite") / view)]]
    assert "--unshare-all" in args
    assert "--bind" not in args
    assert args[args.index("--chdir") + 1] == "/dev/hq-sqlite"
