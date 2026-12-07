"""Exercise the hq remap entry point against isolated multi-home stores."""
import json
from pathlib import Path
import sqlite3

import pytest

from hq_cli import cli


@pytest.fixture
def batch(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    old = tmp_path / "alpha"
    new = tmp_path / "group" / "alpha"
    old_two = tmp_path / "beta"
    new_two = tmp_path / "group" / "beta"
    backup = tmp_path / "backups"
    mapping = tmp_path / "mapping.toml"
    mapping.write_text(
        f'backup_dir = "{backup}"\n'
        f'[[entry]]\nold = "{old}"\nnew = "{new}"\n'
        f'[[entry]]\nold = "{old_two}"\nnew = "{new_two}"\n'
    )
    return home, mapping, backup, (str(old), str(new)), (str(old_two), str(new_two))


def invoke(batch, *mode):
    home, mapping, *_ = batch
    return cli.main(["remap", str(mapping), "--home", str(home), *mode])


def write_jsonl(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def cwd(path):
    return json.loads(path.read_text().splitlines()[0])["cwd"]


def test_batch_discovers_work_and_personal_stores_and_round_trips(batch, capsys, monkeypatch):
    home, _, backups, (old, new), (old_two, new_two) = batch
    history = write_jsonl(home / ".claude/history.jsonl", {"project": old, "timestamp": 1})
    work = write_jsonl(
        home / ".codex-work/archived_sessions/test.jsonl",
        {"type": "session_meta", "payload": {"cwd": old_two}},
    )
    before = history.read_bytes(), work.read_bytes()
    assert invoke(batch) == 0
    dry = capsys.readouterr().out
    assert "claude" in dry and "codex-work" in dry
    assert "agy" in dry and "pi" in dry
    assert (history.read_bytes(), work.read_bytes()) == before
    assert not backups.exists()
    assert invoke(batch, "--verify") == 1
    assert "still at an old path" in capsys.readouterr().err
    assert (history.read_bytes(), work.read_bytes()) == before

    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    assert json.loads(history.read_text())["project"] == new
    assert json.loads(work.read_text())["payload"]["cwd"] == new_two
    backup, = backups.iterdir()
    assert str(backup) in capsys.readouterr().out
    assert invoke(batch, "--verify") == 0
    assert invoke(batch, "--apply") == 0
    assert list(backups.iterdir()) == [backup]
    assert invoke(batch, "--restore", str(backup)) == 0
    assert (history.read_bytes(), work.read_bytes()) == before


def test_batch_checks_work_claude_collision_before_writing_personal(batch, capsys, monkeypatch):
    home, _, backups, (old, new), _ = batch
    history = write_jsonl(home / ".claude/history.jsonl", {"project": old, "timestamp": 1})
    archive = home / ".claude-work/.claude.json"
    archive.parent.mkdir()
    archive.write_text(json.dumps({"projects": {old: {}, new: {}}}))
    before = history.read_bytes(), archive.read_bytes()
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 1
    assert "collides" in capsys.readouterr().err
    assert (history.read_bytes(), archive.read_bytes()) == before
    assert not backups.exists()


def test_restore_checks_all_homes_before_reverting_any(batch, capsys, monkeypatch):
    home, _, backups, (old, new), (old_two, _) = batch
    history = write_jsonl(home / ".claude/history.jsonl", {"project": old, "timestamp": 1})
    rollouts = write_jsonl(
        home / ".codex-work/sessions/test.jsonl",
        {"type": "session_meta", "payload": {"cwd": old_two}},
    )
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    backup, = backups.iterdir()
    with rollouts.open("ab") as handle:
        handle.write(b'{"type":"response_item"}\n')
    assert invoke(batch, "--restore", str(backup)) == 1
    assert "stores written since" in capsys.readouterr().err
    assert json.loads(history.read_text())["project"] == new


def test_pi_session_header_and_picker_path_move_together(batch, monkeypatch):
    home, _, backups, (old, new), _ = batch
    sessions = home / ".pi/agent/sessions"
    source = sessions / ("--" + old[1:].replace("/", "-") + "--") / "test.jsonl"
    dest = sessions / ("--" + new[1:].replace("/", "-") + "--") / "test.jsonl"
    second = {"type": "message", "message": {"role": "user", "content": old}}
    write_jsonl(source, {"type": "session", "version": 3, "id": "test", "cwd": old,
                         "timestamp": "2026-01-01T00:00:00Z"}, second)
    before = source.read_bytes()
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    assert not source.exists()
    assert cwd(dest) == new
    assert json.loads(dest.read_text().splitlines()[1]) == second
    assert invoke(batch, "--verify") == 0
    backup, = backups.iterdir()
    assert invoke(batch, "--restore", str(backup)) == 0
    assert not dest.exists()
    assert source.read_bytes() == before


def test_matching_agy_workspace_blocks_an_incomplete_apply(batch, capsys, monkeypatch):
    home, _, backups, (old, _), _ = batch
    history = write_jsonl(home / ".claude/history.jsonl", {"project": old, "timestamp": 1})
    db = home / ".gemini/antigravity-cli/conversation_summaries.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE conversation_summaries (workspace_uris TEXT)")
        con.execute("INSERT INTO conversation_summaries VALUES (?)",
                    (json.dumps(["file:///outside", Path(old).as_uri()]),))
    before = history.read_bytes()
    assert invoke(batch) == 0
    assert "agy workspaces" in capsys.readouterr().out
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 1
    assert "agy" in capsys.readouterr().err
    assert history.read_bytes() == before
    assert not backups.exists()


def test_batch_member_cannot_be_restored_as_an_old_flat_backup(batch, capsys, monkeypatch):
    home, _, backups, (old, new), _ = batch
    path = home / ".claude-work/history.jsonl"
    write_jsonl(path, {"project": old, "timestamp": 1})
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    backup, = backups.iterdir()
    assert invoke(batch, "--restore", str(backup / "claude-work")) == 1
    assert "batch backup" in capsys.readouterr().err
    assert json.loads(path.read_text())["project"] == new
    assert not (home / ".claude/history.jsonl").exists()


def pi_path(home, cwd):
    return home / ".pi/agent/sessions" / ("--" + cwd[1:].replace("/", "-") + "--") / "test.jsonl"


def pi_header(cwd):
    return {"type": "session", "version": 3, "id": "test", "cwd": cwd,
            "timestamp": "2026-01-01T00:00:00Z"}


def test_pi_obstructed_destination_refuses_before_any_home_is_written(batch, capsys, monkeypatch):
    home, _, backups, (old, new), _ = batch
    source = write_jsonl(pi_path(home, old), pi_header(old))
    history = write_jsonl(home / ".claude/history.jsonl", {"project": old, "timestamp": 1})
    parent = pi_path(home, new).parent
    parent.write_bytes(b"obstruction")
    original = source.read_bytes(), history.read_bytes()
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 1
    assert "destination directory" in capsys.readouterr().err
    assert (source.read_bytes(), history.read_bytes()) == original
    assert not backups.exists()


def test_restore_refuses_missing_pi_source_directory_before_reverting_opencode(batch, capsys, monkeypatch):
    home, _, backups, (old, new), _ = batch
    source = write_jsonl(pi_path(home, old), pi_header(old))
    database = home / ".local/share/opencode/opencode.db"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE project (id, worktree)")
        conn.execute("CREATE TABLE session (id, project_id, directory)")
        conn.execute("INSERT INTO project VALUES ('local', ?)", (old,))
        conn.execute("INSERT INTO session VALUES ('test', 'local', ?)", (old,))
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    backup, = backups.iterdir()
    source.parent.rmdir()
    assert invoke(batch, "--restore", str(backup)) == 1
    assert "original parent" in capsys.readouterr().err
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT directory FROM session").fetchone() == (new,)
    assert cwd(pi_path(home, new)) == new


def test_batch_refuses_a_destination_that_can_be_remapped_again(batch, capsys, monkeypatch):
    home, mapping, backups, (old, new), (_, new_two) = batch
    mapping.write_text(f'backup_dir = "{backups}"\n'
                       f'[[entry]]\nold = "{old}"\nnew = "{new}"\n'
                       f'[[entry]]\nold = "{new}"\nnew = "{new_two}"\n')
    session = write_jsonl(home / ".codex/sessions/test.jsonl",
                          {"type": "session_meta", "payload": {"cwd": old}})
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 1
    assert "overlaps an old path" in capsys.readouterr().err
    assert json.loads(session.read_text())["payload"]["cwd"] == old
    assert not backups.exists()


def test_pi_accepts_native_utf8_paths_and_keeps_message_bytes(batch, monkeypatch):
    home, mapping, backups, (old_base, new_base), _ = batch
    old, new = old_base + "-é", new_base + "-é"
    mapping.write_text(f'backup_dir = "{backups}"\n[[entry]]\nold = "{old}"\nnew = "{new}"\n')
    source = pi_path(home, old)
    source.parent.mkdir(parents=True)
    message = b'{"type":"message", "message":{"role":"user"}}\n'
    original = json.dumps(pi_header(old), ensure_ascii=False).encode() + b"\n" + message
    source.write_bytes(original)
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    dest = pi_path(home, new)
    assert cwd(dest) == new
    assert dest.read_bytes().split(b"\n", 1)[1] == message
    backup, = backups.iterdir()
    assert invoke(batch, "--restore", str(backup)) == 0
    assert source.read_bytes() == original


def test_flat_personal_history_does_not_gate_claude_work(batch, capsys):
    home, _, backups, (old, new), paths_two = batch
    former = old + "/removed"
    moved = new + "/removed"
    old_slug = former.replace("/", "-").replace(".", "-")
    new_slug = moved.replace("/", "-").replace(".", "-")
    (home / ".claude-work/projects" / old_slug).mkdir(parents=True)
    legacy = backups / "prior"
    legacy.mkdir(parents=True)
    (legacy / "run.json").write_text(json.dumps({"home": str(home), "pairs": [(old, new), paths_two]}))
    (legacy / "dir-mapping.json").write_text(json.dumps([[old_slug, new_slug, former, moved]]))
    assert invoke(batch) == 0
    assert "unexplained Claude project directory" in capsys.readouterr().out


def test_flat_backup_preserves_ops_relative_home_argument(batch, monkeypatch):
    home, mapping, backups, (old, new), _ = batch
    history = write_jsonl(home / ".claude/history.jsonl", {"project": old, "timestamp": 1})
    monkeypatch.chdir(home.parent)
    from harness_remap import _run
    monkeypatch.setattr(_run, "guard", lambda: None)
    # A flat backup produced in the original single-home format.
    run = _run.Run(_run.Mapping(mapping), Path("home"), "apply")
    _run.apply(run)
    assert json.loads(history.read_text())["project"] == new
    backup, = backups.iterdir()
    assert cli.main(["remap", str(mapping), "--home", "home", "--restore", str(backup)]) == 0
    assert json.loads(history.read_text())["project"] == old


def test_pi_retry_uses_picker_directory_to_distinguish_source_aliases(batch, monkeypatch):
    home, mapping, backups, (old, new), (other, _) = batch
    mapping.write_text(f'backup_dir = "{backups}"\n'
                       f'[[entry]]\nold = "{old}"\nnew = "{new}"\n'
                       f'[[entry]]\nold = "{other}"\nnew = "{new}"\n')
    source = write_jsonl(pi_path(home, other), pi_header(other))
    from harness_remap import _run
    from hq_cli import homes

    declaration = homes.load(home)["homes"]["pi"]["stores"]["live"]
    interrupted = _run.Run(_run.Mapping(mapping), home, "apply", budget=1,
                           paths={"pi_sessions": Path(declaration)}, name="pi")
    with pytest.raises(_run.Interrupted):
        _run.apply(interrupted)
    assert cwd(source) == new
    monkeypatch.setattr(_run, "guard", lambda: None)
    assert invoke(batch, "--apply") == 0
    assert cwd(pi_path(home, new)) == new
    assert invoke(batch, "--verify") == 0
