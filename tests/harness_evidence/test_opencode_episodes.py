"""Native OpenCode tool evidence through episode extraction and reopening."""
from contextlib import closing
import json
import os
from pathlib import Path
import runpy
import sqlite3
import time

import pytest

from harness_evidence import sqlite_store

SCRIPT = Path(__file__).resolve().parents[2] / "agents/bin/session-episodes"
TASK = "hq-000001"


@pytest.mark.parametrize(("layout", "execution"), [
    ("inline", {"exit": 0}),
    ("parts", {"exit": 0}),
    ("legacy", {"exit": 0}),
    ("inline", {"exit": 1}),
    ("inline", {"status": "running"}),
    ("inline", {"signal": "SIGTERM"}),
    ("inline", {}),
])
def test_opencode_uses_native_transcript_and_shell_evidence(tmp_path, monkeypatch, capsys, layout, execution):
    v2 = layout != "legacy"
    if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") != "1":
        monkeypatch.setattr(sqlite_store, "_worker_command", lambda *_: sqlite_store._python_command())
    namespace = runpy.run_path(str(SCRIPT))["main"].__globals__
    records = tmp_path / "records"
    tasks = records / "tasks"
    tasks.mkdir(parents=True)
    (tasks / f"{TASK}.md").write_text("---\nstatus: doing\n---\n")
    monkeypatch.setitem(namespace, "resolve_ids", lambda names, env: ({"hq": records}, {name: name for name in names}))
    monkeypatch.setitem(namespace, "task_copies", lambda _: ([tasks], []))
    store = tmp_path / "store #%"
    store.mkdir()
    out = tmp_path / "episodes.jsonl"
    env = {"HOME": str(tmp_path / "home"), "SESSION_LOGS_OPENCODE": str(store)}
    now = int(time.time() * 1000) - 1000
    result = json.dumps({"id": TASK, "warnings": []})
    state = {"status": "completed", "input": {"command": f"tasks start {TASK}"}, "metadata": execution}
    path = store / ("opencode.db" if v2 else "opencode-local.db")
    with closing(sqlite3.connect(path)) as db:
        table = "session_v2" if v2 else "session"
        db.execute(f"CREATE TABLE {table} (id, parent_id, directory, title, time_created, time_updated, time_archived)")
        db.execute(f"INSERT INTO {table} VALUES ('ses_root', NULL, ?, NULL, ?, ?, NULL)",
                   (str(tmp_path), now, now + 100))
        if v2:
            db.execute("CREATE TABLE session_message (id, session_id, time_created, data, type, seq)")
            messages = [
                ("msg_a", "user", {"text": "Begin"}),
                ("msg_b", "assistant", {"finish": "tool-calls", "content": [
                    {"type": "tool", "name": "bash", "id": "p", "time": {"created": now + 1, "completed": now + 2},
                     "state": {**state, "content": [{"type": "text", "text": result}]}},
                ]}),
                ("msg_c", "assistant", {"finish": "stop", "content": [{"type": "text", "text": "Done."}]}),
            ]
            if layout == "parts":
                db.execute("""CREATE TABLE session_part
                            (message_id, session_id, ordinal, type, call_id, time_created, time_updated, data)""")
                tool = messages[1][2]["content"].pop()
                parts = [
                    ("msg_b", 1, "text", {"text": "After call."}),
                    ("msg_b", 0, "tool", tool),
                    ("msg_c", 0, "text", {"text": "Before inline text."}),
                ]
                db.executemany("INSERT INTO session_part VALUES (?, 'ses_root', ?, ?, NULL, ?, ?, ?)",
                               [(mid, ordinal, kind, now, now, json.dumps(part))
                                for mid, ordinal, kind, part in parts])
            db.executemany("INSERT INTO session_message VALUES (?, 'ses_root', ?, ?, ?, ?)",
                           [(mid, now + i, json.dumps(data), kind, i) for i, (mid, kind, data) in enumerate(messages)])
        else:
            db.execute("CREATE TABLE message (id, session_id, time_created, data)")
            db.execute("CREATE TABLE part (id, session_id, time_created, data, message_id)")
            db.executemany("INSERT INTO message VALUES (?, 'ses_root', ?, ?)", [
                ("msg_a", now, '{"role":"user"}'),
                ("msg_b", now + 1, '{"role":"assistant","finish":"tool-calls"}'),
                ("msg_c", now + 2, '{"role":"assistant","finish":"stop"}'),
            ])
            parts = [
                ("prt_a", "msg_a", {"type": "text", "text": "Begin"}),
                ("prt_b", "msg_b", {"type": "tool", "tool": "bash", "callID": "p",
                                    "state": {**state, "output": result, "time": {"start": now + 1, "end": now + 2}}}),
                ("prt_c", "msg_c", {"type": "text", "text": "Done."}),
            ]
            db.executemany("INSERT INTO part VALUES (?, 'ses_root', ?, ?, ?)",
                           [(pid, now + i, json.dumps(data), mid) for i, (pid, mid, data) in enumerate(parts)])
        db.commit()

    extract = ["extract", "--harness", "opencode", "--out", str(out)]
    assert namespace["main"](extract, env) == 0
    stats = json.loads(capsys.readouterr().err)
    assert stats["opencode"]["sessions"] == 1 and stats["opencode"]["absent"] == 1
    if execution.get("exit") != 0:
        assert stats["episodes"] == 0
        assert out.read_text() == ""
        return
    row = json.loads(out.read_text())
    assert row["source_refs"][0].startswith("opencode:ses_root:")
    assert row["source_refs"][0].endswith("#Mmsg_b.0")
    assert stats["turns"]["completed"] == 1
    show = ["show", row["id"], "--episodes", str(out)]
    assert namespace["main"](show, env) == 0
    assert "Done." in capsys.readouterr().out
    with closing(sqlite3.connect(path)) as db, db:
        table = "session_message" if v2 else "part"
        db.execute(f"UPDATE {table} SET data=replace(data, 'Done.', 'Changed.')")
    assert namespace["main"](show, env) == 2
    assert "evidence changed" in capsys.readouterr().err
