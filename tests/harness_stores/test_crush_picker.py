"""Crush picker and launch contracts through the hq entry point."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from harness_evidence import discover

TOOL = Path(__file__).resolve().parents[2] / "tools/hq"
SID = "00000000-0000-4000-8000-000000000012"


def script(directory, name, code):
    path = directory / name
    path.write_text(f"#!{sys.executable}\n" + code)
    path.chmod(0o755)
    return path


@pytest.fixture
def picker(tmp_path):
    home, bin_dir, registry = (tmp_path / name for name in ("home", "bin", "registry"))
    for path in (home, bin_dir, registry):
        path.mkdir()
    first, second, shared = (tmp_path / name for name in ("first", "second", "shared"))
    for path, rows in (
        (first / ".crush", [(SID, None, "Newest root", 5, 20, 30),
                            ("child", SID, "Child title", 1, 24, 40)]),
        (second / ".crush", [("empty", None, "Empty root", 0, 5, 10)]),
        (shared, [("ambiguous", None, "No attributed workspace", 1, 5, 6)]),
    ):
        path.mkdir(parents=True)
        with closing(sqlite3.connect(path / "crush.db")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE sessions(id, parent_session_id, title, message_count, created_at, updated_at)")
            db.executemany("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)", rows)
            db.commit()
    alias = tmp_path / "alias"
    alias.symlink_to(first, target_is_directory=True)
    entries = [(alias, ".crush"), (first, ".crush"), (second, ".crush"),
               (tmp_path / "missing", ".crush"), (first, shared), (second, shared)]
    (registry / "projects.json").write_text(json.dumps({"projects": [
        {"path": str(project), "data_dir": str(data_dir)} for project, data_dir in entries
    ]}))
    script(bin_dir, "tasks", """import json, sys
if sys.argv[1] == "list":
    print('{"tasks": [], "warnings": []}')
    sys.exit()
print(json.dumps({"results": [{"input": line, "kind": "path", "status": "unregistered"}
                             for line in sys.stdin.read().splitlines()]}))
""")
    script(bin_dir, "git", f"print({('worktree ' + str(first))!r})\n")
    script(bin_dir, "bwrap", f"""import os, sys
assert sys.argv.count("--ro-bind") == 1
with open({str(tmp_path / "workers")!r}, "a") as file:
    file.write("worker\\n")
command = sys.argv[sys.argv.index("--") + 1:]
os.execv(command[0], command)
""")
    exe = script(bin_dir, "crush", """import json, os, sys, time
if sys.argv[1:] == ["--version"]:
    with open(os.environ["VERSION_PROBE"], "a") as trace:
        trace.write(sys.argv[0] + "\\n")
    time.sleep(float(os.environ.get("VERSION_DELAY", "0")))
    print(os.environ.get("CRUSH_TEST_VERSION", "crush version v0.104.0"))
else:
    print(json.dumps(dict(executable=sys.argv[0], argv=sys.argv[1:],
                          cwd=os.getcwd(), mode=os.environ.get("CRUSH_CLIENT_SERVER"))))
""")
    script(bin_dir, "fzf", """from pathlib import Path
import os, sqlite3, sys
data = sys.stdin.read()
if edited := os.environ.get("CHANGE_DB"):
    path = Path(edited)
    if os.environ.get("CHANGE_KIND") == "replace":
        moved = path.with_suffix(".previous")
        path.rename(moved)
        path.write_bytes(moved.read_bytes())
    else:
        with sqlite3.connect(path) as db:
            db.execute("DELETE FROM sessions WHERE parent_session_id IS NULL")
