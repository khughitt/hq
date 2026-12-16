"""`hq sessions` over synthetic homes under a temp HOME, launching stub `claude`/`codex`
executables that print their argv, cwd and both home variables as JSON."""
import json
import os
import pty
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parent / "hq"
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

def test_homes_json_lists_declared_stores_even_when_absent(tmp_path):
    user_home = tmp_path / "isolated-home"
    user_home.mkdir()
    result = subprocess.run(
        [str(TOOL), "homes", "--json"],
        cwd=tmp_path, env={"PATH": os.environ["PATH"], "HOME": str(user_home)},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    expected = {
        "claude": ("claude-code", "personal", ".claude", {"live": "projects"}),
        "claude-work": ("claude-code", "work", ".claude-work", {"live": "projects"}),
        "codex": ("codex", "personal", ".codex",
                  {"live": "sessions", "archived": "archived_sessions"}),
        "codex-work": ("codex", "work", ".codex-work",
                       {"live": "sessions", "archived": "archived_sessions"}),
        "agy": ("agy", "personal", ".gemini/antigravity-cli", {"live": "brain"}),
        "pi": ("pi", "personal", ".pi/agent", {"live": "sessions"}),
    }
    assert json.loads(result.stdout) == {
        "schema": 1,
        "homes": {
            name: {
                "harness": harness, "profile": profile, "path": str(user_home / path),
                "stores": {kind: str(user_home / path / store) for kind, store in stores.items()},
            }
            for name, (harness, profile, path, stores) in expected.items()
        },
    }


@pytest.mark.parametrize(("harness", "stores", "field"), [
    ("claude", '{ live = "projects" }', "harness"),
    ("codex", '{ live = "sessions" }', "stores"),
    ("pi", '{ live = "sessions", archived = "archived" }', "stores"),
])
def test_homes_json_rejects_invalid_declarations(tmp_path, monkeypatch, capfd, harness, stores, field):
    from hq_cli import cli, homes

    registry = tmp_path / "homes.toml"
    registry.write_text(
        f'schema = 1\n[homes.sample]\nharness = "{harness}"\n'
        f'profile = "personal"\npath = "sample"\nstores = {stores}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(homes, "REGISTRY", registry)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert cli.main(["homes", "--json"]) == 1
    output = capfd.readouterr()
    assert not output.out
    assert f"homes.sample.{field}" in output.err


STUB = """#!{python}
import json, os, sys
print(json.dumps({{"tool": {tool!r}, "argv": sys.argv[1:], "cwd": os.getcwd(),
                  "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR"),
                  "CODEX_HOME": os.environ.get("CODEX_HOME")}}))
"""

# `tasks resolve --stdin` over the project roots in $TASKS_STUB_ROOTS ({"prefix": root});
# a path under <root>/.worktrees/<name> is that worktree. A path containing a word from
# $TASKS_STUB_STATUS ({"word": "ambiguous" | "invalid"}) gets that status; a prefix in
# $TASKS_STUB_COLORS ({"prefix": "#rrggbb"}) carries that colour; $TASKS_STUB_FAIL makes
# the command fail; each call appends its input to $TASKS_STUB_LOG.
TASKS_STUB = """#!{python}
import json, os, sys
if sys.argv[1:] != ["resolve", "--stdin"]:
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
        self.extra: dict[str, str] = {}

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


AGY_COLUMNS = ("conversation_id", "title", "preview", "workspace_uris", "last_modified_time",
               "parent_conversation_id")
AGY_LIVE_EXTRA = ("step_count", "status", "source")   # live columns the adapter ignores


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
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    joined = []
    for line in lines[:-1]:
        if line.startswith("  "):
            joined[-1] += "  " + line.strip()
        elif line.strip():
            joined.append(line)
    return joined


def footer(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[-1]


def launched(result: subprocess.CompletedProcess) -> dict:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


# --- listing --------------------------------------------------------------------------


def test_claude_row_shows_harness_home_id_cwd_and_first_prompt(env):
    project = env.project("alpha")
    history(env.home / ".claude", prompt(SID, project, "first   prompt\nline two"),
            prompt(SID, project, "second prompt"))
    transcript(env.home / ".claude", SID)
    [row] = rows(env.run("sessions"))
    assert row.split()[:3] == ["claude", "personal", SID[:8]]
    assert str(project) in row
    assert "first prompt line two" in row
    assert "second prompt" not in row


def test_claude_transcript_found_under_any_project_directory(env):
    project = env.project("alpha")
    history(env.home / ".claude", prompt(SID, project, "hi"))
    transcript(env.home / ".claude", SID, directory="-somewhere-else")
    assert len(rows(env.run("sessions"))) == 1


def test_claude_work_row(env):
    claude_session(env.home / ".claude-work", SID, env.project("alpha"))
    [row] = rows(env.run("sessions"))
    assert row.split()[:2] == ["claude", "work"]


def test_codex_rows_label_with_name_else_title(env):
    project = env.project("beta")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project, name="Named thread"),
                                   thread(env.home / ".codex", TID2, project, age_s=60, title="Titled  thread")])
    first, second = rows(env.run("sessions"))
    assert first.split()[:3] == ["codex", "personal", TID[-8:]]
    assert "Named thread" in first and "a title" not in first
    assert "Titled thread" in second


def test_codex_short_id_is_the_random_tail_not_the_timestamp_head(env):
    project = env.project("beta")
    twins = ["019e0000-0000-7000-8000-0000000000f1", "019e0000-0000-7000-8000-0000000000f2"]
    codex_db(env.home / ".codex", [thread(env.home / ".codex", tid, project, age_s=i)
                                   for i, tid in enumerate(twins)])
    assert [row.split()[2] for row in rows(env.run("sessions"))] == [tid[-8:] for tid in twins]


def test_codex_work_row(env):
    codex_db(env.home / ".codex-work", [thread(env.home / ".codex-work", TID, env.project("beta"))])
    [row] = rows(env.run("sessions"))
    assert row.split()[:2] == ["codex", "work"]


def test_cwd_under_home_is_shortened(env):
    project = env.home / "src" / "gamma"
    project.mkdir(parents=True)
    claude_session(env.home / ".claude", SID, project)
    [row] = rows(env.run("sessions"))
    assert "~/src/gamma" in row and str(env.home) not in row


def test_newest_first_by_transcript_mtime_and_codex_recency(env):
    project = env.project("alpha")
    # The Claude history timestamp says newest; its transcript mtime (the recency used) says oldest.
    history(env.home / ".claude", prompt(SID, project, "claude old", timestamp=NOW_MS + 10_000))
    transcript(env.home / ".claude", SID, age_s=3600)
    claude_session(env.home / ".claude-work", SID2, project, display="claude new", age_s=0)
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project, age_s=60, name="codex mid")])
    labels = [row.split()[-1] for row in rows(env.run("sessions"))]
    assert labels == ["new", "mid", "old"]


def test_claude_recency_falls_back_to_history_timestamp_when_stat_fails(tmp_path):
    sys.path.insert(0, str(TOOL.parent))
    from harness_stores import claude as sessions
    assert sessions.claude_recency_ms(tmp_path / "gone.jsonl", 1234) == 1234
    present = tmp_path / "here.jsonl"
    present.write_text("")
    os.utime(present, (100, 100))
    assert sessions.claude_recency_ms(present, 1234) == 100_000


def test_default_limit_is_20_and_n_changes_it(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", f"019e0000-0000-7000-8000-{i:012d}", project,
                                          age_s=i) for i in range(25)])
    result = env.run("sessions")
    assert len(rows(result)) == 20
    assert footer(result).startswith("20 of 25 shown")
    assert len(rows(env.run("sessions", "-n", "3"))) == 3


def test_missing_cwd_is_listed_and_marked(env):
    gone = env.root / "removed-worktree"
    claude_session(env.home / ".claude", SID, gone)
    [row] = rows(env.run("sessions"))
    assert "cwd missing" in row


def test_session_rows_reflow_on_a_narrow_terminal(env):
    alpha = env.project("alpha")
    projects(env, alpha=alpha)
    claude_session(env.home / ".claude", SID, alpha, display="A wide 漢字 preview")
    plain = env.run("sessions", "--color", "never", COLUMNS="30").stdout
    painted = env.run("sessions", "--color", "always", COLUMNS="30").stdout
    assert strip(painted) == plain
    assert "claude" in plain and "preview" in plain
    assert all(len(line) + sum(ch in "漢字" for ch in line) <= 30
               for line in plain.splitlines()[:-1])


def test_long_label_is_trimmed(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"), display="x" * 200)
    [row] = rows(env.run("sessions"))
    assert "x" * 61 not in row and "x" * 50 in row


# --- project names ----------------------------------------------------------------------


def projects(env, **roots: Path) -> None:
    env.extra["TASKS_STUB_ROOTS"] = json.dumps({prefix: str(root) for prefix, root in roots.items()})


def place(row: str) -> str:
    """The place column: the fifth whitespace-separated field."""
    return row.split()[4]


def test_cwd_in_a_project_shows_its_prefix(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    [row] = rows(env.run("sessions"))
    assert place(row) == "al" and str(alpha) not in row


def test_cwd_below_a_project_root_shows_the_relative_path(env):
    alpha = env.project("alpha")
    (alpha / "sub" / "dir").mkdir(parents=True)
    claude_session(env.home / ".claude", SID, alpha / "sub" / "dir")
    projects(env, al=alpha)
    [row] = rows(env.run("sessions"))
    assert place(row) == "al/sub/dir"


def test_cwd_in_a_worktree_shows_prefix_at_worktree(env):
    alpha = env.project("alpha")
    (alpha / ".worktrees" / "feature" / "src").mkdir(parents=True)
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / "feature", display="top")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, alpha / ".worktrees" / "feature" / "src",
                                          age_s=60, name="below")])
    projects(env, al=alpha)
    result = env.run("sessions")
    assert {row.split()[-1]: place(row) for row in rows(result)} == {"top": "al@feature", "below": "al@feature/src"}


def test_removed_worktree_keeps_its_name_and_is_marked_missing(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / "gone")
    projects(env, al=alpha)
    [row] = rows(env.run("sessions"))
    assert "al@gone (cwd missing)" in row


def test_cwd_outside_every_project_keeps_its_path(env):
    alpha, beta = env.project("alpha"), env.home / "src" / "beta"
    beta.mkdir(parents=True)
    claude_session(env.home / ".claude", SID, beta)
    projects(env, al=alpha)
    result = env.run("sessions")
    [row] = rows(result)
    assert place(row) == "~/src/beta" and "unresolved" not in footer(result)


def test_worktree_storage_directory_is_named_as_such(env):
    alpha = env.project("alpha")
    (alpha / ".worktrees").mkdir()
    claude_session(env.home / ".claude", SID, alpha / ".worktrees")
    projects(env, al=alpha)
    [row] = rows(env.run("sessions"))
    assert place(row) == "al/.worktrees"


def test_ambiguous_cwd_keeps_its_path(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    env.extra["TASKS_STUB_STATUS"] = json.dumps({"alpha": "ambiguous"})
    result = env.run("sessions")
    [row] = rows(result)
    assert place(row) == str(alpha) and "unresolved" not in footer(result)


def test_invalid_path_keeps_its_path_and_is_counted(env):
    """tasks answers `invalid` for one path it cannot read (permission, a stale mount);
    that row keeps its path and the footer counts it, and the rest still list."""
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha)
    claude_session(env.home / ".claude", SID2, beta, age_s=60)
    projects(env, al=alpha, be=beta)
    env.extra["TASKS_STUB_STATUS"] = json.dumps({"/alpha": "invalid"})
    result = env.run("sessions")
    assert [place(row) for row in rows(result)] == [str(alpha), "be"]
    assert "unresolved cwds: 1" in footer(result)
    assert "unresolved" not in footer(env.run("sessions", "-n", "1", "--home", "work"))


def test_source_text_cannot_carry_terminal_escapes_or_surrogates(env):
    """A prompt holding an escape sequence or a session id holding a lone surrogate prints
    with `?` in their place, so neither reaches the terminal or breaks a UTF-8 stream."""
    alpha = env.project("alpha")
    history(env.home / ".claude", '{"display": "red \\u001b[31m text", "timestamp": %d, "project": "%s",'
            ' "sessionId": "ab\\udcffcdefgh"}' % (NOW_MS, alpha))
    transcript(env.home / ".claude", "ab\udcffcdefgh")
    result = env.run("sessions", "--color", "never", PYTHONIOENCODING="utf-8")
    [row] = rows(result)
    assert "\x1b" not in result.stdout
    assert row.split()[2] == "ab?cdefg" and row.endswith("red ?[31m text")


def test_resolved_worktree_and_relpath_cannot_carry_controls(env):
    """A directory name under a project reaches the place column through tasks' answer."""
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / "w\x1b]0;t\x07" / "a\tb\u009b2J")
    projects(env, al=alpha)
    result = env.run("sessions", "--color", "always", PYTHONIOENCODING="utf-8")
    [row] = rows(result)
    assert strip(row).split()[4] == "al@w?]0;t?/a?b?2J"
    assert "\x07" not in result.stdout and "\t" not in result.stdout and "\u009b" not in result.stdout


def test_label_c1_controls_print_as_replacements(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"), display="clear \u009b2J \u009d0;x")
    [row] = rows(env.run("sessions", PYTHONIOENCODING="utf-8"))
    assert row.endswith("clear ?2J ?0;x")


def test_unresolved_cwds_count_once_each_across_causes(env):
    """Two rows in one unreadable cwd count once; an unsendable cwd adds one more."""
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha)
    claude_session(env.home / ".claude-work", SID2, alpha, age_s=60)
    history(env.home / ".claude", '{"display": "odd", "timestamp": %d, "project": "%s/x\\udcff", "sessionId": "%s"}'
            % (NOW_MS, beta, "cccccccc-3333-4333-8333-000000000003"))
    transcript(env.home / ".claude", "cccccccc-3333-4333-8333-000000000003", age_s=120)
    projects(env, al=alpha, be=beta)
    env.extra["TASKS_STUB_STATUS"] = json.dumps({"/alpha": "invalid"})
    result = env.run("sessions", PYTHONIOENCODING="utf-8")
    assert len(rows(result)) == 3
    assert "unresolved cwds: 2" in footer(result)


def test_cwd_with_a_line_break_keeps_its_path_and_is_counted(env):
    """One stdin line per cwd: a line break would split it, so it is not sent."""
    alpha = env.project("alpha")
    history(env.home / ".claude", prompt(SID, alpha / "a\nb", "newline"),
            prompt(SID2, alpha / "c\rd", "return"))
    transcript(env.home / ".claude", SID)
    transcript(env.home / ".claude", SID2)
    projects(env, al=alpha)
    result = env.run("sessions")
    assert len(rows(result)) == 2 and "Traceback" not in result.stderr
    assert "unresolved cwds: 2" in footer(result)
    assert "al/" not in result.stdout


def test_storage_row_with_a_relpath_is_an_error(env):
    """The contract leaves relpath empty when a storage match names no worktree."""
    sys.path.insert(0, str(TOOL.parent))
    from hq_cli import projects as hq_projects
    row = {"prefix": "hq", "via": "storage", "location": "/x/.worktrees", "relpath": "y"}
    with pytest.raises(hq_projects.ProjectError):
        hq_projects.place(row)
    assert hq_projects.place({**row, "relpath": ""}) == hq_projects.Place("hq", None, ".worktrees", None)


def test_unknown_resolve_status_is_an_error(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    env.extra["TASKS_STUB_STATUS"] = json.dumps({"/alpha": "surprising"})
    result = env.run("sessions")
    assert result.returncode != 0
    assert "tasks resolve" in result.stderr and "surprising" in result.stderr
    assert "Traceback" not in result.stderr


def test_lone_surrogates_print_as_replacements_and_the_cwd_is_counted(env):
    """A \\udcXX escape in a history line decodes to a lone surrogate, which no UTF-8
    stream can carry: the cwd is not sent to tasks, and both columns print `?` for it."""
    alpha = env.project("alpha")
    history(env.home / ".claude", '{"display": "odd \\udcff prompt", "timestamp": %d, "project": "%s/x\\udcff",'
            ' "sessionId": "%s"}' % (NOW_MS, alpha, SID))
    transcript(env.home / ".claude", SID)
    projects(env, al=alpha)
    result = env.run("sessions", PYTHONIOENCODING="utf-8")
    [row] = rows(result)
    assert f"{alpha}/x? (cwd missing)" in row and row.endswith("odd ? prompt")
    assert "unresolved cwds: 1" in footer(result)


def test_failing_tasks_resolve_is_an_error(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    result = env.run("sessions", TASKS_STUB_FAIL="1")
    assert result.returncode != 0
    assert "tasks resolve" in result.stderr and "broken registry" in result.stderr
    assert "Traceback" not in result.stderr


def test_missing_tasks_cli_is_an_error(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    (env.bin / "tasks").unlink()
    result = env.run("sessions")
    assert result.returncode != 0
    assert "tasks" in result.stderr and "PATH" in result.stderr
    assert "Traceback" not in result.stderr


def test_one_resolve_call_for_the_shown_rows_only(env, tmp_path):
    alpha, beta = env.project("alpha"), env.project("beta")
    for n in range(4):
        history(env.home / ".claude", prompt(f"aaaaaaaa-1111-4111-8111-00000000000{n}", alpha if n % 2 else beta, "x"))
        transcript(env.home / ".claude", f"aaaaaaaa-1111-4111-8111-00000000000{n}", age_s=n * 60)
    log = tmp_path / "resolve.log"
    rows(env.run("sessions", "-n", "1", TASKS_STUB_LOG=str(log)))
    assert [json.loads(line) for line in log.read_text().splitlines()] == [[str(beta)]]


def test_no_rows_needs_no_resolve(env):
    (env.bin / "tasks").unlink()
    assert rows(env.run("sessions")) == []


def test_launch_uses_the_cwd_not_the_project_name(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    assert launched(env.run("sessions", "-i", input="1\n"))["cwd"] == str(alpha)


# --- visibility and filters -------------------------------------------------------------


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


def test_default_shows_every_home_and_hides_archived(env):
    populate_all(env)
    assert labels(env.run("sessions")) == {"claude-personal", "claude-work", "codex-personal", "codex-work"}


def test_filter_harness(env):
    populate_all(env)
    assert labels(env.run("sessions", "--harness", "claude")) == {"claude-personal", "claude-work"}
    assert labels(env.run("sessions", "--harness", "codex")) == {"codex-personal", "codex-work"}


def test_filter_home(env):
    populate_all(env)
    assert labels(env.run("sessions", "--home", "work")) == {"claude-work", "codex-work"}
    assert labels(env.run("sessions", "--home", "personal")) == {"claude-personal", "codex-personal"}


def test_archived_flag_shows_archived_codex_threads(env):
    populate_all(env)
    assert "codex-archived" in labels(env.run("sessions", "--archived"))


def test_archived_listing_survives_out_of_range_recency_and_resumes_row(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [
        thread(env.home / ".codex", TID, project, age_s=120, name="ordinary-row"),
        thread(env.home / ".codex", TID2, project, archived=1, recency_at_ms=-62167219200000, name="bad-stamp"),
    ])
    plain = env.run("sessions", "--archived", "--color", "never")
    assert plain.returncode == 0, plain.stderr
    assert "Traceback" not in plain.stderr
    first, second = rows(plain)
    assert first.split()[:4] == ["codex", "personal", TID[-8:], "2m"]
    assert first.endswith("ordinary-row")
    assert second.split()[:4] == ["codex", "personal", TID2[-8:], "unknown"]
    assert second.endswith("bad-stamp")
    assert footer(plain).startswith("2 of 2 shown")
    painted = env.run("sessions", "--archived", "--color", "always", COLORTERM="truecolor")
    assert painted.returncode == 0, painted.stderr
    assert strip(painted.stdout) == plain.stdout
    resumed = launched(env.run("sessions", "--archived", "-i", input="2\n"))
    assert resumed["tool"] == "codex" and TID2 in resumed["argv"] and resumed["cwd"] == str(project)


def test_age_formats_valid_and_out_of_range_timestamps():
    from hq_cli import cli

    now_ms = 1_760_000_000_000
    assert cli.age(now_ms - 5_000, now_ms) == "now"
    assert cli.age(now_ms - 5 * 60_000, now_ms) == "5m"
    assert cli.age(now_ms - 2 * 3_600_000, now_ms) == "2h"
    assert cli.age(now_ms - 3 * 86_400_000, now_ms) == "3d"
    assert cli.age(0, now_ms) == datetime.fromtimestamp(0).strftime("%Y-%m-%d")
    assert cli.age(-62167219200000, now_ms) == "unknown"
    assert cli.age(-10**20, now_ms) == "unknown"


def test_empty_preview_codex_rows_stay_hidden_and_uncounted(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [
        thread(env.home / ".codex", TID, project, preview=""),
        thread(env.home / ".codex", TID2, project, preview="", source="exec"),
        thread(env.home / ".codex", TID3, project, preview="", rollout=False),
    ])
    result = env.run("sessions", "--archived")
    assert rows(result) == []
    assert "codex 0 non-interactive, 0 transcript gone" in footer(result)


def test_archived_codex_rows_are_counted_only_with_archived(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project, archived=1, source="exec"),
                                   thread(env.home / ".codex", TID2, project, archived=1, rollout=False)])
    assert "codex 0 non-interactive, 0 transcript gone" in footer(env.run("sessions"))
    assert "codex 1 non-interactive, 1 transcript gone" in footer(env.run("sessions", "--archived"))


def test_here_keeps_sessions_inside_the_checkout_and_its_worktrees(env):
    checkout = env.project("repo")
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)
    linked = env.root / "elsewhere" / "wt"
    subprocess.run([*git, "worktree", "add", "-q", str(linked)], check=True)
    sub = checkout / "sub"
    sub.mkdir()
    claude_session(env.home / ".claude", SID, sub, display="in-checkout")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, linked, name="in-worktree"),
                                   thread(env.home / ".codex", TID2, env.project("other"), name="outside")])
    assert labels(env.run("sessions", "--here", cwd=sub)) == {"in-checkout", "in-worktree"}
    assert labels(env.run("sessions", "--here", cwd=linked)) == {"in-checkout", "in-worktree"}
    assert labels(env.run("sessions")) == {"in-checkout", "in-worktree", "outside"}


