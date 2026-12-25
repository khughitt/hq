"""Core `hq sessions` listing, project resolution, filtering, footer, fail-early, and launch tests."""
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import pytest

from sessions_testing import (  # noqa: F401  (env is a pytest fixture)
    AID, FZF_STUB, NOW_MS, SID, SID2, TID, TID2, TID3, TOOL,
    agy_db, agy_row, claude_session, codex_db, data, env, footer, history, labels, launched,
    populate_all, projects, prompt, rows, strip, stub_tasks, thread, transcript,
)

# --- listing --------------------------------------------------------------------------


def test_claude_row_shows_place_harness_id_time_and_first_prompt(env):
    project = env.project("alpha")
    history(env.home / ".claude", prompt(SID, project, "first   prompt\nline two"),
            prompt(SID, project, "second prompt"))
    transcript(env.home / ".claude", SID)
    [row] = rows(env.run("sessions"))
    assert row.split()[1:4] == ["claude", SID[:8], "now"]
    assert row.split()[0].startswith("…") and str(project).endswith(row.split()[0].lstrip("…"))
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
    assert row.split()[1] == "claude" and "work" not in row.split()
    [row] = rows(env.run("sessions", "--show-home"))
    assert row.split()[1:3] == ["claude", "work"]


def test_codex_rows_label_with_name_else_title(env):
    project = env.project("beta")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project, name="Named thread"),
                                   thread(env.home / ".codex", TID2, project, age_s=60, title="Titled  thread")])
    first, second = rows(env.run("sessions"))
    assert first.split()[1:3] == ["codex", TID[-8:]]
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
    assert row.split()[1] == "codex"
    assert data(env)["sessions"][0]["home"] == "codex-work"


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


@pytest.mark.parametrize("width", [100, 140])
def test_long_label_is_trimmed_to_the_line(env, width):
    claude_session(env.home / ".claude", SID, env.project("alpha"), display="x" * 200)
    result = env.run("sessions", COLUMNS=str(width))
    trimmed = next(line for line in result.stdout.splitlines() if "xxx" in line)
    assert len(trimmed) == width and trimmed.endswith("x…")
    assert data(env)["sessions"][0]["prompt"] == "x" * 200


# --- project names ----------------------------------------------------------------------


def place(row: str) -> str:
    """The project column, and the worktree and relpath tag that follows the time."""
    fields = row.replace("(cwd missing) ", "").split()
    return fields[0] + (fields[4] if fields[4].startswith(("@", "/")) else "")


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
    assert row.split()[0] == "al" and "(cwd missing) @gone" in row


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
    assert str(alpha).endswith(place(row).lstrip("…")) and "unresolved" not in footer(result)
    assert data(env)["sessions"][0]["project"] is None and data(env)["sessions"][0]["cwd"] == str(alpha)


def test_invalid_path_keeps_its_path_and_is_counted(env):
    """tasks answers `invalid` for one path it cannot read (permission, a stale mount);
    that row keeps its path and the footer counts it, and the rest still list."""
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha)
    claude_session(env.home / ".claude", SID2, beta, age_s=60)
    projects(env, al=alpha, be=beta)
    env.extra["TASKS_STUB_STATUS"] = json.dumps({"/alpha": "invalid"})
    result = env.run("sessions")
    first, second = [place(row) for row in rows(result)]
    assert str(alpha).endswith(first.lstrip("…")) and second == "be"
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
    assert place(strip(row)) == "al@w?]0;t?/a?b?2J"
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


def test_no_sendable_cwd_makes_no_resolve_call(env, tmp_path):
    history(env.home / ".claude", prompt(SID, env.project("alpha") / "a\nb", "newline"))
    transcript(env.home / ".claude", SID)
    log = tmp_path / "resolve.log"
    result = env.run("sessions", TASKS_STUB_LOG=str(log))
    assert len(rows(result)) == 1 and "unresolved cwds: 1" in footer(result)
    assert not log.exists()


