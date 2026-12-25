"""Shared synthetic homes, stubs, and helpers for `hq sessions` test suites."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "hq"
SID = "aaaaaaaa-1111-4111-8111-000000000001"
SID2 = "bbbbbbbb-2222-4222-8222-000000000002"
TID = "019e0000-0000-7000-8000-00000000000a"
TID2 = "019e1111-0000-7000-8000-00000000000b"
TID3 = "019e2222-0000-7000-8000-00000000000c"
AID = "cccccccc-3333-4333-8333-000000000003"
AID2 = "dddddddd-4444-4444-8444-000000000004"
NOW_MS = int(time.time() * 1000)
CODEX_COLUMNS = ("id", "rollout_path", "source", "thread_source", "archived", "preview", "cwd",
                 "recency_at_ms", "name", "title")
AGY_COLUMNS = ("conversation_id", "title", "preview", "workspace_uris", "last_modified_time",
               "parent_conversation_id")
AGY_LIVE_EXTRA = ("step_count", "status", "source")   # live columns the adapter ignores

ANSI = re.compile(r"\x1b\[[0-9;]*m")

STUB = """#!{python}
import json, os, sys
print(json.dumps({{"tool": {tool!r}, "argv": sys.argv[1:], "cwd": os.getcwd(),
                  "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR"),
                  "CODEX_HOME": os.environ.get("CODEX_HOME")}}))
"""

# `tasks list --all-projects --json` returns the rows in $TASKS_STUB_LIST and the
# warnings in $TASKS_STUB_WARNINGS, and `tasks projects
# --json` the totals in $TASKS_STUB_TOTALS ({"prefix": total}).
# `tasks resolve --stdin --json` over the project roots in $TASKS_STUB_ROOTS ({"prefix": root});
# a path under <root>/.worktrees/<name> is that worktree. A path containing a word from
# $TASKS_STUB_STATUS ({"word": "ambiguous" | "invalid"}) gets that status; a prefix in
# $TASKS_STUB_COLORS ({"prefix": "#rrggbb"}) carries that colour; $TASKS_STUB_FAIL makes
# the command fail; each call appends its input to $TASKS_STUB_LOG.
# `tasks show --no-fetch --json -- <id>` returns the JSON payload from $TASKS_STUB_SHOW
# ({id: payload}), or raw text from $TASKS_STUB_SHOW_RAW, or fails when $TASKS_STUB_SHOW_FAIL
# is set or the id is not in $TASKS_STUB_SHOW.
TASKS_STUB = """#!{python}
import json, os, sys
if len(sys.argv) == 6 and sys.argv[1:5] == ["show", "--no-fetch", "--json", "--"]:
    task_id = sys.argv[5]
    if os.environ.get("TASKS_STUB_SHOW_BAD_UTF8"):
        sys.stdout.buffer.write(b"\\xff\\xfe")
        sys.exit(0)
    if os.environ.get("TASKS_STUB_SHOW_FAIL"):
        print('{{"error":{{"kind":"unresolvable_id","detail":"cannot resolve ' + task_id + '"}}}}', file=sys.stderr)
        sys.exit(1)
    if "TASKS_STUB_SHOW_RAW" in os.environ:
        sys.stdout.write(os.environ["TASKS_STUB_SHOW_RAW"])
        sys.exit(0)
    records = json.loads(os.environ.get("TASKS_STUB_SHOW", "{{}}"))
    if task_id not in records:
        print(json.dumps({{"error": {{"kind": "not_found", "detail": f"task {{task_id}} not found"}}}}), file=sys.stderr)
        sys.exit(1)
    print(json.dumps(records[task_id]))
    sys.exit(0)
if sys.argv[1:] == ["list", "--all-projects", "--json"]:
    print('{{"tasks": ' + os.environ.get("TASKS_STUB_LIST", "[]") + ', "warnings": ' + os.environ.get("TASKS_STUB_WARNINGS", "[]") + '}}')
    sys.exit(0)
if sys.argv[1:] == ["projects", "--json"]:
    totals = json.loads(os.environ["TASKS_STUB_TOTALS"])
    print(json.dumps({{"projects": [{{"prefix": prefix, "total": total, "reachable": True}}
                                  for prefix, total in totals.items()], "warnings": []}}))
    sys.exit(0)
if sys.argv[1:] != ["resolve", "--stdin", "--json"]:
    sys.exit("unexpected arguments: " + " ".join(sys.argv[1:]))
