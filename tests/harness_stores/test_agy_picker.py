"""Antigravity (`agy`) picker and launch contracts through the `hq sessions` entry point."""
import json
import os
import sqlite3
import subprocess

import pytest

from sessions_testing import (  # noqa: F401  (env is a pytest fixture)
    AGY_COLUMNS, AID, AID2, SID,
    agy_db, agy_row, claude_session, env, footer, labels, launched, populate_all, rows,
)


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