def test_storage_row_with_a_relpath_is_an_error(env):
    """The contract leaves relpath empty when a storage match names no worktree."""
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
    assert row.split()[0].endswith("/x?") and row.endswith("(cwd missing) odd ? prompt")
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


def test_an_empty_listing_does_not_depend_on_tasks(env):
    (env.bin / "tasks").unlink()
    assert rows(env.run("sessions")) == []
    assert data(env)["sessions"] == []


def test_launch_uses_the_cwd_not_the_project_name(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    assert launched(env.run("sessions", "-i", input="1\n"))["cwd"] == str(alpha)


# --- visibility and filters -------------------------------------------------------------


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
    assert first.split()[1:4] == ["codex", TID[-8:], "2m"]
    assert first.endswith("ordinary-row")
    assert second.split()[1:4] == ["codex", TID2[-8:], "unknown"]
    assert second.endswith("bad-stamp")
    assert footer(plain).startswith("2 of 2 shown")
    painted = env.run("sessions", "--archived", "--color", "always", COLORTERM="truecolor")
    assert painted.returncode == 0, painted.stderr
    assert strip(painted.stdout) == plain.stdout
    resumed = launched(env.run("sessions", "--archived", "-i", input="2\n"))
    assert resumed["tool"] == "codex" and TID2 in resumed["argv"] and resumed["cwd"] == str(project)


def test_age_formats_valid_and_out_of_range_timestamps():
    from hq_cli import listing

    now_ms = 1_760_000_000_000
    assert listing.age(now_ms - 5_000, now_ms) == "now"
    assert listing.age(now_ms - 5 * 60_000, now_ms) == "5m"
    assert listing.age(now_ms - 2 * 3_600_000, now_ms) == "2h"
    assert listing.age(now_ms - 3 * 86_400_000, now_ms) == "3d"
    assert listing.age(0, now_ms) == datetime.fromtimestamp(0).strftime("%Y-%m-%d")
    assert listing.age(-62167219200000, now_ms) == "unknown"
    assert listing.age(-10**20, now_ms) == "unknown"


def excluded(env, harness: str, *args: str) -> dict[str, int]:
    return data(env, *args)["excluded"][harness]


def test_empty_preview_codex_rows_stay_hidden_and_uncounted(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [
        thread(env.home / ".codex", TID, project, preview=""),
        thread(env.home / ".codex", TID2, project, preview="", source="exec"),
        thread(env.home / ".codex", TID3, project, preview="", rollout=False),
    ])
    result = env.run("sessions", "--archived")
    assert rows(result) == [] and "excluded" not in footer(result)
    assert excluded(env, "codex", "--archived") == {"non-interactive": 0, "transcript gone": 0}


def test_archived_codex_rows_are_counted_only_with_archived(env):
    project = env.project("alpha")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, project, archived=1, source="exec"),
                                   thread(env.home / ".codex", TID2, project, archived=1, rollout=False)])
    assert "excluded" not in footer(env.run("sessions"))
    assert excluded(env, "codex") == {"non-interactive": 0, "transcript gone": 0}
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
    assert set(data(env, "--harness", "codex")["excluded"]) == {"codex"}


def test_absent_home_is_named_not_an_error(env):
    shutil.rmtree(env.home / ".codex-work")
    result = env.run("sessions")
    assert "absent: codex-work" in footer(result)


def test_line_separator_inside_a_prompt_keeps_the_line_whole(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"), display="before\u2028after")
    result = env.run("sessions")
    assert len(rows(result)) == 1 and "skipped" not in footer(result)
    assert set(data(env)["skipped"]["claude"].values()) == {0}


def test_blank_history_lines_are_skipped_not_malformed(env):
    claude_session(env.home / ".claude", SID, env.project("alpha"))
    history(env.home / ".claude", "", "   ", "\t")
    result = env.run("sessions")
    assert len(rows(result)) == 1 and "skipped" not in footer(result)
    assert set(data(env)["skipped"]["claude"].values()) == {0}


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
    assert "excluded: codex 1 transcript gone" in footer(env.run("sessions"))
    assert excluded(env, "codex") == {"non-interactive": 0, "transcript gone": 1}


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
                              input=input, text=True,
                              env={"HOME": str(env.home), "PATH": str(env.bin), **env.extra})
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
    assert out["tool"] == second[1]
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
    assert out["tool"] == third[1]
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