if os.environ.get("TASKS_STUB_FAIL"):
    print('{{"error":{{"kind":"registry","detail":"broken registry"}}}}', file=sys.stderr)
    sys.exit(1)
paths = sys.stdin.read().splitlines()
if os.environ.get("TASKS_STUB_LOG"):
    with open(os.environ["TASKS_STUB_LOG"], "a") as log:
        log.write(json.dumps(paths) + "\\n")
roots = json.loads(os.environ.get("TASKS_STUB_ROOTS", "{{}}"))
colors = json.loads(os.environ.get("TASKS_STUB_COLORS", "{{}}"))
indices = json.loads(os.environ.get("TASKS_STUB_COLOR_256", "{{}}"))
forced = json.loads(os.environ.get("TASKS_STUB_STATUS", "{{}}"))
results = []
for path in paths:
    if "/" not in path:
        prefix = path.rsplit("-", 1)[0]
        row = {{"input": path, "kind": "id", "status": "resolved", "id": path, "prefix": prefix}}
        if prefix in colors:
            row["color"] = colors[prefix]
            row["color_256"] = indices[prefix]
        results.append(row)
        continue
    row = {{"input": path, "kind": "path", "status": "unregistered"}}
    for word, status in forced.items():
        if word in path:
            row["status"] = status
    for prefix, root in roots.items():
        if row["status"] == "unregistered" and (path == root or path.startswith(root + "/")):
            rest = path[len(root):].strip("/")
            row.update(status="resolved", prefix=prefix, root=root, via="root", location=root, relpath=rest)
            if prefix in colors:
                row["color"] = colors[prefix]
                if prefix in indices:
                    row["color_256"] = indices[prefix]
            parts = rest.split("/")
            if parts == [".worktrees"]:
                row.update(via="storage", location=root + "/.worktrees", relpath="")
            if len(parts) >= 2 and parts[0] == ".worktrees":
                row.update(via="storage", location=root + "/.worktrees",
                           worktree=root + "/.worktrees/" + parts[1], relpath="/".join(parts[2:]))
    results.append(row)
print(json.dumps({{"results": results, "warnings": []}}))
"""

# Picks the input line whose leading number is $FZF_PICK, after deleting $FZF_DELETE
# (a transcript that disappears between listing and launch).
FZF_STUB = """#!{python}
import os, sys
data = sys.stdin.read()
lines = data.split(chr(0)) if "--read0" in sys.argv else data.splitlines()
if os.environ.get("FZF_DELETE"):
    os.remove(os.environ["FZF_DELETE"])
pick = os.environ.get("FZF_PICK")
if not pick:
    sys.exit(130)
