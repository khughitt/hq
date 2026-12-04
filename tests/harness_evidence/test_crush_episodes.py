"""Native Crush positions, lifecycle attribution and reviewed evidence."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sqlite3

import pytest

from harness_evidence import sqlite_store, sqlite_store

SCRIPT = Path(__file__).resolve().parents[2] / "agents/bin/session-episodes"
TASK = "hq-000001"
T = 1_700_000_000


def part(kind, **data):
    return {"type": kind, "data": data}


def call(provider="duplicate"):
    return part("tool_call", id=provider, name="bash",
                input=json.dumps({"command": f"tasks start {TASK}"}), started_at_ms=T * 1000 + 5)


def result(provider="duplicate", *, error=False):
    return part("tool_result", tool_call_id=provider, name="bash",
                content=json.dumps({"id": TASK, "warnings": []}), is_error=error)


def write_database(path, sessions):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE sessions(id TEXT PRIMARY KEY, parent_session_id, title, message_count,
                                  created_at, updated_at, channel);
            CREATE TABLE messages(id, session_id, role, parts, is_summary_message, created_at);
        """)
        for sid, parent, channel, messages in sessions:
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (sid, parent, "Title", len(messages), T, T + 60, channel))
            db.executemany("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?)",
                           [(mid, sid, role, json.dumps(parts), summary, T + second)
                            for mid, role, parts, second, summary in messages])
        db.commit()
    return path


def story(*, error=False, reason="end_turn"):
    return [
        ("z-pre", "user", [part("text", text="Go")], 0, 0),
        ("call.one", "assistant", [call()], 0, 0),
        ("result", "tool", [result(error=error)], 1, 0),
        ("finish", "assistant", [part("text", text="Done."), part("finish", reason=reason, time=T + 2)], 2, 0),
        ("next", "user", [part("text", text="Is it still running?")], 4, 0),
    ]


@pytest.fixture(autouse=True)
def worker(monkeypatch):
    if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") != "1":
        monkeypatch.setattr(sqlite_store, "_worker_command", lambda *_: sqlite_store._python_command())


def decode(path):
    assert importlib.util.find_spec("harness_evidence.crush") is not None, "Crush decoder unavailable"
    from harness_evidence.crush import decode_sessions
    return {row.metadata.id: row for row in decode_sessions(path)}


def test_crush_native_positions_and_human_provenance(tmp_path):
    messages = story()
    messages.extend([
        ("generated", "user", [part("text", text="synthetic", hidden=True),
                              part("text", text="Ask", context="host notes")], 6, 0),
        ("shell", "user", [part("text", text="wrapper"), part("shell_command", command="pwd")], 6, 0),
        ("agent", "user", [part("text", text="dispatch"), part("sub_agent_report", output="result")], 6, 0),
        ("summary", "user", [part("text", text="compacted")], 7, 1),
        ("unexpected", "assistant", [part("other", text="uncategorized")], 7, 0),
    ])
    db = write_database(tmp_path / "store/crush.db", [
        ("root", None, None, messages), ("child", "root", None, story()),
        ("bridge", None, "bridge", story()),
    ])
    rows = decode(db)
    events = rows["root"].events
    assert [e.position for e in events if e.position[1] == -1][:2] == [("z-pre", -1), ("call.one", -1)]
    assert [(e.text, e.context, e.basis) for e in events if e.kind == "human"] == [
        ("Go", "", "convention"), ("Is it still running?", "", "convention"), ("Ask", "host notes", "convention"),
    ]
    assert not any(e.kind == "human" for key in ("bridge", "child") for e in rows[key].events)
    assert next(e for e in events if e.kind == "tool_result").call_position == ("call.one", 0)
    assert next(e for e in events if e.kind == "tool_call").at_ms == T * 1000 + 5
    assert next(e for e in events if e.kind == "finish").finish == "completed"
    assert rows["root"].unsupported == 1


