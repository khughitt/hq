"""OpenCode picker coverage for both on-disk schemas."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


HQ = Path(__file__).resolve().parents[2] / "tools/hq"
ROOT_ID = "ses_12345678901234567890"


@pytest.fixture
def picker(tmp_path):
    home = tmp_path / "home"
    data = tmp_path / "data" / "opencode"
    workspace = tmp_path / "project"
    for path in (home, data, workspace):
        path.mkdir(parents=True)
    columns = """(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT,
                    time_created INTEGER, time_updated INTEGER, time_archived INTEGER)"""
    inputs = (
        ("opencode.db", "session_v2", [
            (ROOT_ID, None, "Current OpenCode session", 300, None),
            ("ses_untitled", None, None, 100, None),
            ("ses_child", ROOT_ID, "OpenCode child", 500, None),
            ("ses_archived", None, "Archived OpenCode session", 400, 420),
        ]),
        ("opencode-local.db", "session", [
            ("ses_legacy", None, "Legacy OpenCode session", 200, None),
        ]),
    )
    for filename, table, rows in inputs:
        with closing(sqlite3.connect(data / filename)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(f"CREATE TABLE session {columns}")
            if table == "session_v2":
                db.execute(f"CREATE TABLE session_v2 {columns}")
                db.execute("INSERT INTO session VALUES (?, NULL, ?, 'Obsolete duplicate', 1, 1, NULL)",
                           (ROOT_ID, str(workspace)))
            db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, ?, 100, ?, ?)",
                           [(sid, parent, str(workspace), title, updated, archived)
                            for sid, parent, title, updated, archived in rows])
            db.commit()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def script(name, body):
        executable = bin_dir / name
        executable.write_text(f"#!{sys.executable}\n{body}")
        executable.chmod(0o755)

    if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") != "1":
        script("bwrap", """import os, sys
command = sys.argv[sys.argv.index("--") + 1:]
os.execv(command[0], command)
""")
    script("tasks", """import json, sys
if sys.argv[1] == "list":
    print('{"tasks": [], "warnings": []}')
    sys.exit()
print(json.dumps({"results": [{"input": line, "kind": "path", "status": "unregistered"}
                             for line in sys.stdin.read().splitlines()]}))
""")
    script("fzf", """import sys
print(sys.stdin.read().split(chr(0))[0])
""")
    script("opencode", """import json, os, sys
if sys.argv[1:] == ["--version"]:
    print("opencode v2.4.3")
elif sys.argv[1:] == ["debug", "paths", "db"]:
    print(os.environ["OPENCODE_DB"])
else:
    print(json.dumps({"argv": sys.argv[1:], "database": os.environ["OPENCODE_DB"], "cwd": os.getcwd()}))
""")

    def run(*args):
        env = {"HOME": str(home), "PATH": f"{bin_dir}{os.pathsep}{os.defpath}", "COLUMNS": "240", "HQ_FORMAT": "pretty",
               "XDG_DATA_HOME": str(data.parent), "OPENCODE_DB": ":memory:"}
        return subprocess.run([sys.executable, str(HQ), "sessions", "--harness", "opencode", *args],
                              cwd=workspace, env=env, capture_output=True, text=True, timeout=25)

    return run, data, workspace


def test_lists_both_open_code_stores_without_native_writes(picker):
    run, data, _ = picker
    before = {path: path.read_bytes() for path in data.iterdir()}
    result = run()
    assert result.returncode == 0, result.stderr
    assert result.stdout.index("Current OpenCode session") < result.stdout.index("Legacy OpenCode session")
    assert "Obsolete duplicate" not in result.stdout
    assert "OpenCode child" not in result.stdout
    assert "Archived OpenCode session" not in result.stdout
    archived = run("--archived")
    assert archived.returncode == 0, archived.stderr
    assert "Archived OpenCode session" in archived.stdout
    assert {path: path.read_bytes() for path in data.iterdir()} == before


def test_resume_pins_the_selected_database_and_session(picker):
    run, data, workspace = picker
    result = run("--interactive")
    assert result.returncode == 0, result.stderr
    actual = json.loads(result.stdout.splitlines()[-1])
    assert actual == {"argv": ["--standalone", "--session", ROOT_ID, str(workspace)],
                      "database": str(data / "opencode.db"), "cwd": str(workspace)}
