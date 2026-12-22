"""The pure parts of harnesses/probes/notice-context-probe.py: where a request holds a
pointer, which script a request replays, and what the stub model streams back."""
import importlib.machinery
import importlib.util
import io
import json
import pathlib

import pytest

PATH = pathlib.Path(__file__).resolve().parents[3] / "harnesses/probes/notice-context-probe.py"


@pytest.fixture(scope="module")
def probe():
    loader = importlib.machinery.SourceFileLoader("notice_context_probe", str(PATH))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


BODY = {"tools": [{"name": "Bash"}], "messages": [
    {"role": "user", "content": "go"},
    {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "echo NONCE"}}]},
    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "out NONCE"}]},
                                 {"type": "tool_result", "tool_use_id": "t2", "content": "plain"}]},
    {"role": "system", "content": [{"type": "text", "text": "hook additional context: NONCE"}]}]}


RESPONSES = {"tools": [{"name": "exec_command"}], "input": [
    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "go"}]},
    {"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": "echo NONCE"},
    {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "context NONCE"}]},
    {"type": "function_call_output", "call_id": "c1", "output": "out"},
    {"type": "function_call_output", "call_id": "c2", "output": [{"type": "input_text", "text": "NONCE too"}]}]}


def test_a_responses_request_reads_the_same_way(probe):
    assert probe.places(RESPONSES, "NONCE") == [
        {"from_end": 2, "role": "developer", "block": "message", "call": None},
        {"from_end": 0, "role": None, "block": "function_call_output", "call": "c2"}]
    assert probe.tool_results(RESPONSES) == {"c1": "out", "c2": "NONCE too"}


def test_places_names_each_block_and_skips_the_models_own_call(probe):
    assert probe.places(BODY, "NONCE") == [
        {"from_end": 1, "role": "user", "block": "tool_result", "call": "t1"},
        {"from_end": 0, "role": "system", "block": "text", "call": None}]
    assert probe.places(BODY, "ABSENT") == []


def test_tool_results_reads_string_and_block_content(probe):
    assert probe.tool_results(BODY) == {"t1": "out NONCE", "t2": "plain"}


def test_first_seen_returns_the_earliest_request_or_none(probe):
    requests = [{"n": 1, "t": 1.0, "body": {"messages": [{"role": "user", "content": "go"}]}},
                {"n": 2, "t": 2.0, "body": BODY}, {"n": 3, "t": 3.0, "body": BODY}]
    assert probe.first_seen(requests, "NONCE")["request"] == 2
    assert probe.first_seen(requests, "ABSENT") is None


def test_newly_shown_ignores_history_and_counts_a_repeat(probe):
    held = {"role": "system", "content": [{"type": "text", "text": "NONCE"}]}
    requests = [{"n": n, "body": {"messages": [{"role": "user", "content": "go"}, *[held] * count]}} for n, count in enumerate((0, 1, 1, 2), 1)]
    assert probe.newly_shown(requests, "NONCE") == [2, 4]


def test_only_an_opening_message_marks_a_child_request(probe):
    marked = {"role": "user", "content": [{"type": "text", "text": f"{probe.CHILD_MARK}: go"}]}
    assert probe.from_child({"messages": [{"role": "user", "content": "context"}, marked]})
    assert not probe.from_child({"messages": [{"role": "user", "content": "go"}, {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}, marked]})


def test_the_stub_replays_a_script_per_session_and_reports_an_overrun(probe, tmp_path):
    stub = probe.Stub(tmp_path)
    try:
        stub.steps = {"a": [{"tools": [("Bash", {"command": "true"}), ("Bash", {"command": "false"})]}], "b": [{"text": "hello"}]}
        streamed = stub.reply("a", BODY).decode()
        events = [json.loads(line[6:]) for line in streamed.splitlines() if line.startswith("data: ")]
        assert [e["content_block"]["id"] for e in events if e["type"] == "content_block_start"] == ["toolu_a_1_0", "toolu_a_1_1"]
        assert [json.loads(e["delta"]["partial_json"])["command"] for e in events if e["type"] == "content_block_delta"] == ["true", "false"]
        assert next(e for e in events if e["type"] == "message_delta")["delta"]["stop_reason"] == "tool_use"
        assert b"hello" in stub.reply("b", BODY) and stub.errors == []
        stub.reply("side", {"messages": []})  # a request without tools consumes no step
        stub.reply("b", BODY)
        assert stub.errors == ["b sent request 2, past its 1 scripted steps"]
        assert [row["n"] for row in probe.read_lines(tmp_path / "requests-b.jsonl")] == [1, 2]
    finally:
        stub.server.shutdown()


def test_a_responses_request_gets_a_responses_stream_and_a_step_may_read_it(probe, tmp_path):
    stub = probe.Stub(tmp_path)
    try:
        waiting = {**RESPONSES, "input": [{"type": "function_call_output", "call_id": "c", "output": "Process running with session ID 42\n"}]}
        stub.steps = {"a": [probe.blocking_wait]}
        events = [json.loads(line[6:]) for line in stub.reply("a", waiting).decode().splitlines() if line.startswith("data: ")]
        assert [event["type"] for event in events] == ["response.created", "response.output_item.done", "response.completed"]
        assert events[1]["item"]["name"] == "write_stdin" and json.loads(events[1]["item"]["arguments"])["session_id"] == 42
    finally:
        stub.server.shutdown()


def test_a_run_counts_only_when_every_scripted_call_ran_and_succeeded(probe):
    calls = [f'{{"command": "one && echo {probe.OK_MARK}"}}', '{"command": "exit 3"}']
    body = lambda text: {"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]}]}
    assert probe.script_errors("s", 2, 2, calls, body(f"one {probe.OK_MARK}")) == []
    assert probe.script_errors("s", 2, 2, calls, body("Exit code 1")) == ["s: 0 of 1 scripted commands succeeded"]
    assert probe.script_errors("s", 1, 2, [], body("")) == ["s sent 1 of 2 scripted requests"]


@pytest.mark.parametrize("stop_hook_active, emitted", [(False, True), (True, False)])
def test_the_fixture_hook_refuses_only_the_initial_stop(probe, tmp_path, monkeypatch, capsys, stop_hook_active, emitted):
    monkeypatch.setenv("NOTICE_PROBE_LOG", str(tmp_path / "hooks.jsonl"))
    monkeypatch.setenv("NOTICE_PROBE_NAME", "recipient")
    monkeypatch.setenv("NOTICE_PROBE_EMIT", "Stop")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s", "stop_hook_active": stop_hook_active})))
    probe.hook("Stop")
    row, printed = probe.read_lines(tmp_path / "hooks.jsonl")[0], capsys.readouterr().out
    assert row["emitted"] is emitted
    assert (json.loads(printed) if printed else None) == ({"decision": "block", "reason": row["nonce"]} if emitted else None)


def test_a_failed_run_still_reports_its_timeline(probe, tmp_path, capsys):
    (tmp_path / "run.json").write_text(json.dumps({"harness": "codex", "case": "each", "version": "1", "relay": None,
                                                   "started": 1.0, "errors": ["timed out"]}))
    (tmp_path / "hooks.jsonl").write_text(json.dumps({"t": 2.5, "event": "Stop", "name": "recipient", "session": "s", "agent_id": None,
        "tool_use_id": None, "stop_hook_active": False, "nonce": "N", "emitted": False}) + "\n")
    assert probe.report(tmp_path) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["errors"] == ["timed out"] and shown["hooks"][0]["t"] == 1.5 and shown["requests"] == {}