# --- --task filtering and resume --------------------------------------------------------


def task_payload(task_id: str, *, claim: dict | None = None, park: dict | None = None,
                 notes: list[dict] | None = None) -> dict:
    task: dict = {"id": task_id, "title": "Example task", "status": "doing"}
    if notes is not None:
        task["notes"] = notes
    payload: dict = {"task": task, "warnings": []}
    if claim is not None:
        payload["claim"] = claim
    if park is not None:
        payload["park"] = park
    return payload


def test_task_ownership_order_alias_normalization_and_dedup(env):
    alpha, beta = env.project("alpha"), env.project("beta")
    # Deliberately make older-ownership sessions newer on disk so ordering proves ownership priority.
    claude_session(env.home / ".claude", SID, alpha, display="claim-primary", age_s=3600)
    claude_session(env.home / ".claude-work", SID2, beta, display="park-work", age_s=1800)
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, alpha, age_s=2400, name="claim-root")])
    codex_db(env.home / ".codex-work", [thread(env.home / ".codex-work", TID3, beta, age_s=10, name="note-older")])
    agy_db(env.home / ".gemini" / "antigravity-cli",
           [agy_row(env.home / ".gemini" / "antigravity-cli", AID, alpha, age_s=60, title="note-newer")])
    stub_tasks(env, {
        "hq-111111": task_payload(
            "hq-111111",
            claim={"session": f"claude-code:{SID}", "root_session": f"codex:{TID}",
                   "host": "other-host", "live": False},
            park={"session": f"claude:{SID2}", "host": "other-host"},
            notes=[
                {"at": "2026-12-20T01:00:00Z", "text": "oldest", "harness_session": f"codex:{TID3}"},
                {"at": "2026-12-20T02:00:00Z", "text": "dupes", "harness_session": f"claude-code:{SID2}",
                 "root_session": f"codex:{TID}"},
                {"at": "2026-12-20T03:00:00Z", "text": "unstamped"},
                {"at": "2026-12-20T04:00:00Z", "text": "newest", "harness_session": f"agy:{AID}"},
            ],
        )
    })
    result = env.run("sessions", "--task", "hq-111111")
    assert [row.split()[-1] for row in rows(result)] == [
        "claim-primary", "claim-root", "park-work", "note-newer", "note-older",
    ]
    assert [row["home"] for row in data(env, "--task", "hq-111111")["sessions"]] == [
        "claude", "codex", "claude-work", "agy", "codex-work"]
    line = footer(result)
    assert line.startswith("task hq-111111: 5 of 5 shown")
    assert "unmatched:" not in line
    limited = env.run("sessions", "--task", "hq-111111", "-n", "2")
    assert [row.split()[-1] for row in rows(limited)] == ["claim-primary", "claim-root"]
    assert footer(limited).startswith("task hq-111111: 2 of 5 shown")