def test_crush_only_pairs_a_unique_pending_provider_id(tmp_path):
    rows = [
        ("a", "assistant", [call()], 0, 0), ("a-result", "tool", [result()], 1, 0),
        ("b", "assistant", [call()], 2, 0), ("b-result", "tool", [result(error=True)], 3, 0),
        ("c", "assistant", [call(), call()], 4, 0), ("ambig", "tool", [result()], 5, 0),
        ("bad", "assistant", [part("tool_call", id="bad", name="bash", input='{"command":4}')], 6, 0),
    ]
    db = write_database(tmp_path / "store/crush.db", [("s", None, None, rows)])
    events = decode(db)["s"].events
    assert [(e.call_position, e.error) for e in events if e.kind == "tool_result"] == [
        (("a", 0), False), (("b", 0), True), (None, False),
    ]
    assert next(e for e in events if e.position == ("bad", 0)).command is None


@pytest.fixture
def episode_cli(tmp_path, monkeypatch, capsys):
    namespace = runpy.run_path(str(SCRIPT))["main"].__globals__
    records = tmp_path / "records"
    tasks = records / "tasks"
    tasks.mkdir(parents=True)
    (tasks / f"{TASK}.md").write_text("---\nstatus: doing\n---\n")
    monkeypatch.setitem(namespace, "resolve_ids", lambda names, env: ({"hq": records}, {name: name for name in names}))
    monkeypatch.setitem(namespace, "task_copies", lambda _: ([tasks], []))
    registry = tmp_path / "registry"
    registry.mkdir()
    out = tmp_path / "episodes.jsonl"
    env = {"HOME": str(tmp_path / "home"), "SESSION_LOGS_CRUSH": str(registry)}

    def register(*dbs):
        (registry / "projects.json").write_text(json.dumps({"projects": [
            {"path": str(db.parent.parent), "data_dir": str(db.parent)} for db in dbs
        ]}))

    def cli(*args, expected=0):
        found = namespace["main"](list(args), env)
        streams = capsys.readouterr()
        assert found == expected, streams.err
        return streams

    def extract(*harnesses):
        scope = [item for harness in harnesses for item in ("--harness", harness)]
        summary = json.loads(cli("extract", *scope, "--out", str(out)).err)
        return [json.loads(line) for line in out.read_text().splitlines()], summary

    return register, extract, cli, out


def test_crush_is_explicit_and_shared_db_sessions_keep_distinct_episodes(episode_cli, tmp_path):
    register, extract, cli, out = episode_cli
    default = extract()
    one = write_database(tmp_path / "one #%" / ".crush/crush.db", [
        ("s:one", None, None, story()), ("s:two", None, None, story()),
    ])
    two = write_database(tmp_path / "two/.crush/crush.db", [("s:one", None, None, story())])
    register(one, two, tmp_path / "missing/.crush/crush.db")
    assert extract() == default
    episodes, summary = extract("crush", "codex")
    assert summary["crush"]["databases"] == 2 and summary["crush"]["absent"] == 1
    assert len(episodes) == len({row["id"] for row in episodes}) == 3
    assert len({row["session_key"] for row in episodes}) == 3
    assert all(len(row["crush_evidence_sha256"]) == 64 for row in episodes)
    for episode in episodes:
        ref = episode["source_refs"][0]
        assert ref.startswith("crush:s%3A") and ref.endswith("#Mcall.one.0")
        shown = cli("show", episode["id"], "--episodes", str(out)).out
        assert "Done." in shown and "Is it still running?" in shown


