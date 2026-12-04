"""Crush versions through capture, manifest recovery, status and replica."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

import pytest

import harness_stores
from harness_evidence import crush_store, sqlite_store
from session_archive import capture, cli, config, replica
from session_archive.manifest import Manifest
from session_archive.testing import obs_for, write, write_config


def key(path):
    return f"stores/{sha256(os.fsencode(path)).hexdigest()}.db"


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.executescript("""
        CREATE TABLE sessions(id TEXT PRIMARY KEY, parent_session_id, title, message_count, created_at, updated_at);
        CREATE TABLE messages(id, session_id, role, parts, is_summary_message, created_at);
        INSERT INTO sessions VALUES ('session', NULL, 'A', 0, 1, 1);
    """)
    return conn


def inventory(path):
    return {item.name: sha256(item.read_bytes()).hexdigest() for item in path.iterdir() if item.is_file()}


def snapshot_title(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return conn.execute("SELECT title FROM sessions").fetchone()[0]


@pytest.fixture
def archive_case(home, archive, monkeypatch, capsys):
    registry = home / "crush-data/projects.json"
    registry.parent.mkdir()
    monkeypatch.setenv("CRUSH_GLOBAL_DATA", str(registry.parent))
    write_config(home, archive)

    if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") != "1":
        def worker(scratch_fd, mounts=()):
            scratch = Path(os.readlink(f"/proc/self/fd/{scratch_fd}"))
            for source, target in mounts:
                os.link(source, scratch / target)
            return sqlite_store._python_command()
        monkeypatch.setattr(sqlite_store, "_worker_command", worker)

    def register(*entries, accessed="fixture"):
        registry.write_text(json.dumps({"projects": [
            {"path": str(workspace), "data_dir": str(data), "last_accessed": accessed}
            for workspace, data in entries
        ]}))

    def run(*argv, expected=0):
        code = cli.main(list(argv) or ["capture"])
        found = capsys.readouterr()
        assert code == expected, found.out + found.err
        return json.loads(found.out) if found.out else found.err

    return registry, register, run


def test_capture_only_source_and_case_of_absent_registry(archive_case, home, archive, monkeypatch):
    registry, register, run = archive_case
    assert {s.harness for s in harness_stores.archive_sources(home)} == {"claude-code", "codex", "agy", "pi"}
    assert [s.name for s in harness_stores.snapshot_sources(home)] == ["crush", "opencode"]
    assert "skipped" in run()["crush"]
    assert not (archive / "versions/crush").exists()
    old = crush_store.discover

    def verify_locked(path):
        assert path == registry
        with pytest.raises(config.LockHeld), config.archive_lock(archive):
            pytest.fail("discovery did not run under the capture lock")
        return old(path)

    monkeypatch.setattr(crush_store, "discover", verify_locked)
    register()
    assert run()["crush"]["registry"] == "copied"


def test_archive_versions_mapping_aliases_and_unavailable_or_withdrawn_stores(
    archive_case, home, archive, manifest, tmp_path,
):
    registry, register, run = archive_case
    project = tmp_path / "project"
    db = project / ".crush/crush.db"
    absent = tmp_path / "absent"
    alias = tmp_path / "alias"
    with closing(connect(db)):
        pass
    alias.symlink_to(project, target_is_directory=True)
    write(db.with_name("notes.txt"), b"outside the capture")
    write(home / ".claude/projects/fixture/log.jsonl", b"{}\n")
    register((project, ".crush"), (alias, ".crush"), (absent, ".crush"))
    before = (registry.read_bytes(), inventory(db.parent))
    first = run()
    assert first["claude"]["copied"] == 1
    assert first["crush"]["stores"] == {key(db): "copied", key(absent / ".crush/crush.db"): "absent"}
    rows = [row for row in manifest.all_versions() if row.source == "crush"]
    assert {row.relpath for row in rows} == {"projects.json", key(db)}
    assert all(row.location.startswith("versions/crush/") for row in rows)
    assert not (archive / "crush").exists()
    mapping = manifest.latest("crush", "projects.json")
    metadata = json.loads((archive / mapping.location).read_text())
    assert metadata["stores"][key(db)]["database"] == str(db)
    assert {row["workspace"] for row in metadata["stores"][key(db)]["registrations"]} == {
        str(project), str(alias),
    }
    version = manifest.latest("crush", key(db))
    assert snapshot_title(archive / version.location) == "A"
    assert (registry.read_bytes(), inventory(db.parent)) == before
    register((project, ".crush"), (alias, ".crush"), (absent, ".crush"), accessed="later")
    assert run()["crush"]["registry"] == "unchanged"

    moved = tmp_path / "moved"
    project.rename(moved)
    unavailable = run(expected=1)["crush"]
    assert unavailable["stores"][key(db)] == "unavailable"
    register((moved, ".crush"))
    updated = run()["crush"]
    assert updated["withdrawn"] == [key(db)]
    assert updated["stores"] == {key(moved / ".crush/crush.db"): "copied"}
    assert manifest.latest("crush", key(db)) == version
    registry.unlink()
    assert run(expected=1)["crush"]["registry"] == "unavailable"


def test_unchanged_checkpoint_and_wal_only_change(
    archive_case, archive, manifest, tmp_path,
):
    _, register, run = archive_case
    project = tmp_path / "project"
    db = project / ".crush/crush.db"
    register((project, ".crush"))
    with closing(connect(db)) as writer:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        def capture_preserving_store():
            before = inventory(db.parent)
            result = run()["crush"]
            if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") == "1":
                assert inventory(db.parent) == before
            return result

        first = capture_preserving_store()
        first_files = set((archive / "versions").rglob("*"))
        first_rows = manifest.all_versions()
        assert first["stores"][key(db)] == "copied"
        assert capture_preserving_store()["stores"][key(db)] == "unchanged"
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert capture_preserving_store()["stores"][key(db)] == "unchanged"
        assert set((archive / "versions").rglob("*")) == first_files
        assert manifest.all_versions() == first_rows
        stat = capture.stat_of(db)
        writer.execute("UPDATE sessions SET title='B'")
        writer.commit()
        assert capture.stat_of(db) == stat
        assert capture_preserving_store()["stores"][key(db)] == "copied"
        new, old = manifest.rows("crush", key(db))
        assert old in first_rows
        assert [snapshot_title(archive / version.location) for version in [old, new]] == ["A", "B"]


def test_interrupted_publication_reuses_orphan_and_keeps_a_b_a(
    archive_case, archive, manifest, tmp_path, monkeypatch,
):
    registry, register, run = archive_case
    project = tmp_path / "project"
    source = project / ".crush/crush.db"
    with closing(connect(source)):
        pass
    a = source.read_bytes()
    register((project, ".crush"))
    run()
    before, = manifest.rows("crush", key(source))
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("UPDATE sessions SET title='B'")
        writer.commit()

    def immutable_files():
        return {p for p in (archive / "versions").rglob("*") if p.is_file()}

    original_files = immutable_files()
    put = Manifest.put

    def interrupted(self, version):
        if version.relpath == key(source):
            raise sqlite3.OperationalError("fixture stopped before manifest commit")
        return put(self, version)

    with monkeypatch.context() as patch:
        patch.setattr(Manifest, "put", interrupted)
        assert run(expected=1)["crush"]["failed"] == 1
    assert manifest.rows("crush", key(source)) == [before]
    assert not manifest.last_run("capture").ok
    assert snapshot_title(archive / before.location) == "A"
    orphan, = immutable_files() - original_files
    assert snapshot_title(orphan) == "B"
    rep = tmp_path / "replica"
    rep.mkdir()
    (rep / replica.MARKER).touch()
    disks = replica.ReplicaInfo(frozenset({"source"}), frozenset({"replica"}))
    result = replica.replicate(archive, rep, manifest, disks)
    gen = rep / "generations" / result["generation"]
    assert not (gen / orphan.relative_to(archive)).exists()
    assert snapshot_title(gen / before.location) == "A"

    run()
    current, oldest = manifest.rows("crush", key(source))
    assert oldest == before and archive / current.location == orphan
    assert immutable_files() == original_files | {orphan}
    source.write_bytes(a)
    run()
    versions = manifest.rows("crush", key(source))
    assert [snapshot_title(archive / row.location) for row in reversed(versions)] == ["A", "B", "A"]
    assert len({row.location for row in versions}) == 3
    assert versions[0].sha256 == versions[-1].sha256

    registry.unlink()
    result = replica.replicate(archive, rep, manifest, disks)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert replica.verify_replica(rep, scratch)["failures"] == []
    gen = rep / "generations" / result["generation"]
    assert [snapshot_title(gen / row.location) for row in reversed(versions)] == ["A", "B", "A"]


def test_crush_discovery_is_capture_only_and_backup_refusal_preserves_snapshot(
    archive_case, archive, manifest, tmp_path, home, monkeypatch,
):
    registry, register, run = archive_case
    project = tmp_path / "project"
    db = project / ".crush/crush.db"
    with closing(connect(db)):
        pass
    register((project, ".crush"))
    unrelated = write(home / ".claude/projects/a/a.jsonl", b"{}\n")
    run()
    rows = manifest.all_versions()
    old = manifest.latest("crush", key(db))
    native = inventory(db.parent)

    def refused(*_, **_options):
        raise sqlite_store.SQLiteStoreError("changed", "protected backup refused")

    monkeypatch.setattr(crush_store, "backup", refused)
    assert run(expected=1)["crush"]["stores"][key(db)] == "failed"
    assert manifest.all_versions() == rows
    assert snapshot_title(archive / old.location) == "A" and inventory(db.parent) == native
    registry.unlink()

    def not_capture(*_):
        pytest.fail("native discovery escaped capture")

    monkeypatch.setattr(crush_store, "discover", not_capture)
    observed = obs_for(unrelated)
    monkeypatch.setattr(cli.inputs, "load_obs_state", lambda _: observed)
    monkeypatch.setattr(cli.inputs, "open_inodes", lambda **_: set())
    assert run("status")["diverged"] == []
    assert "crush" not in run("prune")
    assert "immutable" in run("promote", "crush", key(db), expected=1)
    assert manifest.all_versions() == rows


def test_corrupt_database_never_gets_a_snapshot_row(archive_case, manifest, tmp_path):
    _, register, run = archive_case
    project = tmp_path / "project"
    db = write(project / ".crush/crush.db", b"not SQLite")
    register((project, ".crush"))
    report = run(expected=1)["crush"]
    assert report["registry"] == "copied"
    assert report["stores"][key(db)] == "failed"
    assert manifest.latest("crush", key(db)) is None


def test_repair_only_restores_equal_bytes_and_preserves_manifest_metadata(archive_case, archive, manifest, tmp_path):
    _, register, run = archive_case
    project = tmp_path / "project"
    db = project / ".crush/crush.db"
    with closing(connect(db)):
        pass
    register((project, ".crush"))
    run()
    rows = manifest.all_versions()
    version = manifest.latest("crush", key(db))
    mapping = manifest.latest("crush", "projects.json")
    artifact = archive / version.location
    artifact.unlink()
    (archive / mapping.location).unlink()
    result = run()["crush"]
    assert result["registry"] == "repaired" and result["stores"][key(db)] == "repaired"
    assert artifact.stat().st_mtime_ns == version.mtime_ns
    assert snapshot_title(artifact) == "A"
    assert manifest.all_versions() == rows
    artifact.write_bytes(b"corrupt version")
    assert run(expected=1)["crush"]["stores"][key(db)] == "failed"
    assert artifact.read_bytes() == b"corrupt version"
    assert manifest.all_versions() == rows


def test_registry_refuses_a_path_key_collision_with_recorded_history(
    archive_case, archive, manifest, tmp_path, monkeypatch,
):
    from session_archive import snapshots

    _, register, run = archive_case
    first, second = (tmp_path / name for name in ("first", "second"))
    original = first / ".crush/crush.db"
    with closing(connect(original)), closing(connect(second / ".crush/crush.db")):
        pass
    register((first, ".crush"))
    run()
    rows = manifest.all_versions()
    mapping = manifest.latest("crush", "projects.json")
    saved = (archive / mapping.location).read_bytes()
    monkeypatch.setattr(snapshots, "_key", lambda _: key(original))
    register((second, ".crush"))
    result = run(expected=1)["crush"]
    assert "key collision" in result["errors"][0]
    assert manifest.all_versions() == rows
    assert (archive / mapping.location).read_bytes() == saved


@pytest.mark.parametrize("withdraw", [False, True])
@pytest.mark.parametrize("target_exists", [False, True])
def test_missing_registered_alias_keeps_former_store_unavailable(
    archive_case, manifest, tmp_path, withdraw, target_exists,
):
    _, register, run = archive_case
    project = tmp_path / "project"
    project.mkdir()
    data = tmp_path / "custom-store"
    db = data / "crush.db"
    with closing(connect(db)):
        pass
    alias = project / ".crush"
    alias.symlink_to(data, target_is_directory=True)
    register((project, ".crush"))
    run()
    admitted = manifest.latest("crush", key(db))
    alias.unlink()
    lost = run(expected=1)["crush"]
    assert lost["stores"] == {key(db): "unavailable"}
    assert lost["withdrawn"] == []
    assert manifest.latest("crush", key(db)) == admitted
    again = run(expected=1)["crush"]
    assert again["stores"] == lost["stores"]
    if withdraw:
        register()
        assert run()["crush"]["withdrawn"] == [key(db)]
        register((project, ".crush"))
    empty = tmp_path / "other-store"
    if target_exists:
        empty.mkdir()
    alias.symlink_to(empty, target_is_directory=True)
    added = run()["crush"]
    assert added["stores"] == {key(empty / "crush.db"): "absent"}
    assert added["withdrawn"] == [key(db)]
    alias.unlink()
    assert run()["crush"]["stores"] == {key(project / ".crush/crush.db"): "absent"}
    assert manifest.latest("crush", key(db)) == admitted


def test_backup_refuses_a_different_admitted_identity(archive_case, tmp_path):
    project = tmp_path / "project"
    db = project / ".crush/crush.db"
    other = tmp_path / "other.sqlite"
    with closing(connect(db)), closing(connect(other)):
        pass
    info = other.stat()
    target = tmp_path / "staged.sqlite"
    with pytest.raises(sqlite_store.SQLiteStoreError, match="identity"):
        crush_store.backup(db, target, identity=(info.st_dev, info.st_ino))
    assert not target.exists()


def test_capture_passes_discovery_identity_to_backup(archive_case, tmp_path, monkeypatch):
    _, register, run = archive_case
    project = tmp_path / "project"
    db = project / ".crush/crush.db"
    with closing(connect(db)):
        pass
    register((project, ".crush"))
    backup = crush_store.backup
    admitted = db.stat()

    def check(source, destination, *, identity):
        assert identity == (admitted.st_dev, admitted.st_ino)
        return backup(source, destination, identity=identity)

    monkeypatch.setattr(crush_store, "backup", check)
    assert run()["crush"]["stores"][key(db)] == "copied"


def test_missing_database_file_symlink_keeps_its_history_unavailable(archive_case, manifest, tmp_path):
    _, register, run = archive_case
    project = tmp_path / "project"
    registered = project / ".crush/crush.db"
    registered.parent.mkdir(parents=True)
    actual = tmp_path / "store/target.db"
    with closing(connect(actual)):
        pass
    registered.symlink_to(actual)
    register((project, ".crush"))
    run()
    version = manifest.latest("crush", key(actual))
    registered.unlink()
    for _ in range(2):
        result = run(expected=1)["crush"]
        assert result["stores"] == {key(actual): "unavailable"}
        assert result["withdrawn"] == []
    assert manifest.latest("crush", key(actual)) == version