print(next(line for line in lines if line.split("\\t")[0] == pick))
"""


class Env:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name in (".claude", ".claude-work", ".codex", ".codex-work"):
            (self.home / name).mkdir(parents=True)
        for name in (".claude", ".claude-work"):
            (self.home / name / "history.jsonl").write_text("")
        for name in (".codex", ".codex-work"):
            codex_db(self.home / name, [])
        for tool in ("claude", "codex", "agy"):
            self.script(tool, STUB.format(python=sys.executable, tool=tool))
        self.script("tasks", TASKS_STUB.format(python=sys.executable))
        (self.bin / "git").symlink_to(shutil.which("git"))
        # The pretty listing, wide enough for one line per session; tests of the contract's
        # defaults and of narrow layouts set their own.
        self.extra: dict[str, str] = {"HQ_FORMAT": "pretty", "COLUMNS": "240"}

    def script(self, name: str, text: str) -> None:
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def project(self, name: str) -> Path:
        path = self.root / "work" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def run(self, *args: str, input: str | None = None, cwd: Path | None = None,
            **extra: str) -> subprocess.CompletedProcess:
        env = {"HOME": str(self.home), "PATH": str(self.bin), **self.extra, **extra}
        return subprocess.run([sys.executable, str(TOOL), *args], env=env, input=input,
                              capture_output=True, text=True, cwd=cwd or self.root)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def history(home: Path, *lines) -> None:
    with (home / "history.jsonl").open("a") as handle:
        for line in lines:
            handle.write((line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)) + "\n")


def prompt(sid: str | None, project: Path, display: str, timestamp: int = NOW_MS) -> dict:
    row = {"display": display, "pastedContents": {}, "timestamp": timestamp, "project": str(project)}
    if sid is not None:
        row["sessionId"] = sid
    return row


def transcript(home: Path, sid: str, age_s: float = 0, directory: str = "-p") -> Path:
    path = home / "projects" / directory / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"type":"user"}\n')
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


def claude_session(home: Path, sid: str, project: Path, display: str = "hello there",
                   age_s: float = 0) -> Path:
    history(home, prompt(sid, project, display))
    return transcript(home, sid, age_s)


def codex_db(home: Path, rows: list[dict], drop: str | None = None) -> None:
    columns = [c for c in CODEX_COLUMNS if c != drop]
    path = home / "state_5.sqlite"
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as db:
        db.execute(f"CREATE TABLE threads ({', '.join(columns)})")
        for row in rows:
            db.execute(f"INSERT INTO threads ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                       [row.get(c) for c in columns])
    db.close()


def thread(home: Path, tid: str, cwd: Path, age_s: float = 0, rollout: bool = True, **fields) -> dict:
    path = home / "sessions" / f"rollout-{tid}.jsonl"
    if rollout:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
    return {"id": tid, "rollout_path": str(path), "source": "cli", "thread_source": "user",
            "archived": 0, "preview": "a prompt", "cwd": str(cwd),
            "recency_at_ms": int(time.time() * 1000) - int(age_s * 1000), "name": None, "title": "a title", **fields}


def agy_db(home: Path, rows: list[dict], drop: str | None = None) -> None:
    home.mkdir(parents=True, exist_ok=True)
    columns = [c for c in (*AGY_COLUMNS, *AGY_LIVE_EXTRA) if c != drop]
    path = home / "conversation_summaries.db"
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    with db:
        db.execute(f"CREATE TABLE conversation_summaries ({', '.join(columns)})")
        for row in rows:
            db.execute(f"INSERT INTO conversation_summaries ({', '.join(columns)}) "
                       f"VALUES ({', '.join('?' * len(columns))})", [row.get(c) for c in columns])
    db.close()


def agy_transcript(home: Path, cid: str) -> Path:
    path = home / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")
    return path


def agy_stamp(age_s: float = 0) -> str:
    moment = datetime.fromtimestamp(time.time() - age_s, timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M:%S.%f") + "123+00:00"   # nanosecond fraction, as agy writes


def agy_row(home: Path, cid: str, workspace: Path | None, age_s: float = 0, transcript: bool = True,
            **fields) -> dict:
    if transcript:
        agy_transcript(home, cid)
    uris = [] if workspace is None else [workspace.as_uri()]
    return {"conversation_id": cid, "title": "an agy title", "preview": "a preview",
            "workspace_uris": json.dumps(uris), "last_modified_time": agy_stamp(age_s),
            "parent_conversation_id": "", **fields}


def rows(result: subprocess.CompletedProcess) -> list[str]:
    """The session lines of a one-line-per-session listing, without its heading."""
    assert result.returncode == 0, result.stderr
    listed, _, _ = result.stdout.rpartition("\n\n")
    return listed.splitlines()[1:]


def footer(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stderr
    return " ".join(result.stdout.rpartition("\n\n")[2].splitlines())


def data(env, *args: str, **kwargs) -> dict:
    """The JSON listing of the same arguments."""
    result = env.run("sessions", "--json", *args, **kwargs)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def stub_list(env, *tasks: dict) -> None:
    env.extra["TASKS_STUB_LIST"] = json.dumps(tasks)


def launched(result: subprocess.CompletedProcess) -> dict:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def projects(env, **roots: Path) -> None:
    env.extra["TASKS_STUB_ROOTS"] = json.dumps({prefix: str(root) for prefix, root in roots.items()})


def stub_tasks(env, records: dict[str, dict]) -> None:
    env.extra["TASKS_STUB_SHOW"] = json.dumps(records)


def populate_all(env) -> dict[str, Path]:
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha, display="claude-personal")
    claude_session(env.home / ".claude-work", SID2, beta, display="claude-work")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, alpha, name="codex-personal"),
                                   thread(env.home / ".codex", TID2, alpha, name="codex-archived", archived=1)])
    codex_db(env.home / ".codex-work", [thread(env.home / ".codex-work", TID3, beta, name="codex-work")])
    return {"alpha": alpha, "beta": beta}


def labels(result) -> set[str]:
    return {row.split()[-1] for row in rows(result)}


def strip(text: str) -> str:
    return ANSI.sub("", text)