def test_task_bare_claim_session_infers_slug_and_falls_back_across_adapters(env):
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha, display="claude-bare")
    claude_session(env.home / ".claude-work", SID2, beta, display="claude-work-only")
    codex_db(env.home / ".codex", [
        thread(env.home / ".codex", TID, alpha, age_s=120, name="codex-worker"),
        thread(env.home / ".codex", TID2, alpha, age_s=60, name="codex-root"),
    ])
    host = socket.gethostname()
    stub_tasks(env, {
        "hq-222222": task_payload(
            "hq-222222",
            claim={"session": SID, "host": host, "live": True, "pid": 9001},
            notes=[{"at": "2026-12-21T00:00:00Z", "text": "stamped", "harness_session": f"claude-code:{SID}"}],
        ),
        "hq-222223": task_payload(
            "hq-222223",
            claim={"session": TID, "root_session": f"codex:{TID2}", "host": host, "live": False},
        ),
        "hq-222224": task_payload(
            "hq-222224",
            claim={"session": SID2, "host": host, "live": False},
        ),
    })
    res1 = env.run("sessions", "--task", "hq-222222")
    assert [row.split()[-1] for row in rows(res1)] == ["claude-bare"]
    assert f"active claim on this host ({host}, pid 9001): claude-code:{SID}" in footer(res1)

    res2 = env.run("sessions", "--task", "hq-222223")
    assert [row.split()[-1] for row in rows(res2)] == ["codex-worker", "codex-root"]

    res3 = env.run("sessions", "--task", "hq-222224")
    assert [row["home"] for row in data(env, "--task", "hq-222224")["sessions"]] == ["claude-work"]
    assert [row.split()[-1] for row in rows(res3)] == ["claude-work-only"]


def test_task_opaque_colon_in_session_id(env):
    alpha = env.project("alpha")
    opaque = "opaque:part:one"
    claude_session(env.home / ".claude", opaque, alpha, display="colon-id")
    stub_tasks(env, {
        "hq-222225": task_payload(
            "hq-222225",
            notes=[{"at": "2026-12-21T00:00:00Z", "text": "stamped", "harness_session": f"claude-code:{opaque}"}],
        ),
    })
    result = env.run("sessions", "--task", "hq-222225")
    assert [row.split()[-1] for row in rows(result)] == ["colon-id"]


def test_task_archived_session_diagnostic_and_inclusion(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="live-claude")
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID2, alpha, archived=1, name="archived-codex")])
    stub_tasks(env, {
        "hq-333331": task_payload(
            "hq-333331",
            park={"session": f"codex:{TID2}", "host": "box-a"},
            notes=[{"at": "2026-12-21T00:00:00Z", "text": "live", "harness_session": f"claude-code:{SID}"}],
        ),
        "hq-333332": task_payload(
            "hq-333332",
            park={"session": f"codex:{TID2}", "host": "box-a"},
        ),
    })
    partial = env.run("sessions", "--task", "hq-333331")
    assert [row.split()[-1] for row in rows(partial)] == ["live-claude"]
    assert f"codex:{TID2} (archived; pass --archived)" in footer(partial)

    with_arch = env.run("sessions", "--task", "hq-333331", "--archived")
    assert [row.split()[-1] for row in rows(with_arch)] == ["archived-codex", "live-claude"]
    assert "unmatched:" not in footer(with_arch)

    only_arch_fail = env.run("sessions", "--task", "hq-333332")
    assert only_arch_fail.returncode == 1
    assert f"codex:{TID2}" in only_arch_fail.stderr and "archived; pass --archived" in only_arch_fail.stderr

    only_arch_ok = launched(env.run("sessions", "--task", "hq-333332", "--archived", "-i", input="1\n"))
    assert only_arch_ok["tool"] == "codex" and TID2 in only_arch_ok["argv"]

    # Archived session outside --here reports `archived, outside --here` rather than `pass --archived`.
    checkout = env.project("repo-arch")
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)
    outside_arch = env.run("sessions", "--task", "hq-333332", "--here", cwd=checkout)
    assert outside_arch.returncode == 1
    assert f"codex:{TID2} (archived, outside --here)" in outside_arch.stderr
    assert "pass --archived" not in outside_arch.stderr