def test_here_follows_symlinks_and_removed_worktrees_and_skips_siblings(env):
    storage = env.root / "storage" / ".worktrees"
    storage.mkdir(parents=True)
    checkout = env.project("repo")
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)
    (checkout / ".worktrees").symlink_to(storage)
    alias = env.root / "alias"
    alias.symlink_to(checkout)
    sibling = env.project("repo2")
    codex_db(env.home / ".codex", [
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000c1", alias, name="via-alias"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000c2", storage / "gone", name="removed-real"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000c3", alias / ".worktrees" / "gone2",
               name="removed-via-alias"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000c4", sibling, name="sibling"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000c5", Path(f"{checkout}/../repo2"),
               name="dotdot-sibling"),
    ])
    assert labels(env.run("sessions", "--here", cwd=checkout)) == {"via-alias", "removed-real",
                                                                    "removed-via-alias"}


def test_here_outside_a_checkout_is_an_error(env):
    result = env.run("sessions", "--here")
    assert result.returncode != 0
    assert "--here" in result.stderr


# --- footer -------------------------------------------------------------------------------


def test_footer_counts_skipped_history_lines_apart_from_excluded_sessions(env):
    project = env.project("alpha")
    claude_session(env.home / ".claude", SID, project)
    history(env.home / ".claude", prompt(None, project, "old line"), prompt(None, project, "older"),
            "{not json", '["a list"]')
    history(env.home / ".claude-work", prompt(SID2, project, "pruned"))   # no transcript
    codex_db(env.home / ".codex", [
        thread(env.home / ".codex", TID, project),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000e1", project, source="exec"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000e2", project,
               source='{"subagent":"review"}', thread_source="subagent"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000e3", project, thread_source="subagent"),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000e4", project, source="vscode",
               thread_source=None),
        thread(env.home / ".codex", "019e0000-0000-7000-8000-0000000000e5", project, rollout=False),
    ])
    result = env.run("sessions")
    assert len(rows(result)) == 3
    line = footer(result)
    assert "skipped claude history lines: 2 without sessionId, 2 malformed" in line
    assert "excluded: claude 1 transcript gone; codex 3 non-interactive, 1 transcript gone" in line
    assert "subagent" not in line and "SDK" not in line