@pytest.mark.parametrize("change", ["result", "delete", "next", "insert", "reorder"])
def test_crush_rejects_changed_evidence_before_review_writes(episode_cli, tmp_path, change):
    register, extract, cli, out = episode_cli
    path = write_database(tmp_path / "one/.crush/crush.db", [("s", None, None, story())])
    register(path)
    row, = extract("crush")[0]
    tail = (row["id"], "--episodes", str(out))
    for verb in ("label", "confirm"):
        cli(verb, row["id"], "yes", "--episodes", str(out))
    sidecars = [out.with_name(f"episodes.{kind}.jsonl") for kind in ("anchors", "labels")]
    before = [file.read_bytes() for file in sidecars]
    assert all(json.loads(data)["crush_evidence_sha256"] == row["crush_evidence_sha256"] for data in before)
    with closing(sqlite3.connect(path)) as db:
        if change == "delete":
            db.execute("DELETE FROM messages WHERE id='result'")
        elif change == "reorder":
            db.execute("UPDATE messages SET created_at=? WHERE id='result'", (T-1,))
        elif change == "insert":
            db.execute("INSERT INTO messages VALUES ('new', 's', 'user', ?, 0, ?)",
                       (json.dumps([part("text", text="Earlier next input")]), T+3))
        else:
            db.execute("UPDATE messages SET parts=? WHERE id=?",
                       (json.dumps([part("text", text="Edited evidence")]), change))
        db.commit()
    assert "re-run extract" in cli("show", *tail, expected=2).err
    for verb in ("label", "confirm"):
        assert "re-run extract" in cli(verb, row["id"], "no", "--episodes", str(out), expected=2).err
    assert [file.read_bytes() for file in sidecars] == before
    _, summary = extract("crush")
    if change in ("next", "insert"):
        assert summary["stale_labels"] == 1
    else:
        assert summary["stale_confirmations"] == 1


@pytest.mark.parametrize(("error", "reason", "outcome"), [
    (True, "end_turn", None),
    (False, "canceled", "interrupted"),
    (False, "stop", "unknown"),
])
def test_crush_native_failure_or_unknown_turn_cannot_be_an_episode(episode_cli, tmp_path, error, reason, outcome):
    register, extract, _, out = episode_cli
    db = write_database(tmp_path / ".crush/crush.db", [("s", None, None, story(error=error, reason=reason))])
    register(db)
    rows, summary = extract("crush")
    assert not rows
    if outcome:
        assert summary["turns"][outcome] == 1
    else:
        candidate = json.loads(out.with_name("episodes.candidates.jsonl").read_text())
        assert candidate["reason"] == "error-output" and len(candidate["crush_evidence_sha256"]) == 64



def test_crush_digest_binds_an_absent_next_human_and_an_edited_paired_result(episode_cli, tmp_path):
    register, extract, cli, out = episode_cli
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, story()[:-1])])
    register(path)
    original, = extract("crush")[0]
    assert original["next_human_at"] is None
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO messages VALUES ('next', 's', 'user', ?, 0, ?)",
                   (json.dumps([part("text", text="First next input")]), T+4))
        db.commit()
    assert "re-run extract" in cli("show", original["id"], "--episodes", str(out), expected=2).err
    added, = extract("crush")[0]
    payload = result()
    payload["data"]["content"] += "\nFollow-up detail"
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE messages SET parts=? WHERE id='result'", (json.dumps([payload]),))
        db.commit()
    assert "re-run extract" in cli("show", added["id"], "--episodes", str(out), expected=2).err
    changed, = extract("crush")[0]
    assert changed["id"] == added["id"]
    assert changed["crush_evidence_sha256"] != added["crush_evidence_sha256"]


def test_crush_nonassistant_stop_markers_preserve_human_and_tool_evidence(episode_cli, tmp_path):
    register, extract, _, _ = episode_cli
    events = story()
    for _, role, parts, timestamp, _ in events:
        if role in ("user", "tool"):
            parts.append(part("finish", reason="stop", time=T+timestamp))
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, events)])
    register(path)
    rows, summary = extract("crush")
    row, = rows
    assert row["next_human_at"] == (T+4)*1000
    assert summary["crush"]["malformed"] == summary["crush"]["unsupported"] == 0
    assert [e.position for e in decode(path)["s"].events if e.kind == "message_finish"] == [
        ("z-pre", 1), ("result", 1), ("next", 1),
    ]


def test_crush_same_second_native_times_produce_a_valid_episode_interval(episode_cli, tmp_path):
    register, extract, _, _ = episode_cli
    rows = [(mid, role, parts, 0, summary) for mid, role, parts, _, summary in story()]
    rows[2][2][0]["data"]["finished_at_ms"] = T * 1000 + 20
    rows[3][2][1]["data"]["time"] = T
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, rows)])
    register(path)
    episode, = extract("crush")[0]
    assert episode["started_at"] == T * 1000 + 5
    assert episode["ended_at"] == episode["next_human_at"] == T * 1000 + 20
    assert next(e for e in decode(path)["s"].events if e.kind == "finish").at_ms == T * 1000