def test_task_unmatched_diagnostics_in_footer_and_zero_match_failure(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="healthy")
    history(env.home / ".claude", prompt(SID2, alpha, "pruned"))   # no transcript -> transcript gone
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, alpha, source="exec")])
    agy_db(env.home / ".gemini" / "antigravity-cli",
           [agy_row(env.home / ".gemini" / "antigravity-cli", AID, None)])
    missing_id = "019e9999-0000-7000-8000-000000000099"
    stub_tasks(env, {
        "hq-444441": task_payload(
            "hq-444441",
            park={"session": f"codex:{missing_id}", "host": "vega"},
            notes=[
                {"at": "2026-12-20T01:00:00Z", "text": "n1", "harness_session": f"claude-code:{SID}"},
                {"at": "2026-12-20T02:00:00Z", "text": "n2", "harness_session": f"claude-code:{SID2}"},
                {"at": "2026-12-20T03:00:00Z", "text": "n3", "harness_session": f"codex:{TID}"},
                {"at": "2026-12-20T04:00:00Z", "text": "n4", "harness_session": f"agy:{AID}"},
                {"at": "2026-12-20T05:00:00Z", "text": "n5", "harness_session": "bogus:xyz-1"},
            ],
        ),
        "hq-444442": task_payload(
            "hq-444442",
            claim={"session": f"codex:{missing_id}", "host": "remote-box", "live": False},
            notes=[
                {"at": "2026-12-20T01:00:00Z", "text": "n1", "harness_session": f"claude-code:{SID2}"},
                {"at": "2026-12-20T02:00:00Z", "text": "n2", "harness_session": "sid:42"},
            ],
        ),
        "hq-444443": task_payload("hq-444443", notes=[{"at": "2026-12-20T01:00:00Z", "text": "plain"}]),
    })
    partial = env.run("sessions", "--task", "hq-444441")
    assert [row.split()[-1] for row in rows(partial)] == ["healthy"]
    line = footer(partial)
    assert f"codex:{missing_id} (absent on this host; recorded on vega)" in line
    assert f"claude-code:{SID2} (transcript gone)" in line
    assert f"codex:{TID} (non-interactive)" in line
    assert f"agy:{AID} (no workspace)" in line
    assert "bogus:xyz-1 (unknown harness slug)" in line

    zero = env.run("sessions", "--task", "hq-444442")
    assert zero.returncode == 1
    assert "Traceback" not in zero.stderr
    assert f"codex:{missing_id} (absent on this host; recorded on remote-box)" in zero.stderr
    assert f"claude-code:{SID2} (transcript gone)" in zero.stderr
    assert "sid:42 (unknown harness slug)" in zero.stderr

    empty = env.run("sessions", "--task", "hq-444443")
    assert empty.returncode == 1
    assert "hq-444443" in empty.stderr and "no harness sessions" in empty.stderr


def test_task_composes_with_harness_home_here_and_color(env):
    checkout = env.project("repo")
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)
    outside = env.project("other")
    claude_session(env.home / ".claude", SID, checkout, display="in-repo")
    codex_db(env.home / ".codex-work", [thread(env.home / ".codex-work", TID, outside, name="work-outside")])
    projects(env, rp=checkout, ot=outside)
    stub_tasks(env, {
        "hq-555551": task_payload(
            "hq-555551",
            notes=[
                {"at": "2026-12-20T01:00:00Z", "text": "n1", "harness_session": f"claude-code:{SID}"},
                {"at": "2026-12-20T02:00:00Z", "text": "n2", "harness_session": f"codex:{TID}"},
            ],
        ),
    })
    by_harness = env.run("sessions", "--task", "hq-555551", "--harness", "codex")
    assert [row.split()[-1] for row in rows(by_harness)] == ["work-outside"]
    assert "claude" not in footer(by_harness)

    no_harness = env.run("sessions", "--task", "hq-555551", "--harness", "agy")
    assert no_harness.returncode == 1
    assert "filtered by --harness" in no_harness.stderr

    by_home = env.run("sessions", "--task", "hq-555551", "--home", "work")
    assert [row.split()[-1] for row in rows(by_home)] == ["work-outside"]
    assert f"claude-code:{SID} (absent in work home on this host)" in footer(by_home)

    by_here = env.run("sessions", "--task", "hq-555551", "--here", cwd=checkout)
    [here_row] = rows(by_here)
    assert here_row.split()[-1] == "in-repo" and place(here_row) == "rp"
    assert f"codex:{TID} (outside --here)" in footer(by_here)

    plain = env.run("sessions", "--task", "hq-555551", "--color", "never")
    painted = env.run("sessions", "--task", "hq-555551", "--color", "always", COLORTERM="truecolor")
    assert plain.returncode == 0 and painted.returncode == 0
    assert strip(painted.stdout) == plain.stdout