parts = data.split(chr(0)) if "--read0" in sys.argv else data.splitlines()
print(parts[0])
""")

    def run(*args, cwd=tmp_path, **extra):
        env = {"HOME": str(home), "PATH": str(bin_dir), "CRUSH_GLOBAL_DATA": str(registry),
               "COLUMNS": "240", "HQ_FORMAT": "pretty", "VERSION_PROBE": str(tmp_path / "version-probe"), **extra}
        return subprocess.run([sys.executable, str(TOOL), *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=10)

    return run, registry, first, second, shared, exe


def test_crush_entrypoint_lists_root_sessions(picker, tmp_path):
    run, registry, first, second, shared, _ = picker

    def inventory():
        return {p: p.read_bytes() for directory in (registry, first / ".crush", second / ".crush", shared)
                for p in directory.iterdir()}

    before = inventory()
    assert "absent:" in run("sessions", CRUSH_GLOBAL_DATA=str(tmp_path / "absent")).stdout
    assert not (tmp_path / "workers").exists()
    result = run("sessions", "--harness", "crush")
    assert result.returncode == 0, result.stderr
    assert result.stdout.index("Newest root") < result.stdout.index("Empty root")
    assert "Child title" not in result.stdout
    assert "No attributed workspace" not in result.stdout
    assert "1 child" in result.stdout and "1 ambiguous workspace" in result.stdout
    assert "1 missing" in result.stdout
    assert (tmp_path / "workers").read_text().splitlines() == ["worker"]
    here = run("sessions", "--harness", "crush", "--here", cwd=first)
    assert here.returncode == 0, here.stderr
    assert "Newest root" in here.stdout and "Empty root" not in here.stdout
    assert inventory() == before


def test_crush_preserves_file_store_inventory(picker, tmp_path, monkeypatch):
    run, _, _, _, _, _ = picker
    absent = run("homes", "--json", CRUSH_GLOBAL_DATA=str(tmp_path / "absent"))
    present = run("homes", "--json")
    assert absent.returncode == present.returncode == 0
    assert absent.stdout == present.stdout
    entries = json.loads(present.stdout)
    assert entries["schema"] == 1
    assert list(entries["homes"]) == ["claude", "claude-work", "codex", "codex-work", "agy", "pi"]
    assert {row["harness"] for row in entries["homes"].values()} == {"claude-code", "codex", "agy", "pi"}
    home = tmp_path / "home"
    expected = [(r.harness, r.path) for r in discover.roots(home)]
    monkeypatch.setenv("CRUSH_GLOBAL_DATA", str(picker[1]))
    assert [(r.harness, r.path) for r in discover.roots(home)] == expected
    assert {str(path.relative_to(home)) for _, path in expected} == {
        ".claude/projects", ".claude-work/projects", ".codex/sessions", ".codex/archived_sessions",
        ".codex-work/sessions", ".codex-work/archived_sessions", ".gemini/antigravity-cli/brain",
        ".pi/agent/sessions",
    }
    assert "Newest root" in run("sessions", "--harness", "crush").stdout


def test_crush_resume_checks_selected_store(picker, tmp_path):
    run, _, first, _, _, exe = picker
    database = first / ".crush/crush.db"
    before = database.read_bytes()
    result = run("sessions", "--harness", "crush", "-i", CRUSH_CLIENT_SERVER="true")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.splitlines()[-1])
    assert report == {"executable": str(exe), "mode": "false", "cwd": str(first),
                      "argv": ["--cwd", str(first), "--data-dir", str(database.parent), "--session", SID]}
    assert (tmp_path / "version-probe").read_text().splitlines() == [str(exe)]
    assert database.read_bytes() == before and list(database.parent.iterdir()) == [database]


@pytest.mark.parametrize(("extra", "reason"), [
    ({"CRUSH_TEST_VERSION": "crush version v0.105.0"}, "v0.104.0"),
    ({"VERSION_DELAY": "3"}, "version"),
    ({"CHANGE_KIND": "replace"}, "replaced"),
    ({"CHANGE_KIND": "row"}, "no longer"),
])
def test_crush_refuses_changed_or_unqualified_selection(picker, extra, reason):
    run, _, first, _, _, _ = picker
    if "CHANGE_KIND" in extra:
        extra = {**extra, "CHANGE_DB": str(first / ".crush/crush.db")}
    result = run("sessions", "--harness", "crush", "-i", **extra)
    assert result.returncode == 1 and reason in result.stderr, result
    assert '"executable"' not in result.stdout


@pytest.mark.parametrize("flag", ["--host=wrong", "-Cwrong", "--data-dir", "--session=other", "--help"])
def test_crush_refuses_conflicting_flags(picker, tmp_path, flag):
    run, *_ = picker
    config = tmp_path / "hq.toml"
    config.write_text(f"[homes.crush]\nflags = [{json.dumps(flag)}]\n")
    result = run("sessions", "--harness", "crush", "-i", HQ_CONFIG=str(config))
    assert result.returncode == 1 and flag in result.stderr
    assert not (tmp_path / "version-probe").exists()


def test_crush_cannot_resume_a_missing_workspace(picker, tmp_path):
    run, registry, first, _, _, _ = picker
    db = first / ".crush"
    (registry / "projects.json").write_text(json.dumps({"projects": [
        {"path": str(tmp_path / "missing-workspace"), "data_dir": str(db)},
    ]}))
    result = run("sessions", "--harness", "crush", "-i")
    assert result.returncode == 1 and "cwd missing" in result.stderr
    assert not (tmp_path / "version-probe").exists()


def test_crush_does_not_resume_through_a_renamed_database(picker):
    run, _, first, _, _, _ = picker
    native = first / ".crush/crush.db"
    named = first.parent / "custom-store" / "transcript.db"
    named.parent.mkdir()
    native.rename(named)
    native.symlink_to(named)
    listing = run("sessions", "--harness", "crush")
    assert listing.returncode == 0 and "Newest root" in listing.stdout
    result = run("sessions", "--harness", "crush", "-i")
    assert result.returncode == 1 and "crush.db" in result.stderr
    assert '"executable"' not in result.stdout


def test_invalid_crush_registry_root_fails_visibly(picker, tmp_path):
    run, *_ = picker
    path = tmp_path / "file"
    path.touch()
    for root in (path, path / "crush"):
        result = run("sessions", "--harness", "crush", CRUSH_GLOBAL_DATA=str(root))
        assert result.returncode == 1 and "registry" in result.stderr
    absent = run("sessions", "--harness", "crush", CRUSH_GLOBAL_DATA=str(tmp_path / "absent"))
    assert absent.returncode == 0 and "absent: crush" in absent.stdout
