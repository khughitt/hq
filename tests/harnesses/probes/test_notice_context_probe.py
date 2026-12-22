"""The pure parts of harnesses/probes/notice-context-probe.py: where a request holds a
pointer, which script a request replays, and what the stub model streams back."""
import importlib.machinery
import importlib.util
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


def test_places_names_each_block_and_skips_the_models_own_call(probe):
    assert probe.places(BODY, "NONCE") == [
        {"from_end": 1, "role": "user", "block": "tool_result", "tool_use_id": "t1"},
        {"from_end": 0, "role": "system", "block": "text", "tool_use_id": None}]
    assert probe.places(BODY, "ABSENT") == []


def test_tool_results_reads_string_and_block_content(probe):
    assert probe.tool_results(BODY) == {"t1": "out NONCE", "t2": "plain"}


def test_first_seen_returns_the_earliest_request_or_none(probe):
    requests = [{"n": 1, "t": 1.0, "body": {"messages": [{"role": "user", "content": "go"}]}},
                {"n": 2, "t": 2.0, "body": BODY}, {"n": 3, "t": 3.0, "body": BODY}]
    assert probe.first_seen(requests, "NONCE")["request"] == 2
    assert probe.first_seen(requests, "ABSENT") is None


def test_only_an_opening_message_marks_a_child_request(probe):
    marked = {"role": "user", "content": [{"type": "text", "text": f"{probe.CHILD_MARK}: go"}]}
    assert probe.from_child({"messages": [{"role": "user", "content": "context"}, marked]})
    assert not probe.from_child({"messages": [{"role": "user", "content": "go"}, {"role": "assistant", "content": []}, marked]})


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