def test_task_live_claim_surfacing_variants(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="claimed-row")
    host = socket.gethostname()
    stub_tasks(env, {
        "hq-666661": task_payload(
            "hq-666661",
            claim={"session": f"claude-code:{SID}", "host": host, "live": True, "unverified": "pid view mismatch"},
        ),
        "hq-666662": task_payload(
            "hq-666662",
            claim={"session": f"claude-code:{SID}", "host": "other-box", "live": True},
        ),
        "hq-666663": task_payload(
            "hq-666663",
            claim={"session": f"claude-code:{SID}", "host": host, "live": False},
        ),
    })
    unv = footer(env.run("sessions", "--task", "hq-666661"))
    assert f"active claim on this host ({host}, unverified: pid view mismatch): claude-code:{SID}" in unv
    remote = footer(env.run("sessions", "--task", "hq-666662"))
    assert f"active claim on other-box: claude-code:{SID}" in remote
    stale = footer(env.run("sessions", "--task", "hq-666663"))
    assert "active claim" not in stale


def test_task_interactive_opens_picker_and_preserves_launch_guards(env):
    alpha = env.project("alpha")
    path = claude_session(env.home / ".claude-work", SID, alpha, display="work-target")
    host = socket.gethostname()
    stub_tasks(env, {
        "hq-777771": task_payload(
            "hq-777771",
            claim={"session": f"claude-code:{SID}", "host": host, "live": True, "pid": 5150},
        ),
    })
    # Single match under -i still opens picker: empty answer launches nothing.
    cancelled = env.run("sessions", "--task", "hq-777771", "-i", input="\n")
    assert cancelled.returncode == 1
    assert "no session picked" in cancelled.stderr
    assert f"active claim on this host ({host}, pid 5150)" in cancelled.stdout
    assert '"tool"' not in cancelled.stdout

    # Confirming launches with work home env and per-home flags.
    res = env.run("sessions", "--task", "hq-777771", "-i", input="1\n")
    out = launched(res)
    assert out["tool"] == "claude"
    assert out["argv"] == ["--dangerously-skip-permissions", "--resume", SID]
    assert out["cwd"] == str(alpha)
    assert out["CLAUDE_CONFIG_DIR"] == str(env.home / ".claude-work")

    # Closed pipe refuses launch.
    closed = run_closed(env, "sessions", "--task", "hq-777771", "-i", input="1\n")
    assert closed.returncode == 1 and "nothing launched" in closed.stderr

    # ops-policy route-resume refusal blocks launch.
    config = env.home / ".config/tasks"
    config.mkdir(parents=True, exist_ok=True)
    (config / "records-route.enrolled").write_text("1\n")
    env.script("ops-policy", f"#!{sys.executable}\nimport sys\nsys.exit('blocked by route-resume')\n")
    refused = env.run("sessions", "--task", "hq-777771", "-i", input="1\n",
                      XDG_CONFIG_HOME=str(config.parent))
    assert refused.returncode == 1 and "blocked by route-resume" in refused.stderr
    assert '"tool"' not in refused.stdout
    (config / "records-route.enrolled").unlink()

    # Disappeared transcript during fzf pick refuses launch.
    env.script("fzf", FZF_STUB.format(python=sys.executable))
    gone_tx = env.run("sessions", "--task", "hq-777771", "-i", FZF_PICK="1", FZF_DELETE=str(path))
    assert gone_tx.returncode == 1 and str(path) in gone_tx.stderr
    assert '"tool"' not in gone_tx.stdout

    # Missing cwd refuses launch.
    gone_dir = env.root / "gone-cwd"
    claude_session(env.home / ".claude", SID2, gone_dir, display="gone-dir")
    stub_tasks(env, {"hq-777772": task_payload("hq-777772", park={"session": f"claude-code:{SID2}", "host": host})})
    gone_res = env.run("sessions", "--task", "hq-777772", "-i", FZF_PICK="1")
    assert gone_res.returncode == 1 and str(gone_dir) in gone_res.stderr
    assert '"tool"' not in gone_res.stdout