def test_footer_counts_only_selected_harness(env):
    populate_all(env)
    line = footer(env.run("sessions", "--harness", "codex"))
    assert "claude" not in line
    assert "codex 0 non-interactive, 0 transcript gone" in line


def test_absent_home_is_named_not_an_error(env):
    shutil.rmtree(env.home / ".codex-work")
    result = env.run("sessions")
    assert "absent: codex-work" in footer(result)


def test_line_separator_inside_a_prompt_keeps_the_line_whole(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"), display="before\u2028after")
    result = env.run("sessions")
    assert len(rows(result)) == 1
    assert "0 without sessionId, 0 malformed" in footer(result)


def test_blank_history_lines_are_skipped_not_malformed(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    history(env.home / ".claude", "", "   ", "\t")
    result = env.run("sessions")
    assert len(rows(result)) == 1
    assert "0 without sessionId, 0 malformed" in footer(result)


def test_claude_relative_project_is_a_malformed_line(env):
    history(env.home / ".claude", {"display": "x", "timestamp": NOW_MS, "project": "rel/dir", "sessionId": SID})
    transcript(env.home / ".claude", SID)
    result = env.run("sessions")
    assert rows(result) == []
    assert "0 without sessionId, 1 malformed" in footer(result)


def test_codex_rollout_that_is_a_directory_counts_as_gone(env):
    row = thread(env.home / ".codex", TID, env.project("beta"), rollout=False)
    Path(row["rollout_path"]).mkdir(parents=True)
    codex_db(env.home / ".codex", [row])
    assert "codex 0 non-interactive, 1 transcript gone" in footer(env.run("sessions"))


def test_listing_survives_a_closed_pipe(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", f"019e0000-0000-7000-8000-{i:012d}", project,
                                          age_s=i, title="t" * 50) for i in range(3000)])
    proc = subprocess.Popen([sys.executable, str(TOOL), "sessions", "-n", "3000"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env={"HOME": str(env.home), "PATH": str(env.bin)})
    proc.stdout.readline()
    proc.stdout.close()
    stderr = proc.stderr.read().decode()
    proc.wait()
    assert "Traceback" not in stderr


def run_closed(env, *args: str, input: str | None = None) -> subprocess.CompletedProcess:
    """Run with stdout a pipe whose reader closed before anything was written."""
    read, write = os.pipe()
    os.close(read)
    try:
        return subprocess.run([sys.executable, str(TOOL), *args], stdout=write, stderr=subprocess.PIPE,
                              input=input, text=True, env={"HOME": str(env.home), "PATH": str(env.bin)})
    finally:
        os.close(write)


def test_short_listing_into_a_closed_pipe_exits_quietly(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    result = run_closed(env, "sessions")
    assert result.returncode == 0 and result.stderr == ""


def test_pick_into_a_closed_pipe_fails_and_says_nothing_launched(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    result = run_closed(env, "sessions", "-i", input="1\n")
    assert result.returncode == 1
    assert "nothing launched" in result.stderr


def test_bad_answer_after_rows_into_a_closed_pipe_exits_1_without_a_traceback(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    result = run_closed(env, "sessions", "-i", input="x\n")
    assert result.returncode == 1
    assert "no session picked" in result.stderr
    assert "Traceback" not in result.stderr


def test_closed_stderr_keeps_the_rows_and_launches_nothing(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    read, write = os.pipe()
    os.close(read)
    try:
        result = subprocess.run([sys.executable, str(TOOL), "sessions", "-i"], stdout=subprocess.PIPE,
                                stderr=write, input="1\n", text=True,
                                env={"HOME": str(env.home), "PATH": str(env.bin)})
    finally:
        os.close(write)
    assert result.returncode == 1
    assert SID[:8] in result.stdout
    assert '"tool"' not in result.stdout


def test_listing_into_a_closed_socket_exits_quietly(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    ours, theirs = socket.socketpair()
    ours.close()
    try:
        result = subprocess.run([sys.executable, str(TOOL), "sessions"], stdout=theirs.fileno(),
                                stderr=subprocess.PIPE, text=True,
                                env={"HOME": str(env.home), "PATH": str(env.bin)})
    finally:
        theirs.close()
    assert result.returncode == 0 and result.stderr == ""


def test_fzf_pick_into_a_closed_socket_refuses_before_launch(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    marker = env.root / "launched"
    env.script("claude", f"#!{sys.executable}\nopen({str(marker)!r}, 'w').close()\n")
    ours, theirs = socket.socketpair()
    ours.close()
    try:
        result = subprocess.run([sys.executable, str(TOOL), "sessions", "-i"], stdout=theirs.fileno(),
                                stderr=subprocess.PIPE, text=True,
                                env={"HOME": str(env.home), "PATH": str(env.bin), "FZF_PICK": "1"})
    finally:
        theirs.close()
    assert result.returncode == 1
    assert "nothing launched" in result.stderr
    assert not marker.exists()


def test_listing_into_a_socket_whose_reader_shut_down_reading_exits_quietly(env):
    """poll shows nothing for a peer's SHUT_RD, yet the write fails with EPIPE."""
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    ours, theirs = socket.socketpair()
    ours.shutdown(socket.SHUT_RD)
    try:
        result = subprocess.run([sys.executable, str(TOOL), "sessions"], stdout=theirs.fileno(),
                                stderr=subprocess.PIPE, text=True,
                                env={"HOME": str(env.home), "PATH": str(env.bin)})
    finally:
        theirs.close()
        ours.close()
    assert result.returncode == 0 and result.stderr == ""


def test_fzf_pick_into_a_socket_whose_reader_shut_down_reading_refuses_before_launch(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    marker = env.root / "launched"
    env.script("claude", f"#!{sys.executable}\nopen({str(marker)!r}, 'w').close()\n")
    ours, theirs = socket.socketpair()
    ours.shutdown(socket.SHUT_RD)
    try:
        result = subprocess.run([sys.executable, str(TOOL), "sessions", "-i"], stdout=theirs.fileno(),
                                stderr=subprocess.PIPE, text=True,
                                env={"HOME": str(env.home), "PATH": str(env.bin), "FZF_PICK": "1"})
    finally:
        theirs.close()
        ours.close()
    assert result.returncode == 1
    assert "nothing launched" in result.stderr
    assert not marker.exists()


def test_a_live_socket_is_not_broken():
    """The zero-length probe sends nothing to a reader that is still there."""
    from hq_cli import cli
    ours, theirs = socket.socketpair()
    try:
        with theirs.makefile("w") as stream:
            assert not cli.broken(stream)
        ours.setblocking(False)
        with pytest.raises(BlockingIOError):
            ours.recv(1)
    finally:
        theirs.close()
        ours.close()


def test_error_with_stderr_closed_at_startup_still_exits_1(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    result = subprocess.run([sys.executable, str(TOOL), "sessions", "-i"], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, input="x\n", text=True, env={"HOME": str(env.home), "PATH": str(env.bin)},
                            preexec_fn=lambda: os.close(2))
    assert result.returncode == 1
    assert "hq: no session picked" in result.stdout   # print(file=None) falls back to stdout


def test_fzf_pick_into_a_closed_pipe_refuses_before_launch(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    marker = env.root / "launched"
    env.script("claude", f"#!{sys.executable}\nopen({str(marker)!r}, 'w').close()\n")
    read, write = os.pipe()
    os.close(read)
    try:
        result = subprocess.run([sys.executable, str(TOOL), "sessions", "-i"], stdout=write,
                                stderr=subprocess.PIPE, text=True,
                                env={"HOME": str(env.home), "PATH": str(env.bin), "FZF_PICK": "1"})
    finally:
        os.close(write)
    assert result.returncode == 1
    assert "nothing launched" in result.stderr
    assert not marker.exists()


# --- fail early ---------------------------------------------------------------------------


def test_missing_codex_state_db_is_an_error_naming_the_file(env):
    (env.home / ".codex" / "state_5.sqlite").unlink()
    result = env.run("sessions")
    assert result.returncode != 0
    assert str(env.home / ".codex" / "state_5.sqlite") in result.stderr


@pytest.mark.parametrize("column", ["recency_at_ms", "thread_source", "rollout_path"])
def test_codex_schema_drift_is_an_error_naming_the_file(env, column):
    codex_db(env.home / ".codex", [], drop=column)
    result = env.run("sessions")
    assert result.returncode != 0
    assert str(env.home / ".codex" / "state_5.sqlite") in result.stderr
    assert column in result.stderr


@pytest.mark.parametrize("field,value", [("cwd", None), ("cwd", "relative/dir"), ("rollout_path", None),
                                         ("rollout_path", "sessions/r.jsonl"), ("recency_at_ms", "soon"),
                                         ("id", None), ("source", None)])
def test_codex_unexpected_value_is_an_error_naming_the_file(env, field, value):
    row = thread(env.home / ".codex", TID, env.project("beta"))
    codex_db(env.home / ".codex", [{**row, field: value}])
    result = env.run("sessions")
    assert result.returncode != 0
    assert str(env.home / ".codex" / "state_5.sqlite") in result.stderr and field in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("value", [None, 2, "1"])
def test_codex_unexpected_archived_value_is_an_error_under_archived(env, value):
    row = thread(env.home / ".codex", TID, env.project("beta"))
    codex_db(env.home / ".codex", [{**row, "archived": value}])
    result = env.run("sessions", "--archived")
    assert result.returncode != 0
    assert str(env.home / ".codex" / "state_5.sqlite") in result.stderr and "archived" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable files")
def test_unreadable_claude_history_is_an_error_naming_the_file(env):
    path = env.home / ".claude" / "history.jsonl"
    path.chmod(0)
    result = env.run("sessions")
    assert result.returncode != 0
    assert str(path) in result.stderr and "Traceback" not in result.stderr


def test_missing_claude_history_is_an_error_naming_the_file(env):
    (env.home / ".claude-work" / "history.jsonl").unlink()
    result = env.run("sessions")
    assert result.returncode != 0
    assert str(env.home / ".claude-work" / "history.jsonl") in result.stderr


# --- launch -------------------------------------------------------------------------------


def test_launch_claude_personal_unsets_both_home_variables(env):
    project = env.project("alpha")
    claude_session(env.home / ".claude", SID, project)
    result = env.run("sessions", "-i", input="1\n", CLAUDE_CONFIG_DIR="/x", CODEX_HOME="/y")
    assert launched(result) == {"tool": "claude", "argv": ["--dangerously-skip-permissions", "--resume", SID],
                                "cwd": str(project), "CLAUDE_CONFIG_DIR": None, "CODEX_HOME": None}


def test_launch_claude_work_sets_claude_config_dir(env):
    project = env.project("alpha")
    claude_session(env.home / ".claude-work", SID, project)
    out = launched(env.run("sessions", "-i", input="1\n"))
    assert out["argv"] == ["--dangerously-skip-permissions", "--resume", SID]
    assert out["CLAUDE_CONFIG_DIR"] == str(env.home / ".claude-work")
    assert out["cwd"] == str(project)


@pytest.mark.parametrize("work", [False, True])
@pytest.mark.parametrize("setting", ["", "0", "1"])
def test_launch_scope_keeps_the_selected_claude_home(env, work, setting):
    project = env.project("alpha")
    selected = env.home / (".claude-work" if work else ".claude")
    claude_session(selected, SID, project)
    marker = env.root / "scoped"
    env.script("host-budget", f"""#!{sys.executable}
import os, pathlib, sys
assert sys.argv[1:4] == ["session", "--", "claude"]
pathlib.Path({str(marker)!r}).touch()
os.execvp(sys.argv[3], sys.argv[3:])
""")
    result = env.run("sessions", "-i", input="1\n", HOSTKIT_AGENT_SESSIONS=setting)
    out = launched(result)
    assert out["argv"] == ["--dangerously-skip-permissions", "--resume", SID]
    assert out["cwd"] == str(project)
    assert out["CLAUDE_CONFIG_DIR"] == (str(selected) if work else None)
    assert marker.exists() == (setting == "1")


def test_launch_scope_refusal_never_falls_through(env):
    claude_session(env.home / ".claude-work", SID, env.project("alpha"))
    result = env.run("sessions", "-i", input="1\n", HOSTKIT_AGENT_SESSIONS="1")
    assert result.returncode != 0
    assert "host-budget" in result.stderr
    env.script("host-budget", f"#!{sys.executable}\nraise SystemExit(7)\n")
    result = env.run("sessions", "-i", input="1\n", HOSTKIT_AGENT_SESSIONS="1")
    assert result.returncode == 7
    assert '"tool": "claude"' not in result.stdout
    result = env.run("sessions", "-i", input="1\n", HOSTKIT_AGENT_SESSIONS="typo")
    assert result.returncode != 0
    assert "HOSTKIT_AGENT_SESSIONS" in result.stderr


def test_launch_claude_work_keeps_the_callers_codex_home(env):
    claude_session(env.home / ".claude-work", SID, env.project("alpha"))
    out = launched(env.run("sessions", "-i", input="1\n", CODEX_HOME="/y"))
    assert out["CLAUDE_CONFIG_DIR"] == str(env.home / ".claude-work")
    assert out["CODEX_HOME"] == "/y"


def test_launch_codex_personal_puts_flags_before_resume(env):
    project = env.project("beta")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project)])
    result = env.run("sessions", "-i", input="1\n", CLAUDE_CONFIG_DIR="/x", CODEX_HOME="/y")
    assert launched(result) == {"tool": "codex",
                                "argv": ["--no-daemon", "--dangerously-bypass-approvals-and-sandbox", "resume", TID],
                                "cwd": str(project), "CLAUDE_CONFIG_DIR": None, "CODEX_HOME": None}


def test_enrolled_resume_checks_recorded_workspace_before_native_launch(env):
    project = env.project("beta")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project)])
    config = env.home / ".config/tasks"
    config.mkdir(parents=True, exist_ok=True)
    (config / "records-route.enrolled").write_text("1\n")
    env.script("ops-policy", f"""#!{sys.executable}
import sys
assert sys.argv[1:4] == ["route-resume", {str(project)!r}, "codex"]
assert sys.argv[-2:] == ["resume", {TID!r}]
sys.exit("Records are on Titan. Start the project session there.")
""")
    result = env.run("sessions", "-i", input="1\n", XDG_CONFIG_HOME=str(config.parent))
    assert result.returncode != 0, result
    assert "Records are on Titan" in result.stderr
    assert '"tool": "codex"' not in result.stdout


def test_launch_codex_work_sets_codex_home(env):
    project = env.project("beta")
    codex_db(env.home / ".codex-work", [thread(env.home / ".codex-work", TID, project)])
    out = launched(env.run("sessions", "-i", input="1\n"))
    assert out["argv"] == ["--no-daemon", "--dangerously-bypass-approvals-and-sandbox", "resume", TID]
    assert out["CODEX_HOME"] == str(env.home / ".codex-work")


def test_launch_codex_work_keeps_the_callers_claude_config_dir(env):
    codex_db(env.home / ".codex-work", [thread(env.home / ".codex-work", TID, env.project("beta"))])
    out = launched(env.run("sessions", "-i", input="1\n", CLAUDE_CONFIG_DIR="/x"))
    assert out["CODEX_HOME"] == str(env.home / ".codex-work")
    assert out["CLAUDE_CONFIG_DIR"] == "/x"


def test_numbered_prompt_picks_by_row_number(env):
    populate_all(env)
    listing = rows(env.run("sessions"))
    second = listing[1].split()
    out = launched(env.run("sessions", "-i", input="2\n"))
    assert out["tool"] == second[0]
    assert any(second[2] in arg for arg in out["argv"])


@pytest.mark.parametrize("answer", ["", "0", "9", "x"])
def test_numbered_prompt_refuses_bad_answers(env, answer):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    result = env.run("sessions", "-i", input=answer + "\n")
    assert result.returncode != 0
    assert '"tool"' not in result.stdout


def test_fzf_picks_when_on_path(env):
    populate_all(env)
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    listing = rows(env.run("sessions"))
    third = listing[2].split()
    out = launched(env.run("sessions", "-i", FZF_PICK="3"))
    assert out["tool"] == third[0]
    assert any(third[2] in arg for arg in out["argv"])


def test_fzf_cancel_launches_nothing(env):
    populate_all(env)
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    result = env.run("sessions", "-i")
    assert result.returncode != 0
    assert '"tool"' not in result.stdout


def test_launch_refuses_missing_cwd(env):
    gone = env.root / "removed"
    claude_session(env.home / ".claude", SID, gone)
    result = env.run("sessions", "-i", input="1\n")
    assert result.returncode != 0
    assert str(gone) in result.stderr
    assert '"tool"' not in result.stdout


def test_launch_refuses_claude_transcript_gone_after_listing(env):
    path = claude_session(env.home / ".claude", SID, env.project("alpha"))
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    result = env.run("sessions", "-i", FZF_PICK="1", FZF_DELETE=str(path))
    assert result.returncode != 0
    assert str(path) in result.stderr
    assert '"tool"' not in result.stdout


def test_launch_refuses_codex_rollout_gone_after_listing(env):
    row = thread(env.home / ".codex", TID, env.project("beta"))
    codex_db(env.home / ".codex", [row])
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    result = env.run("sessions", "-i", FZF_PICK="1", FZF_DELETE=row["rollout_path"])
    assert result.returncode != 0
    assert row["rollout_path"] in result.stderr
    assert '"tool"' not in result.stdout


def test_home_missing_from_launch_config_is_an_error(env, tmp_path):
    config = tmp_path / "launch.toml"
    config.write_text('[homes.claude]\nflags = []\n')
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, env.project("beta"))])
    result = env.run("sessions", "-i", input="1\n", HQ_CONFIG=str(config))
    assert result.returncode != 0
    assert "codex" in result.stderr and str(config) in result.stderr
    assert '"tool"' not in result.stdout


def test_tracked_launch_config_matches_the_users_aliases():
    import tomllib
    data = tomllib.loads((TOOL.parent / "hq.toml").read_text())
    claude = ["--dangerously-skip-permissions"]
    codex = ["--no-daemon", "--dangerously-bypass-approvals-and-sandbox"]
    assert {home: entry["flags"] for home, entry in data["homes"].items()} == {
        "claude": claude, "claude-work": claude, "codex": codex, "codex-work": codex,
        "agy": ["--dangerously-skip-permissions"], "pi": [], "crush": [], "opencode": []}


# --- agy ----------------------------------------------------------------------------------


def test_agy_row_shows_harness_cwd_and_title(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("alpha")
    agy_db(home, [agy_row(home, AID, project)])
    [row] = rows(env.run("sessions", "--harness", "agy"))
    assert row.split()[:3] == ["agy", "personal", AID[:8]]
    assert str(project) in row and row.endswith("an agy title")


def test_agy_label_falls_back_to_preview(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("alpha")
    agy_db(home, [agy_row(home, AID, project, title="", preview="first words")])
    assert rows(env.run("sessions", "--harness", "agy"))[0].endswith("first words")


def test_agy_subagent_rows_are_counted_non_interactive(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("alpha")
    agy_db(home, [agy_row(home, AID, project), agy_row(home, AID2, project, parent_conversation_id=AID)])
    result = env.run("sessions", "--harness", "agy")
    assert len(rows(result)) == 1
    assert "agy 1 non-interactive, 0 transcript gone, 0 no workspace" in footer(result)


def test_agy_row_without_transcript_is_counted_gone(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("alpha")
    agy_db(home, [agy_row(home, AID, project, transcript=False)])
    result = env.run("sessions", "--harness", "agy")
    assert rows(result) == []
    assert "agy 0 non-interactive, 1 transcript gone, 0 no workspace" in footer(result)


def test_agy_workspace_uri_is_percent_decoded(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("my proj")
    row = agy_row(home, AID, project)
    row["workspace_uris"] = json.dumps([f"file://{str(project).replace(' ', '%20')}"])
    assert "%20" in row["workspace_uris"]
    agy_db(home, [row])
    assert str(project) in rows(env.run("sessions", "--harness", "agy"))[0]


def test_agy_empty_string_workspace_is_no_workspace(env):
    """agy writes workspace_uris = '' (not '[]') for a session started with no workspace;
    its SessionStart payload then has no workspacePaths."""
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("alpha")
    agy_db(home, [agy_row(home, AID, None, workspace_uris=""), agy_row(home, AID2, project)])
    result = env.run("sessions", "--harness", "agy")
    assert result.returncode == 0, result.stderr
    assert len(rows(result)) == 1
    assert "agy 0 non-interactive, 0 transcript gone, 1 no workspace" in footer(result)


def test_agy_row_without_workspace_is_excluded_and_never_matches_here(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("alpha")
    agy_db(home, [agy_row(home, AID, None), agy_row(home, AID2, project)])
    result = env.run("sessions", "--harness", "agy")
    assert len(rows(result)) == 1
    assert "agy 0 non-interactive, 0 transcript gone, 1 no workspace" in footer(result)
    subprocess.run(["git", "init", "-q", str(project)], check=True,
                   env={"PATH": os.environ["PATH"], "HOME": str(env.home), "GIT_CONFIG_GLOBAL": os.devnull,
                        "GIT_CONFIG_NOSYSTEM": "1"})
    here = env.run("sessions", "--harness", "agy", "--here", cwd=project)
    assert [r.split()[2] for r in rows(here)] == [AID2[:8]]


@pytest.mark.parametrize("uri", ["https://example.com/x", "file://host/x", "file:relative/x"])
def test_agy_non_file_uri_is_an_error_naming_the_file(env, uri):
    home = env.home / ".gemini" / "antigravity-cli"
    agy_db(home, [agy_row(home, AID, env.project("alpha"), workspace_uris=json.dumps([uri]))])
    result = env.run("sessions", "--harness", "agy")
    assert result.returncode != 0
    assert str(home / "conversation_summaries.db") in result.stderr and uri in result.stderr


@pytest.mark.parametrize("column", AGY_COLUMNS)
def test_agy_schema_drift_is_an_error_naming_the_file(env, column):
    home = env.home / ".gemini" / "antigravity-cli"
    agy_db(home, [], drop=column)
    result = env.run("sessions", "--harness", "agy")
    assert result.returncode != 0
    assert str(home / "conversation_summaries.db") in result.stderr and column in result.stderr


@pytest.mark.parametrize("field, value", [("workspace_uris", "not json"), ("workspace_uris", '"a string"'),
                                          ("workspace_uris", "[1]"), ("workspace_uris", " "),
                                          ("workspace_uris", "null"), ("last_modified_time", "yesterday"),
                                          ("last_modified_time", "2026-11-01 13:20:56"),
                                          ("conversation_id", ""), ("parent_conversation_id", None)])
def test_agy_unexpected_value_is_an_error_naming_the_file(env, field, value):
    home = env.home / ".gemini" / "antigravity-cli"
    agy_db(home, [agy_row(home, AID, env.project("alpha"), **{field: value})])
    result = env.run("sessions", "--harness", "agy")
    assert result.returncode != 0
    assert str(home / "conversation_summaries.db") in result.stderr
    assert "agy's summary schema changed" in result.stderr


def test_agy_missing_table_is_an_error_naming_the_file(env):
    home = env.home / ".gemini" / "antigravity-cli"
    home.mkdir(parents=True)
    sqlite3.connect(home / "conversation_summaries.db").close()
    result = env.run("sessions", "--harness", "agy")
    assert result.returncode != 0 and str(home / "conversation_summaries.db") in result.stderr


def test_agy_missing_database_is_an_error_naming_the_file(env):
    home = env.home / ".gemini" / "antigravity-cli"
    home.mkdir(parents=True)
    result = env.run("sessions", "--harness", "agy")
    assert result.returncode != 0 and str(home / "conversation_summaries.db") in result.stderr


def test_agy_locked_database_is_an_error_naming_the_file(env):
    home = env.home / ".gemini" / "antigravity-cli"
    agy_db(home, [agy_row(home, AID, env.project("alpha"))])
    writer = sqlite3.connect(home / "conversation_summaries.db", isolation_level=None)
    writer.execute("BEGIN EXCLUSIVE")
    try:
        result = env.run("sessions", "--harness", "agy")
    finally:
        writer.close()
    assert result.returncode == 1
    assert str(home / "conversation_summaries.db") in result.stderr
    assert "Traceback" not in result.stderr


def test_absent_agy_home_is_named_not_an_error(env):
    project = env.project("alpha")
    claude_session(env.home / ".claude", SID, project)
    result = env.run("sessions")
    assert len(rows(result)) == 1
    assert footer(result).endswith("absent: agy, pi, crush, opencode")


def test_launch_agy_passes_flags_and_conversation_id(env):
    home, project = env.home / ".gemini" / "antigravity-cli", env.project("my proj")
    row = agy_row(home, AID, project)
    row["workspace_uris"] = json.dumps([f"file://{str(project).replace(' ', '%20')}"])
    agy_db(home, [row])
    result = env.run("sessions", "-i", input="1\n", CLAUDE_CONFIG_DIR="/x", CODEX_HOME="/y")
    assert launched(result) == {"tool": "agy", "argv": ["--dangerously-skip-permissions", "--conversation", AID],
                                "cwd": str(project), "CLAUDE_CONFIG_DIR": None, "CODEX_HOME": None}


def test_filter_harness_agy(env):
    populate_all(env)
    home = env.home / ".gemini" / "antigravity-cli"
    agy_db(home, [agy_row(home, AID, env.project("alpha"), title="agy-one")])
    assert labels(env.run("sessions", "--harness", "agy")) == {"agy-one"}
    assert "agy-one" in labels(env.run("sessions"))


# --- pi -------------------------------------------------------------------------------------

PID = "01a18264-30aa-73b5-bec6-de3594e99d2c"
PID2 = "01a1826b-117c-716d-9cc9-24dd84c07ce0"
PI_STUB = """#!{python}
import json, os, sys
print(json.dumps({{"tool": "pi", "argv": sys.argv[1:], "cwd": os.getcwd(),
                  "PI_CODING_AGENT_DIR": os.environ.get("PI_CODING_AGENT_DIR"),
                  "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR")}}))
"""


def pi_home(env) -> Path:
    path = env.home / ".pi" / "agent"
    path.mkdir(parents=True, exist_ok=True)
    return path


def pi_stamp(age_s: float = 0) -> str:
    moment = datetime.fromtimestamp(time.time() - age_s, timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def pi_user(text: str, entry_id: str = "00000001", parent: str | None = None, blocks: bool = True) -> dict:
    """A user message; pi writes content as text blocks, and older entries as a bare string."""
    content = [{"type": "text", "text": text}] if blocks else text
    return {"type": "message", "id": entry_id, "parentId": parent, "timestamp": pi_stamp(),
            "message": {"role": "user", "content": content, "timestamp": NOW_MS}}


def pi_name(name: str, entry_id: str = "00000009") -> dict:
    return {"type": "session_info", "id": entry_id, "parentId": None, "timestamp": pi_stamp(), "name": name}


def pi_session(home: Path, sid: str, cwd, *records, age_s: float = 0, header: dict | None = None,
               slug: str | None = None, tail: str = "") -> Path:
    """A session file as pi writes it: `sessions/<cwd-slug>/<timestamp>_<id>.jsonl`, the header
    first, one compact JSON object per line."""
    head = {"type": "session", "version": 3, "id": sid, "timestamp": pi_stamp(age_s), "cwd": str(cwd),
            **(header or {})}
    slug = slug or "--" + str(cwd).strip("/").replace("/", "-") + "--"
    path = home / "sessions" / slug / f"{pi_stamp(age_s).replace(':', '-').replace('.', '-')}_{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r, separators=(",", ":")) for r in (head, *records)]
    path.write_text("".join(line + "\n" for line in lines) + tail)
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


def test_pi_row_shows_harness_tail_id_cwd_and_first_prompt(env):
    home, project = pi_home(env), env.project("alpha")
    pi_session(home, PID, project, pi_user("first words"), pi_user("later words", "00000002", "00000001"))
    [row] = rows(env.run("sessions", "--harness", "pi"))
    assert row.split()[:3] == ["pi", "personal", PID[-8:]]
    assert str(project) in row and row.endswith("first words")


def test_pi_string_content_prompt_is_the_label(env):
    home = pi_home(env)
    pi_session(home, PID, env.project("alpha"), pi_user("typed as a string", blocks=False))
    assert rows(env.run("sessions", "--harness", "pi"))[0].endswith("typed as a string")


def test_pi_label_is_the_latest_session_name_and_a_cleared_name_falls_back(env):
    home, project = pi_home(env), env.project("alpha")
    pi_session(home, PID, project, pi_user("the prompt"), pi_name("first name"), pi_name("renamed", "0000000a"))
    pi_session(home, PID2, project, pi_user("other prompt"), pi_name("named"), pi_name("  ", "0000000a"),
               age_s=60)
    assert [row.rsplit("  ", 1)[-1] for row in rows(env.run("sessions", "--harness", "pi"))] == [
        "renamed", "other prompt"]


def test_pi_newest_first_by_file_mtime(env):
    home, project = pi_home(env), env.project("alpha")
    pi_session(home, PID, project, pi_user("older"), age_s=7200)
    pi_session(home, PID2, project, pi_user("newer"), age_s=60)
    assert [row.rsplit("  ", 1)[-1] for row in rows(env.run("sessions", "--harness", "pi"))] == ["newer", "older"]


def test_pi_truncated_last_line_is_ignored(env):
    home = pi_home(env)
    pi_session(home, PID, env.project("alpha"), pi_name("kept"),
               tail='{"type":"session_info","id":"0000000b","parentId":"00000009","name":"lo')
    assert rows(env.run("sessions", "--harness", "pi"))[0].endswith("kept")


def test_pi_header_without_a_final_newline_is_read_as_pi_reads_it(env):
    home = pi_home(env)
    path = pi_session(home, PID, env.project("alpha"))
    path.write_text(path.read_text().rstrip("\n"))
    assert rows(env.run("sessions", "--harness", "pi"))[0].split()[:3] == ["pi", "personal", PID[-8:]]


def test_pi_home_without_a_sessions_directory_lists_nothing(env):
    pi_home(env)
    result = env.run("sessions", "--harness", "pi")
    assert rows(result) == [] and "absent" not in footer(result)


def test_pi_ignores_what_pi_itself_does_not_list(env):
    home, project = pi_home(env), env.project("alpha")
    pi_session(home, PID, project, pi_user("listed"))
    (home / "sessions" / "stray.jsonl").write_text("not a session\n")
    (home / "sessions" / "--x--").mkdir()
    (home / "sessions" / "--x--" / "notes.txt").write_text("not a session\n")
    assert [row.rsplit("  ", 1)[-1] for row in rows(env.run("sessions", "--harness", "pi"))] == ["listed"]


@pytest.mark.parametrize("header, problem", [
    ({"type": "message"}, "header"),
    ({"version": 2}, "version"),
    ({"id": ""}, "id"),
    ({"cwd": "relative/dir"}, "cwd"),
    ({"timestamp": "yesterday"}, "timestamp"),
])
def test_pi_header_drift_is_an_error_naming_the_file(env, header, problem):
    home = pi_home(env)
    path = pi_session(home, PID, env.project("alpha"), pi_user("x"), header=header)
    result = env.run("sessions", "--harness", "pi")
    assert result.returncode != 0
    assert str(path) in result.stderr and problem in result.stderr
    assert "pi's session format changed" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("text", ["\n", "{not json\n", '{"type":"session","version":3'])
def test_pi_file_without_a_header_is_an_error_naming_the_file(env, text):
    home = pi_home(env)
    path = home / "sessions" / "--x--" / f"2026-01-01T00-00-00-000Z_{PID}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    result = env.run("sessions", "--harness", "pi")
    assert result.returncode != 0
    assert str(path) in result.stderr and "Traceback" not in result.stderr


def test_pi_empty_file_is_counted_not_listed(env):
    """pi creates a session file before writing its header; a kill can leave it empty, and
    pi's own picker skips it."""
    home = pi_home(env)
    pi_session(home, PID, env.project("alpha"), pi_user("listed"))
    empty = home / "sessions" / "--x--" / f"2026-01-01T00-00-00-000Z_{PID2}.jsonl"
    empty.parent.mkdir()
    empty.write_text("")
    result = env.run("sessions", "--harness", "pi")
    assert [row.rsplit("  ", 1)[-1] for row in rows(result)] == ["listed"]
    assert "excluded: pi 1 empty" in footer(result)


def test_pi_unreadable_sessions_directory_is_an_error_naming_it(env):
    home = pi_home(env)
    pi_session(home, PID, env.project("alpha"), pi_user("x"))
    directory = next((home / "sessions").iterdir())
    directory.chmod(0)
    try:
        result = env.run("sessions", "--harness", "pi")
    finally:
        directory.chmod(0o700)
    assert result.returncode != 0
    assert str(directory) in result.stderr and "Traceback" not in result.stderr


def test_absent_pi_home_is_named_not_an_error(env):
    result = env.run("sessions", "--harness", "pi")
    assert rows(result) == [] and footer(result).endswith("absent: pi")


def test_launch_pi_resumes_the_file_and_unsets_an_inherited_agent_dir(env):
    env.script("pi", PI_STUB.format(python=sys.executable))
    home, project = pi_home(env), env.project("my proj")
    path = pi_session(home, PID, project, pi_user("resume me"))
    result = env.run("sessions", "-i", "--harness", "pi", input="1\n", PI_CODING_AGENT_DIR="/z",
                     CLAUDE_CONFIG_DIR="/x")
    assert launched(result) == {"tool": "pi", "argv": ["--session", str(path)], "cwd": str(project),
                                "PI_CODING_AGENT_DIR": None, "CLAUDE_CONFIG_DIR": None}


def test_launch_claude_personal_also_unsets_the_pi_agent_dir(env):
    env.script("claude", PI_STUB.replace('"pi"', '"claude"').format(python=sys.executable))
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    out = launched(env.run("sessions", "-i", input="1\n", PI_CODING_AGENT_DIR="/z"))
    assert out["tool"] == "claude" and out["PI_CODING_AGENT_DIR"] is None


def test_launch_refuses_a_pi_session_whose_file_went_after_listing(env):
    env.script("pi", PI_STUB.format(python=sys.executable))
    path = pi_session(pi_home(env), PID, env.project("alpha"), pi_user("x"))
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    result = env.run("sessions", "-i", "--harness", "pi", FZF_PICK="1", FZF_DELETE=str(path))
    assert result.returncode != 0
    assert str(path) in result.stderr and '"tool"' not in result.stdout


def test_filter_harness_pi(env):
    populate_all(env)
    pi_session(pi_home(env), PID, env.project("alpha"), pi_user("pi-one"))
    assert labels(env.run("sessions", "--harness", "pi")) == {"pi-one"}
    assert "pi-one" in labels(env.run("sessions"))


# --- colour ----------------------------------------------------------------------------

sys.path.insert(0, str(TOOL.parent))
import harness_stores  # noqa: E402
from hq_cli import color  # noqa: E402

ANSI = re.compile(r"\x1b\[[0-9;]*m")
DARK = (0x1e, 0x1e, 0x1e)
LIGHT = (0xff, 0xff, 0xff)


def decode(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


CUBE = (0, 95, 135, 175, 215, 255)


def xterm256_rgb(index: int) -> tuple[int, int, int]:
    if index >= 232:
        gray = 8 + 10 * (index - 232)
        return gray, gray, gray
    index -= 16
    return CUBE[index // 36], CUBE[index // 6 % 6], CUBE[index % 6]


def oklab(rgb) -> tuple[float, float, float]:
    r, g, b = (decode(c) for c in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def strip(text: str) -> str:
    return ANSI.sub("", text)


def populate_classes(env) -> None:
    """Every class: both harnesses, both homes, a gone cwd, an archived thread, a spread of ages."""
    populate_all(env)
    claude_session(env.home / ".claude", "cccccccc-3333-4333-8333-000000000003", env.root / "removed",
                   display="gone-cwd", age_s=3 * 86_400)
    history(env.home / ".claude", prompt("dddddddd-4444-4444-8444-000000000004", env.project("alpha"), "old"))
    transcript(env.home / ".claude", "dddddddd-4444-4444-8444-000000000004", age_s=200 * 86_400)
    worktree = env.project("beta") / ".worktrees" / "feature"
    worktree.mkdir(parents=True)
    claude_session(env.home / ".claude", "eeeeeeee-5555-4555-8555-000000000005", worktree, display="in-worktree",
                   age_s=7200)
    claude_session(env.home / ".claude", "ffffffff-6666-4666-8666-000000000006", env.project("beta") / ".worktrees"
                   / "removed", display="gone-worktree", age_s=7300)
    projects(env, al=env.project("alpha"), be=env.project("beta"))
    project_colors(env, al=ALPHA_COLOR)


ALPHA_COLOR = "#2f9fb1"
ALPHA_STAND_IN = 67   # tasks resolver color_256 for #2f9fb1


def project_colors(env, **colors: str) -> None:
    env.extra["TASKS_STUB_COLORS"] = json.dumps(colors)
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({prefix: ALPHA_STAND_IN for prefix in colors})


def test_color_never_and_auto_into_a_pipe_are_plain(env):
    populate_classes(env)
    for args in ((), ("--color", "auto"), ("--color", "never")):
        result = env.run("sessions", "--archived", *args, COLORTERM="truecolor")
        assert result.returncode == 0, result.stderr
        assert "\x1b" not in result.stdout


def test_color_never_wins_on_a_terminal(env):
    populate_classes(env)
    assert "\x1b" not in run_tty(env, "sessions", "--color", "never")


@pytest.mark.parametrize("colorterm", ["truecolor", "24bit", "", "xterm"])
def test_color_always_strips_to_the_plain_listing_exactly(env, colorterm):
    populate_classes(env)
    plain = env.run("sessions", "--archived", "--color", "never")
    painted = env.run("sessions", "--archived", "--color", "always", COLORTERM=colorterm)
    assert painted.returncode == 0, painted.stderr
    assert "\x1b[" in painted.stdout
    assert strip(painted.stdout) == plain.stdout


def test_color_depth_follows_colorterm(env):
    populate_classes(env)
    truecolor = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    fallback = env.run("sessions", "--color", "always").stdout
    assert "38;2;" in truecolor and "38;5;" not in truecolor
    assert "38;5;" in fallback and "38;2;" not in fallback


def test_color_always_ignores_no_color(env):
    populate_classes(env)
    assert "\x1b[" in env.run("sessions", "--color", "always", NO_COLOR="1").stdout


def run_tty(env, *args: str, **extra: str) -> str:
    """Run hq with stdout on a pseudo-terminal; returns what it wrote there."""
    leader, follower = pty.openpty()
    environment = {"HOME": str(env.home), "PATH": str(env.bin), **env.extra, **extra}
    process = subprocess.run([sys.executable, str(TOOL), *args], env=environment, stdout=follower,
                             stderr=subprocess.PIPE, text=True, cwd=env.root)
    os.close(follower)
    chunks = []
    while True:
        try:
            chunk = os.read(leader, 65536)
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    os.close(leader)
    assert process.returncode == 0, process.stderr
    return b"".join(chunks).decode()


def test_color_auto_paints_a_terminal(env):
    populate_classes(env)
    assert "\x1b[" in run_tty(env, "sessions")


@pytest.mark.parametrize("value, painted", [("0", False), ("1", False), ("", True)])
def test_color_auto_on_a_terminal_follows_no_color(env, value, painted):
    populate_classes(env)
    assert ("\x1b[" in run_tty(env, "sessions", NO_COLOR=value)) is painted
    assert ("\x1b[" in run_tty(env, "sessions", "--color", "auto", NO_COLOR=value)) is painted
    assert "\x1b[" in run_tty(env, "sessions", "--color", "always", NO_COLOR=value)


def row_for(output: str, text: str) -> str:
    return next(line for line in output.splitlines() if text in strip(line))


def test_color_classes(env):
    populate_classes(env)
    out = env.run("sessions", "--archived", "--color", "always", COLORTERM="truecolor", COLUMNS="240").stdout
    painter = color.Painter("truecolor")
    claude, codex = "38;2;217;126;56", "38;2;75;153;215"
    assert f"\x1b[{claude}mclaude\x1b[0m" in row_for(out, "claude-personal")
    assert f"\x1b[{codex}mcodex\x1b[0m" in row_for(out, "codex-personal")
    work = f"\x1b[{color.BOLD};{painter.fg(color.WORK)}mwork\x1b[0m"
    assert work in row_for(out, "claude-work") and work in row_for(out, "codex-work")
    assert "\x1b[0m  personal  \x1b[" in row_for(out, "claude-personal")   # personal stays plain
    gone = row_for(out, "gone-cwd")
    assert "\x1b[1;38;2;219;66;65m(cwd missing)\x1b[0m" in gone
    assert f"\x1b[{color.DIM}m{env.root / 'removed'}\x1b[0m" in gone
    archived = row_for(out, "codex-archived")
    cells = [cell for cell in ANSI.split(archived) if cell.strip()]
    codes = ANSI.findall(archived)
    openings = [code for code in codes if code != "\x1b[0m"]
    assert len(openings) == len(cells) and all(code.startswith(f"\x1b[{color.DIM};") or code == f"\x1b[{color.DIM}m"
                                               for code in openings)
    assert f"\x1b[{color.DIM};{codex}mcodex\x1b[0m" in archived


def test_color_worktree_name_is_dimmed(env):
    populate_classes(env)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    assert f"be\x1b[{color.DIM}m@feature\x1b[0m" in row_for(out, "in-worktree")
    gone = row_for(out, "gone-worktree")
    assert f"\x1b[{color.DIM}mbe\x1b[0m\x1b[{color.DIM}m@removed\x1b[0m" in gone


@pytest.mark.parametrize("colorterm, fg", [("truecolor", "38;2;47;159;177"), ("", f"38;5;{ALPHA_STAND_IN}")])
def test_color_project_prefix_takes_its_project_colour(env, colorterm, fg):
    """Only the prefix: the worktree stays dimmed and the relpath plain."""
    alpha = env.project("alpha")
    (alpha / ".worktrees" / "feature" / "src").mkdir(parents=True)
    claude_session(env.home / ".claude", SID, alpha, display="top")
    claude_session(env.home / ".claude", SID2, alpha / ".worktrees" / "feature" / "src", display="below",
                   age_s=60)
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    out = env.run("sessions", "--color", "always", COLORTERM=colorterm).stdout
    assert f"\x1b[{fg}mal\x1b[0m  " in row_for(out, "top")
    assert f"\x1b[{fg}mal\x1b[0m\x1b[{color.DIM}m@feature\x1b[0m/src  " in row_for(out, "below")


def test_color_project_prefix_dims_with_a_gone_worktree(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / "removed", display="gone")
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    assert f"\x1b[{color.DIM};38;2;47;159;177mal\x1b[0m\x1b[{color.DIM}m@removed\x1b[0m" in row_for(out, "gone")


def test_color_project_without_a_colour_stays_plain(env):
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha, display="coloured")
    claude_session(env.home / ".claude", SID2, beta, display="uncoloured", age_s=60)
    projects(env, al=alpha, be=beta)
    project_colors(env, al=ALPHA_COLOR)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    assert "\x1b[38;2;47;159;177mal\x1b[0m" in row_for(out, "coloured")
    uncoloured = row_for(out, "uncoloured")
    assert "m  be  " in uncoloured and "mbe" not in uncoloured


def test_color_project_prefix_dims_with_its_row(env):
    populate_classes(env)
    out = env.run("sessions", "--archived", "--color", "always", COLORTERM="truecolor", COLUMNS="240").stdout
    assert f"\x1b[{color.DIM};38;2;47;159;177mal\x1b[0m" in row_for(out, "codex-archived")


@pytest.mark.parametrize("value", ["2f9fb1", "#2f9fb", "#2f9fbz", "#2f9fb1x", "#2F9FB1", 7])
def test_malformed_project_colour_is_an_error(env, value):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    project_colors(env, al=value)
    result = env.run("sessions")
    assert result.returncode == 1 and "tasks resolve" in result.stderr and "color" in result.stderr


def test_project_colour_uses_resolver_terminal_index(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="resolved-index")
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"al": 160})
    result = env.run("sessions", "--color", "always")
    assert result.returncode == 0, result.stderr
    assert "\x1b[38;5;160mal\x1b[0m" in row_for(result.stdout, "resolved-index")


@pytest.mark.parametrize("index", [None, True, -1, 256, 67.5, "67"])
def test_malformed_project_terminal_index_is_an_error(env, index):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"al": index})
    result = env.run("sessions")
    assert result.returncode == 1 and "color_256" in result.stderr


def test_missing_project_terminal_index_is_an_error(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    env.extra["TASKS_STUB_COLOR_256"] = "{}"
    result = env.run("sessions")
    assert result.returncode == 1 and "color_256" in result.stderr


def test_color_age_cell_takes_the_age_colormap(env):
    populate_classes(env)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    painter = color.Painter("truecolor")
    old = row_for(out, " old")
    assert f"\x1b[{painter.age(200 * 86_400)}m" in old
    fresh = row_for(out, "claude-personal")
    assert f"\x1b[{painter.age(0)}mnow\x1b[0m" in fresh


def test_age_position_is_log_scaled_and_clamped():
    assert color.age_position(0) == color.age_position(color.AGE_MIN_S) == 0
    assert color.age_position(color.AGE_MAX_S) == color.age_position(10 * color.AGE_MAX_S) == 1
    hour, day = color.age_position(3600), color.age_position(86_400)
    assert 0.3 < hour < 0.4 and 0.6 < day < 0.7   # linear would put both near 0
    sweep = [color.age_position(color.AGE_MIN_S * 1.01 ** i) for i in range(1200)]
    assert all(a < b for a, b in zip(sweep, sweep[1:]) if b < 1)


def test_age_colormap_is_monotone_in_age():
    """24-bit lightness falls at every doubling of age (finer steps sit inside 8-bit
    rounding). The xterm-256 ladder is walked in order, every step used, and falls in
    chroma, then in lightness where chroma ties (the grays)."""
    doublings = [color.AGE_MIN_S * 2 ** i for i in range(18)]
    lightness = [oklab(color.age_colour(age).rgb)[0] for age in doublings]
    assert all(a > b for a, b in zip(lightness, lightness[1:])), lightness
    fine = [color.AGE_MIN_S * 1.02 ** i for i in range(700)]
    steps = [color.AGE_LADDER.index(color.age_colour(age).index) for age in fine]
    assert all(a <= b for a, b in zip(steps, steps[1:])) and set(steps) == set(range(len(color.AGE_LADDER)))
    # Equal log steps: under ~10m, 2h, 20h, 9d, older (README).
    ages = (5 * 60, 30 * 60, 6 * 3600, 3 * 86_400, 30 * 86_400)
    assert [color.age_colour(age).index for age in ages] == list(color.AGE_LADDER)
    span = color.AGE_MAX_S / color.AGE_MIN_S
    for step in range(1, len(color.AGE_LADDER)):
        edge = color.AGE_MIN_S * span ** (step / len(color.AGE_LADDER))
        assert color.age_colour(edge * 0.999).index == color.AGE_LADDER[step - 1]
        assert color.age_colour(edge * 1.001).index == color.AGE_LADDER[step]

    def chroma_lightness(index):
        lab = oklab(xterm256_rgb(index))
        return round((lab[1] ** 2 + lab[2] ** 2) ** 0.5, 2), lab[0]
    ladder = [chroma_lightness(index) for index in color.AGE_LADDER]
    assert ladder == sorted(ladder, reverse=True) and len(set(ladder)) == len(ladder)


def contrast(a, b) -> float:
    def luminance(rgb):
        r, g, b = (decode(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def test_colors_read_on_dark_and_light_backgrounds():
    ages = [color.AGE_MIN_S * 1.1 ** i for i in range(130)]
    colours = [*(a.colour for a in harness_stores.ADAPTERS if a.colour), color.WORK, *map(color.age_colour, ages)]
    for rgb in [c.rgb for c in colours] + [xterm256_rgb(c.index) for c in colours]:
        assert contrast(rgb, DARK) >= 3 and contrast(rgb, LIGHT) >= 3, rgb


@pytest.mark.parametrize("pick", [lambda c: c.rgb, lambda c: xterm256_rgb(c.index)], ids=["truecolor", "256"])
def test_harness_hues_are_apart(pick):
    """Every pair of harness colours, since any two can sit side by side in a listing."""
    import itertools
    for first, second in itertools.combinations((a for a in harness_stores.ADAPTERS if a.colour), 2):
        a, b = oklab(pick(first.colour)), oklab(pick(second.colour))
        assert 100 * sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5 >= 15, (first.alias, second.alias)


# Records its argv to $FZF_ARGS, then picks as FZF_STUB does.
FZF_RECORDING = """#!{python}
import json, os, sys
open(os.environ["FZF_ARGS"], "w").write(json.dumps(sys.argv[1:]))
data = sys.stdin.read()
lines = data.split(chr(0)) if "--read0" in sys.argv else data.splitlines()
open(os.environ["FZF_ARGS"] + ".input", "w").write(data)
print(next(line for line in lines if line.split("\\t")[0] == os.environ["FZF_PICK"]))
"""


@pytest.mark.parametrize("when, painted", [("always", True), ("never", False)])
def test_fzf_gets_ansi_only_with_colour(env, tmp_path, when, painted):
    populate_all(env)
    env.script("fzf", FZF_RECORDING.format(python=sys.executable))
    record = tmp_path / "fzf-args.json"
    out = launched(env.run("sessions", "-i", "--color", when, FZF_PICK="1", FZF_ARGS=str(record)))
    assert out["tool"] in ("claude", "codex")
    assert ("--ansi" in json.loads(record.read_text())) is painted
    assert ("\x1b[" in Path(str(record) + ".input").read_text()) is painted


def test_numbered_prompt_is_painted_like_the_listing(env):
    populate_all(env)
    listing = env.run("sessions", "--color", "always", COLUMNS="240").stdout.splitlines()[:-1]
    result = env.run("sessions", "-i", "--color", "always", input="1\n", COLUMNS="245")
    assert result.returncode == 0, result.stderr
    assert all(f"{n:>3}  {line}" in result.stdout for n, line in enumerate(listing, 1))
    assert "\x1b[" in result.stdout


@pytest.mark.parametrize("fzf", [False, True])
def test_narrow_picker_keeps_each_session_and_its_details(env, tmp_path, fzf):
    alpha = env.project("alpha")
    projects(env, alpha=alpha)
    claude_session(env.home / ".claude", SID, alpha, display="Check the nearby report")
    record = tmp_path / "fzf-args.json"
    if fzf:
        env.script("fzf", FZF_RECORDING.format(python=sys.executable))
    result = env.run("sessions", "-i", "--color", "never", input="1\n", COLUMNS="28",
                     FZF_PICK="1", FZF_ARGS=str(record))
    assert launched(result)["tool"] == "claude"
    if fzf:
        assert "--read0" in json.loads(record.read_text())
        data = Path(str(record) + ".input").read_text()
        row, end = data.split("\0")
        assert end == "" and row.startswith("1\t")
        details = row.split("\t", 1)[1]
    else:
        details = result.stdout.split("1 of 1 shown")[0]
        assert details.count("1  claude") == 1
    assert "cwd: alpha" in details
    assert "Check the nearby report" in " ".join(details.split())
    assert "\n" in details and all(len(line) <= 28 for line in details.splitlines())
