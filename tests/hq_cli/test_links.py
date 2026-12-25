"""Which task `hq sessions` links a session to, and how sure the link is."""
import json

import pytest

from sessions_testing import (  # noqa: F401  (env is a pytest fixture)
    SID, SID2, TID, claude_session, codex_db, data, env, footer, projects, rows, stub_list, thread,
)


def task(task_id: str, **fields) -> dict:
    return {"id": task_id, "title": f"Title of {task_id}", "status": "todo", **fields}


def claim(session: str, *, live: bool = True, seen: str = "2026-12-25T10:00:00Z") -> dict:
    return {"claim": {"session": session, "live": live, "seen": seen}}


def park(session: str, at: str = "2026-12-25T10:00:00Z") -> dict:
    return {"park": {"session": session, "at": at}}


CLAIMED, PARKED, TREE, NAMED = "hq-aaaaaa", "hq-bbbbbb", "hq-cccccc", "sci-dddddd"


@pytest.fixture
def session(env):
    """A session in a worktree named for one task, whose prompt names another."""
    alpha = env.project("alpha")
    worktree = alpha / ".worktrees" / TREE
    worktree.mkdir(parents=True)
    claude_session(env.home / ".claude", SID, worktree, display=f"take up {NAMED} please")
    projects(env, al=alpha)
    return env


def link(env) -> tuple[str, str] | None:
    found = data(env)["sessions"][0]["task"]
    return found and (found["id"], found["via"])


def test_evidence_order(session):
    everything = [task(NAMED), task(TREE), task(PARKED, **park(f"claude-code:{SID}")),
                  task(CLAIMED, **claim(f"claude-code:{SID}"))]
    seen = []
    while everything:
        stub_list(session, *everything)
        seen.append(link(session))
        everything.pop()
    stub_list(session)
    assert seen == [(CLAIMED, "claim"), (PARKED, "park"), (TREE, "worktree"), (NAMED, "prompt")]
    assert link(session) is None


def test_a_dead_claim_is_no_evidence(session):
    stub_list(session, task(CLAIMED, **claim(f"claude-code:{SID}", live=False)))
    assert link(session) is None


def test_another_harness_with_the_same_id_is_not_linked(session):
    stub_list(session, task(CLAIMED, **claim(f"codex:{SID}")), task(PARKED, **park(f"unknown-harness:{SID}")))
    assert link(session) is None


def test_a_bare_session_id_links(session):
    stub_list(session, task(CLAIMED, **claim(SID)))
    assert link(session) == (CLAIMED, "claim")


def test_the_newest_of_several_parks_wins(session):
    stub_list(session, task(PARKED, **park(f"claude-code:{SID}", "2026-12-24T00:00:00Z")),
              task(CLAIMED, **park(f"claude-code:{SID}", "2026-12-25T00:00:00Z")),
              task(NAMED, **park(f"claude-code:{SID}", "2026-12-23T00:00:00Z")))
    assert link(session) == (CLAIMED, "park")


@pytest.mark.parametrize("text, expected", [
    ("compare hq-aaaaaa with hq-bbbbbb", None),
    ("hq-aaaaaa, then hq-aaaaaa again", (CLAIMED, "prompt")),
    ("commit 12hq-aaaaaa7", None),
    ("closed hq-eeeeee", None),
])
def test_a_prompt_links_only_when_it_names_one_open_task(env, text, expected):
    claude_session(env.home / ".claude", SID, env.project("alpha"), display=text)
    stub_list(env, task(CLAIMED), task(PARKED))
    assert link(env) == expected


def test_a_malformed_task_list_is_an_error(session):
    for payload in ('[{"id": "hq-aaaaaa"}]', '["x"]', '[{"id": "hq-aaaaaa", "title": "t", "status": "todo", '
                                                      '"claim": {"live": true}}]'):
        result = session.run("sessions", TASKS_STUB_LIST=payload)
        assert result.returncode == 1 and "tasks list" in result.stderr and "Traceback" not in result.stderr


def test_the_task_column_appears_only_with_a_linked_session(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="with")
    claude_session(env.home / ".claude", SID2, alpha, display="without", age_s=60)
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, alpha, age_s=120, name="codex")])
    projects(env, al=alpha)
    assert env.run("sessions").stdout.splitlines()[0].split() == ["project", "harness", "session", "time", "prompt"]
    stub_list(env, task(CLAIMED, **claim(f"claude-code:{SID}")))
    result = env.run("sessions")
    assert result.stdout.splitlines()[0].split() == ["project", "harness", "session", "time", "task", "prompt"]
    first, second, third = rows(result)
    assert first.split() == ["al", "claude", SID[:8], "now", CLAIMED, "Title", "of", CLAIMED, "with"]
    assert second.split() == ["al", "claude", SID2[:8], "1m", "without"]
    assert first.index("with") == second.index("without") == third.index("codex", 12)


def test_a_task_from_another_project_takes_that_projects_colour(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display=f"take up {NAMED}")
    projects(env, al=alpha)
    env.extra["TASKS_STUB_COLORS"] = json.dumps({"al": "#2f9fb1", "sci": "#a05fc0"})
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"al": 67, "sci": 133})
    stub_list(env, task(NAMED))
    out = env.run("sessions", "--color", "always").stdout
    assert "\x1b[38;5;67mal\x1b[0m" in out and f"\x1b[38;5;133m{NAMED}\x1b[0m" in out


def test_a_worktree_named_for_another_projects_task_takes_that_projects_colour(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / NAMED / "src")
    projects(env, al=alpha)
    env.extra["TASKS_STUB_COLORS"] = json.dumps({"sci": "#a05fc0"})
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"sci": 133})
    stub_list(env, task(NAMED))
    assert f"\x1b[38;5;133m{NAMED}\x1b[0m" in env.run("sessions", "--color", "always").stdout
    assert link(env) == (NAMED, "worktree")


def test_what_tasks_could_not_read_is_reported(session):
    assert data(session)["warnings"] == [] and "task links" not in footer(session.run("sessions"))
    session.extra["TASKS_STUB_WARNINGS"] = json.dumps(["project sci is \x1b[31munreachable"])
    assert data(session)["warnings"] == ["project sci is \x1b[31munreachable"]
    shown = session.run("sessions")
    assert "task links may be missing: tasks list gave 1 warning (see --json)" in footer(shown)
    assert "\x1b" not in shown.stdout