def test_task_show_error_paths_and_hostile_input(env):
    # Unknown task id.
    unknown = env.run("sessions", "--task", "hq-000000")
    assert unknown.returncode == 1
    assert "tasks show" in unknown.stderr and "hq-000000" in unknown.stderr
    assert "Traceback" not in unknown.stderr

    # Flag-like task id is passed after `--`, not parsed as a `tasks show` flag.
    flag_like = env.run("sessions", "--task=--help")
    assert flag_like.returncode == 1
    assert "tasks show --help" in flag_like.stderr and "Traceback" not in flag_like.stderr

    # Empty / whitespace task id fails cleanly.
    blank = env.run("sessions", "--task", "   ")
    assert blank.returncode == 1 and "task id" in blank.stderr and "Traceback" not in blank.stderr

    # Missing tasks binary.
    tasks_bin = env.bin / "tasks"
    saved = tasks_bin.read_text()
    tasks_bin.unlink()
    missing = env.run("sessions", "--task", "hq-111111")
    assert missing.returncode == 1 and "tasks" in missing.stderr and "PATH" in missing.stderr
    tasks_bin.write_text(saved)
    tasks_bin.chmod(0o755)

    # Invalid JSON and unexpected schema shapes.
    bad_json = env.run("sessions", "--task", "hq-111111", TASKS_STUB_SHOW_RAW="{bad")
    assert bad_json.returncode == 1 and "tasks show" in bad_json.stderr and "Traceback" not in bad_json.stderr

    for bad_payload in (
        {"task": []},
        {"task": {"id": "hq-1"}, "claim": {"session": "", "host": "h", "live": False}},
        {"task": {"id": "hq-1"}, "claim": {"session": "codex:1", "host": "h", "live": "yes"}},
        {"task": {"id": "hq-1"}, "claim": "not-a-dict"},
        {"task": {"id": "hq-1"}, "park": {"session": ""}},
        {"task": {"id": "hq-1", "notes": "not-a-list"}},
        {"task": {"id": "hq-1", "notes": [{"harness_session": 123}]}},
    ):
        res = env.run("sessions", "--task", "hq-1", TASKS_STUB_SHOW_RAW=json.dumps(bad_payload))
        assert res.returncode == 1 and "tasks show" in res.stderr and "Traceback" not in res.stderr

    # Non-UTF-8 bytes from `tasks show` fail visibly as a TaskSessionError without a traceback.
    bad_utf8 = env.run("sessions", "--task", "hq-111111", TASKS_STUB_SHOW_BAD_UTF8="1")
    assert bad_utf8.returncode == 1
    assert "tasks show" in bad_utf8.stderr and "Traceback" not in bad_utf8.stderr

    # Control characters in failing `--task` ids or `tasks show` error details are sanitized on stderr.
    ctrl_id = env.run("sessions", "--task", "hq-\x1b[31mred")
    assert ctrl_id.returncode == 1
    assert "\x1b" not in ctrl_id.stderr and "hq-?[31mred" in ctrl_id.stderr

    # Control characters and lone surrogates in task session strings are sanitized in footer.
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="clean")
    hostile = '{"task": {"id": "hq-8", "notes": [{"harness_session": "claude-code:' + SID + '"}]}, ' \
              '"park": {"session": "bogus:x\\u001b[31m\\udcff", "host": "h\\u0007"}}'
    sanitized = env.run("sessions", "--task", "hq-8", "--color", "never",
                        TASKS_STUB_SHOW_RAW=hostile, PYTHONIOENCODING="utf-8")
    assert sanitized.returncode == 0, sanitized.stderr
    assert "\x1b" not in sanitized.stdout and "\x07" not in sanitized.stdout
    assert "bogus:x?[31m?" in footer(sanitized)


