"""The output contract every hq command shares: formats, colour, settings and errors."""
import json
import os
import pty
import subprocess
import sys

import pytest

from sessions_testing import (  # noqa: F401  (env is a pytest fixture)
    SID, TOOL, claude_session, data, env, projects, stub_list, thread, codex_db, TID,
)


@pytest.fixture
def listed(env):
    """One listed session, with no format setting."""
    del env.extra["HQ_FORMAT"]
    claude_session(env.home / ".claude", SID, env.project("alpha"), display="hello there")
    projects(env, al=env.project("alpha"))
    return env


def is_json(result) -> bool:
    assert result.returncode == 0, result.stderr
    try:
        json.loads(result.stdout)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("args, setting, expected", [
    ((), None, True), ((), "json", True), ((), "pretty", False), (("--pretty",), None, False),
    (("--pretty",), "json", False), (("--json",), "pretty", True),
])
def test_a_flag_outranks_the_setting_and_json_is_the_default(listed, args, setting, expected):
    extra = {} if setting is None else {"HQ_FORMAT": setting}
    assert is_json(listed.run("sessions", *args, **extra)) is expected
    assert is_json(listed.run(*args, "sessions", **extra)) is expected   # before the command too


def test_color_works_before_and_after_the_command(listed):
    for args in (("--color", "always", "sessions", "--pretty"), ("sessions", "--pretty", "--color=always")):
        assert "\x1b[" in listed.run(*args).stdout
    assert "\x1b" not in listed.run("sessions", "--json", "--color", "always").stdout


@pytest.mark.parametrize("extra, painted", [
    ({}, False), ({"HQ_COLOR": "always"}, True), ({"HQ_COLOR": "auto"}, False),
    ({"HQ_COLOR": "always", "NO_COLOR": "1"}, False), ({"HQ_COLOR": "always", "NO_COLOR": ""}, True),
])
def test_colour_settings(listed, extra, painted):
    assert ("\x1b[" in listed.run("sessions", "--pretty", **extra).stdout) is painted


@pytest.mark.parametrize("args, message", [
    (("sessions", "--json", "--pretty"), "mutually exclusive"),
    (("--json", "sessions", "--pretty"), "mutually exclusive"),
    (("sessions", "-i", "--json"), "no JSON output"),
    (("remap", "--json", "a"), "no JSON output"),
    (("sessions", "--color", "sometimes"), "--color"),
])
def test_conflicting_flags_are_usage_errors(listed, args, message):
    result = listed.run(*args)
    assert result.returncode == 2 and message in result.stderr and result.stdout == ""


@pytest.mark.parametrize("name", ["HQ_FORMAT", "HQ_COLOR", "HQ_TEXT_SIZING"])
def test_an_invalid_setting_is_refused_even_under_a_flag(listed, name):
    result = listed.run("sessions", "--pretty", "--color", "never", **{name: "loud"})
    assert result.returncode == 2 and name in result.stderr and "loud" in result.stderr


def test_a_picker_ignores_a_json_setting(listed):
    result = listed.run("sessions", "-i", input="1\n", HQ_FORMAT="json")
    assert result.returncode == 0 and "session number:" in result.stderr


def test_bare_hq_prints_help_to_stderr(env):
    result = env.run()
    assert result.returncode == 2 and result.stdout == ""
    assert "usage: hq" in result.stderr and "sessions" in result.stderr and "--pretty" in result.stderr


def test_help_on_a_terminal_carries_no_colour(env):
    leader, follower = pty.openpty()
    try:
        subprocess.run([sys.executable, str(TOOL), "sessions", "--help"], check=True, stdout=follower,
                       stderr=follower, env={"HOME": str(env.home), "PATH": str(env.bin), "TERM": "xterm-256color"})
        shown = os.read(leader, 65536)
    finally:
        os.close(follower)
        os.close(leader)
    assert b"usage: hq sessions" in shown and b"\x1b" not in shown


def test_a_session_record(env):
    alpha = env.project("alpha")
    worktree = alpha / ".worktrees" / "hq-abcdef" / "src"
    worktree.mkdir(parents=True)
    path = claude_session(env.home / ".claude-work", SID, worktree, display="first\nprompt")
    projects(env, al=alpha)
    stub_list(env, {"id": "hq-abcdef", "title": "A title", "tldr": "A line", "status": "doing"})
    listing = data(env)
    [row] = listing["sessions"]
    assert row.pop("updated").endswith("Z")
    assert row == {
        "project": "al", "worktree": "hq-abcdef", "relpath": "src", "harness": "claude-code", "home": "claude-work",
        "profile": "work", "id": SID, "archived": False, "cwd": str(worktree), "cwd_missing": False,
        "transcript": str(path), "prompt": "first\nprompt",
        "task": {"id": "hq-abcdef", "title": "A title", "tldr": "A line", "status": "doing", "via": "worktree"},
    }
    assert listing["total"] == 1 and listing["unresolved_cwds"] == 0 and listing["absent"] == [
        "agy", "pi", "crush", "opencode"]


def test_a_task_listing_keeps_its_coverage_in_json(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    env.extra["TASKS_STUB_SHOW"] = json.dumps({"hq-111111": {"task": {"id": "hq-111111", "notes": [
        {"harness_session": f"claude-code:{SID}"}, {"harness_session": f"codex:{TID}"}]}}})
    listing = data(env, "--task", "hq-111111")
    assert [row["id"] for row in listing["sessions"]] == [SID] and listing["task"] == "hq-111111"
    assert listing["active_claim"] is None and TID in json.dumps(listing["unmatched"])


def test_a_recency_outside_the_calendar_is_null(env):
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, env.project("alpha"),
                                          recency_at_ms=-62167219200000000)])
    assert data(env)["sessions"][0]["updated"] is None


@pytest.mark.parametrize("args, extra, kind", [
    (("sessions", "--here"), {}, "invalid_request"),
    (("sessions",), {"TASKS_STUB_FAIL": "1"}, "tasks_read"),
    (("sessions", "--task", "hq-000000"), {}, "task_sessions"),
])
def test_a_json_failure_is_one_object_on_stderr(listed, args, extra, kind):
    result = listed.run(*args, **extra)
    assert result.returncode == 1 and result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["kind"] == kind and error["detail"]
    pretty = listed.run(*args, "--pretty", **extra)
    assert pretty.returncode == 1 and pretty.stderr.startswith("hq: ")


def test_homes_pretty_lists_each_home(env):
    result = env.run("homes", "--pretty")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["home", "harness", "profile", "path", "stores"]
    assert lines[2].split()[:3] == ["claude-work", "claude-code", "work"]
    assert json.loads(env.run("homes", HQ_FORMAT="json").stdout)["schema"] == 1