@pytest.mark.parametrize("kind", ["sub_agent_report", "shell_command", "binary"])
def test_crush_prior_turn_cannot_borrow_later_finish_after_nonhuman_input(episode_cli, tmp_path, kind):
    register, extract, _, _ = episode_cli
    rows = story()
    rows.insert(3, ("report", "user", [part(kind, output="Synthetic invocation")], 2, 0))
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, rows)])
    register(path)
    episodes, summary = extract("crush")
    assert not episodes and summary["turns"]["unknown"] == 1


def test_crush_uses_recorded_tool_name_to_disambiguate_provider_id(tmp_path):
    rows = [
        ("a", "assistant", [call(), part("tool_call", id="duplicate", name="read", input="{}")], 0, 0),
        ("read-result", "tool", [part("tool_result", tool_call_id="duplicate", name="read",
                                    content="fixture", is_error=False)], 0, 0),
        ("bash-result", "tool", [result()], 0, 0),
    ]
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, rows)])
    events = decode(path)["s"].events
    assert [(e.tool, e.call_position) for e in events if e.kind == "tool_result"] == [
        ("read", ("a", 1)), ("bash", ("a", 0)),
    ]


@pytest.mark.parametrize("payload", [
    part("tool_result", content="missing provider identity"),
    part("tool_result", tool_call_id="unpaired", content="no pending call", is_error=False),
])
def test_crush_malformed_or_unpaired_user_result_starts_a_boundary(episode_cli, tmp_path, payload):
    register, extract, _, _ = episode_cli
    rows = story()
    rows.insert(3, ("result-shaped-input", "user", [payload], 2, 0))
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, rows)])
    register(path)
    episodes, summary = extract("crush")
    assert not episodes and summary["turns"]["unknown"] == 1


def test_crush_valid_paired_user_result_continues_the_invocation(episode_cli, tmp_path):
    register, extract, _, _ = episode_cli
    rows = story()
    mid, _, parts, second, summary = rows[2]
    rows[2] = (mid, "user", parts, second, summary)
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, rows)])
    register(path)
    episode, = extract("crush")[0]
    assert episode["anchor_source"] == "result"


@pytest.mark.parametrize(("subcommand", "output_field"), [("park", "parked_at"), ("done", "closed_at")])
def test_crush_same_second_transition_with_coarse_result_is_retained(
    episode_cli, tmp_path, subcommand, output_field,
):
    register, extract, _, _ = episode_cli
    rows = story()
    action = part("tool_call", id="transition", name="bash",
                  input=json.dumps({"command": f"tasks {subcommand} {TASK} fixture"}),
                  started_at_ms=T * 1000 + 15)
    rows[3:3] = [
        ("lifecycle-call", "assistant", [action], 0, 0),
        ("lifecycle-result", "tool", [result("transition")], 0, 0),
    ]
    rows[2] = ("result", "tool", [result()], 0, 0)
    path = write_database(tmp_path / ".crush/crush.db", [("s", None, None, rows)])
    register(path)
    episode, = extract("crush")[0]
    assert episode[output_field] == T * 1000 + 15
    assert episode["source_refs"][-3].endswith("#Mlifecycle-call.0")
    assert episode["source_refs"][-2].endswith("#Mlifecycle-result.0")


@pytest.mark.parametrize("schema", ["absent", "wrong_columns"])
def test_crush_empty_database_with_bad_message_schema_refuses_to_replace_extract(
    episode_cli, tmp_path, schema,
):
    register, extract, cli, out = episode_cli
    db = write_database(tmp_path / ".crush/crush.db", [])
    register(db)
    rows, stats = extract("crush")
    assert rows == [] and stats["crush"]["databases"] == 1
    out.write_text("preserve the previous extract\n")
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("DROP TABLE messages")
        if schema == "wrong_columns":
            connection.execute("CREATE TABLE messages(other)")
        connection.commit()
    result = cli("extract", "--harness", "crush", "--out", str(out), expected=1)
    observed = json.loads(result.err)["crush"]
    assert observed["databases"] == 0 and observed["unreadable"] == 1
    assert out.read_text() == "preserve the previous extract\n"
