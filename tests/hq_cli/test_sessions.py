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
    FZF_STUB, NOW_MS, SID, SID2, TID, TID2, TID3, TOOL,
    claude_session, codex_db, env, footer, history, labels, launched,
    populate_all, projects, prompt, rows, strip, thread, transcript,
)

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


