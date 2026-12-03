"""The opt-in native consumer stream, using only synthetic evidence."""
from contextlib import closing
import json
from pathlib import Path
import sys
import tomllib
import re

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from harness_evidence import consumer, stream
from harness_evidence._protocol import ProtocolError


@pytest.mark.parametrize("slug,row,fields", [
    ("claude-code", {"type": "assistant", "uuid": "a", "message": {"content": [
        {"type": "tool_use", "id": "call", "name": "Bash", "input": {"command": "echo hi"}}]}},
     {"kind": "assistant", "uuid": "a"}),
    ("codex", {"type": "event_msg", "payload": {"type": "item_completed",
        "item": {"id": "exec-1", "type": "CommandExecution"}, "started_at_ms": 8, "completed_at_ms": 9}},
     {"item_id": "exec-1", "started_at_ms": 8, "completed_at_ms": 9}),
    ("agy", {"type": "GENERIC", "step_index": 3, "status": "RUNNING", "created_at": "t"},
     {"kind": "GENERIC", "step_index": 3, "status": "RUNNING"}),
    ("pi", {"type": "message", "parentId": "other", "id": "entry", "message": {"role": "toolResult",
        "toolCallId": "id"}}, {"entry_id": "entry", "parent_entry": "other", "result_call_id": "id"}),
])
def test_explicit_consumer(tmp_path, slug, row, fields):
    path = tmp_path / "source"
    data = json.dumps({**row, "unknown_private": "secret"}).encode()
    path.write_bytes(data)
    request = stream.validate({"id": 7, "files": [{"path": "alias", "read_path": str(path),
        "size": len(data), "harness": slug}], "extract": "consumer", "roots": []})
    frames = list(stream.objects(request, {}))
    assert [frame["object"] for frame in frames] == ["file_start", "consumer_record", "file_end", "request_end"]
    assert fields.items() <= frames[1]["facts"].items()
    assert frames[1]["complete"] is False
    assert frames[1]["line"] == 1
    assert "secret" not in str(frames)
    assert frames[-1]["files"] == 1



FIXTURES = Path(__file__).parent / "fixtures"


def facts(slug, path=None, *, text=True):
    source = FIXTURES / "harness-evidence" / f"consumer-{'claude' if slug == 'claude-code' else slug}.jsonl"
    return [r["facts"] for r in consumer.records(path or source, slug, read_path=source, text=text)]


def test_claude_refusal_origin_and_compaction():
    call, result, notice, boundary = facts("claude-code")
    block = call["blocks"][0]
    assert block["input_chars"] == len(json.dumps({"prompt": "ping", "delaySeconds": 5, "reason": "fixture"}))
    assert block["schedule_input"]["delaySeconds"] == 5
    assert result["blocks"][0]["hook_refused"]
    assert result["schedule_response"] == {"scheduledFor": 55}
    assert notice["at"] < result["at"]
    assert notice["origin_label"]["rule"] == "conflict"
    assert notice["origin_label"]["role"] == "unknown"
    assert boundary["compaction"] == {"trigger": "manual", "pre": 9, "post": 2, "dropped": 7,
                                      "ms": 8, "all_uuids": ["a"]}
    off = facts("claude-code", text=False)
    assert off[0]["blocks"][0]["input_chars"] == block["input_chars"]
    assert "ping" not in str(off) and "scheduledFor" not in str(off)


def test_reader_catalogue_paste_control():
    root = FIXTURES / "session-logs"
    cases = [s for s in tomllib.loads((root / "CATALOGUE.toml").read_text())["sample"]
             if "consumer_unwrapped_text" in s.get("expected", {})]
    assert cases
    for case in cases:
        frame, = consumer.records(root / case["path"], case["harness"], text=True)
        assert frame["facts"]["unwrapped_text"] == case["expected"]["consumer_unwrapped_text"]


def test_nested_completion_and_repeated_header():
    first, call, completion, output, inherited, conflict = facts("codex")
    assert first["thread"]["parent"] == "parent" and first["first_header"]
    assert call["event"] == "custom_call" and call["custom_input"] == "text('x')"
    assert (completion["event"], completion["item_id"], completion["started_at_ms"], completion["completed_at_ms"]) == (
        "nested_completion", "exec-nested", 10, 99)
    assert output["running_cell"] == "c-1"
    assert inherited["first_header"] is False and inherited["identity"]["conflicts"] == []
    assert conflict["identity"] == {"thread_id": "child", "ancestors": ["parent"], "conflicts": ["other"]}


def test_agy_first_request_and_background_without_side_inputs(tmp_path):
    logical = tmp_path / "brain/session/.system_generated/logs/transcript_full.jsonl"
    prompt, assistant, running, end = facts("agy", logical)
    assert prompt["request_text"] == "real"
    assert assistant["calls"] == [{"name": "run_command", "index": 0, "id": "session:2:0", "command": "echo ok"}]
    assert running["call_id"] == end["call_id"] == "session:2:0"
    assert end["at"] < running["at"] and end["background_result"] == "ok"


def test_pi_fork_and_branch():
    header, assistant, result, branch = facts("pi")
    assert header["parent_session"] == "parent.jsonl"
    assert assistant["blocks"][0]["call_id"] == result["call_id"] == "abc:call"
    assert result["branch"] is False and branch["branch"] is True


def test_errors_and_frames_account_for_every_file(tmp_path):
    source = tmp_path / "alias"
    source.write_bytes(b'\nno json\r\n{"type":"summary"}\r{')
    request = {"id": 1, "extract": "consumer", "files": [
        {"path": str(source), "size": source.stat().st_size, "harness": "claude-code"}]}
    frames = list(stream.objects(stream.validate(request), {}))
    assert [(f["line"], f["object"]) for f in frames[1:-2]] == [
        (1, "blank"), (2, "unparsed"), (3, "consumer_record"), (4, "unparsed")]
    assert frames[2]["reason"] == "malformed" and frames[4]["reason"] == "truncated"
    consumer.check_frames(request, frames)
    for invalid in (frames[:-1], frames[1:], frames[:-2]+frames[-1:], frames[0:2]+frames[3:], frames+frames):
        with pytest.raises(ProtocolError):
            consumer.check_frames(request, invalid)
    request["files"] += [{"path": str(tmp_path / "missing"), "size": 0}, {"path": str(tmp_path), "size": 0}]
    failed = list(stream.objects(request, {}))
    assert [f["status"] for f in failed if f["object"] == "file_end"] == ["ok", "vanished", "unreadable"]
    assert failed[-1]["files"] == 3
    with pytest.raises(ProtocolError):
        consumer.check_frames(request, failed)


def test_raw_prefilter_header_early_stop_and_aliases(tmp_path):
    path = tmp_path / "a/source.jsonl"
    path.parent.mkdir()
    path.write_text('{"type":"session_meta","payload":{"id":"s"}}\nnot json\n')
    alias = tmp_path / "a/copy.jsonl"
    alias.symlink_to(path)
    assert consumer.paths(tmp_path, "codex") == [alias, path]
    assert consumer.matches(alias, re.compile(b"session_meta"))
    with closing(consumer.records(alias, "codex", header_only=True)) as rows:
        first = next(rows)
        assert first["facts"]["payload_id"] == "s" and first["facts"]["kind"] == "session_meta"
        assert first["ref"] == f"file:{alias}#L1"


@pytest.mark.parametrize("extra", [{"raw": True}, {"cross_file": True}, {"context": ["file"]},
                                   {"append_only": True}])
def test_incompatible_consumer_requests(extra):
    with pytest.raises(ProtocolError):
        stream.validate({"id": 1, "files": [], "extract": "consumer", **extra})


def test_header_only_preserves_parent_and_independent_source_id(tmp_path):
    path = tmp_path / "rollout"
    path.write_text(json.dumps({"type": "session_meta", "payload": {"id": "child", "thread_source": "user",
        "parent_thread_id": "old", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "parent"}}}}}) + "\n")
    first, = consumer.records(path, "codex", header_only=True)
    assert first["facts"]["thread"]["parent"] == "parent"
    assert first["facts"]["thread_source"] == "user"


def test_invalid_source_still_terminates_frame(tmp_path):
    path = tmp_path / "malformed"
    path.write_text('{"type":"session_meta","payload":{"id":"s"}}\n{"type":[]}\n')
    request = {"id": 8, "extract": "consumer", "files": [{"path": str(path),
               "harness": "claude-code", "size": path.stat().st_size}]}
    frames = list(stream.objects(request, {}))
    assert frames[-2]["status"] == "invalid_source" and frames[-1]["files"] == 1
    with pytest.raises(ProtocolError):
        consumer.check_frames(request, frames)


def test_cli_decodes_both_aliases_and_checks_the_terminal(tmp_path):
    import subprocess
    from test_harness_evidence_package import clean_env
    tool = Path(__file__).parent / "harness-evidence"
    physical = FIXTURES / "harness-evidence/consumer-codex.jsonl"
    logical = tmp_path / "live/rollout.jsonl"
    archived = tmp_path / "archived_sessions/rollout.jsonl"
    request = {"id": 5, "extract": "consumer", "roots": [], "files": [
        {"path": str(path), "read_path": str(physical), "size": physical.stat().st_size} for path in (logical, archived)]}
    run = subprocess.run([str(tool), "decode"], input=json.dumps(request) + "\n", text=True,
                         capture_output=True, env=clean_env(tmp_path), check=True)
    frames = [json.loads(row) for row in run.stdout.splitlines()]
    consumer.check_frames(request, frames)
    assert [f["path"] for f in frames if f["object"] == "file_start"] == [str(logical), str(archived)]
    rows = [f for f in frames if f["object"] == "consumer_record"]
    assert rows[0]["ref"] == f"file:{logical}#L1" and rows[-1]["ref"].startswith(f"file:{archived}#")


def test_repeated_request_blob_carries_copy_basis_without_becoming_a_call(tmp_path):
    path = tmp_path / "request"
    rows = [{"type": kind, "sessionId": "s", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "ScheduleWakeup", "id": "wake", "input": {"prompt": "hello"}}]}}
        for kind in ("assistant", "api-request-blob")]
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    original, copy = consumer.records(path, "claude-code", text=True)
    assert original["facts"]["event"] == "assistant" and copy["facts"]["event"] == "other"
    assert copy["facts"]["copy"] == {"kind": "request_blob", "basis": "native", "rule": "api_request_blob"}


def test_archive_roots_keep_logical_paths_and_hidden_exclusions(tmp_path):
    live = tmp_path / "sessions/2026/01/01/rollout-a.jsonl"
    archived = tmp_path / "archived_sessions/rollout-a.jsonl"
    hidden = tmp_path / "sessions/.hidden/01/01/rollout-h.jsonl"
    for path in (live, archived, hidden):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert consumer.replay_roots(tmp_path, "codex") == sorted([live, archived])


def test_missing_native_text_part_keeps_its_join_position(tmp_path):
    path = tmp_path / "message"
    path.write_text(json.dumps({"type":"assistant", "message":{"content":[
        {"type":"text","text":"one"},{"type":"text"},{"type":"text","text":"two"}]}}) + "\n")
    row, = consumer.records(path, "claude-code", text=True)
    assert row["facts"]["message_text"] == "one\n\ntwo"


def test_pi_missing_timestamp_in_v3_header_remains_eligible(tmp_path):
    path = tmp_path / "pi"
    path.write_text('{"type":"session","version":3,"id":"id"}\n')
    header, = consumer.records(path, "pi", header_only=True)
    assert header["facts"] == {"kind": "session", "entry_id": "id", "version": 3}


def test_capabilities_declare_the_origin_of_each_consumer_convention():
    artifact = json.loads((Path(__file__).parent / "harness_evidence/capabilities.json").read_text())
    rules = {harness: info["consumer"]["conventions"] for harness, info in artifact["harnesses"].items()}
    assert rules["claude-code"]["blocks[].hook_refused"] == [
        "message.content[].is_error", "message.content[].content"]
    assert "payload.item.id" in rules["codex"]["nested_completion"]
    assert "step_index" in rules["agy"]["call_id"]
    assert "parentId" in rules["pi"]["branch"]


_PRIVATE = {"extra": ["private transcript sentinel"]}


@pytest.mark.parametrize("slug,row", [
    ("claude-code", {"type": "assistant", "message": {"id": _PRIVATE}}),
    ("claude-code", {"type": "user", "turnOrigin": _PRIVATE}),
    ("claude-code", {"type": "system", "subtype": "compact_boundary", "compactMetadata":
                     {"preservedMessages": {"allUuids": ["good", _PRIVATE]}}}),
    ("codex", {"type": "event_msg", "payload": {"started_at_ms": _PRIVATE}}),
    ("codex", {"type": "session_meta", "payload": {"id": "s", "forked_from_id": _PRIVATE}}),
    ("agy", {"type": "USER_INPUT", "source": _PRIVATE}),
    ("agy", {"type": "PLANNER_RESPONSE", "step_index": _PRIVATE, "tool_calls": [{"name": "test"}]}),
    ("pi", {"type": "message", "message": {"content": [{"type": "toolCall", "id": _PRIVATE}]}}),
])
def test_nested_metadata_closes_file_without_disclosing_content(tmp_path, slug, row):
    source = tmp_path / "source"
    source.write_text(json.dumps(row) + "\n")
    request = stream.validate({"id": 1, "extract": "consumer", "roots": [], "files": [
        {"path": str(source), "size": source.stat().st_size, "harness": slug}]})
    frames = list(stream.objects(request, {}))
    assert "private transcript sentinel" not in json.dumps(frames)
    assert frames[-2]["status"] == "invalid_source"
    assert frames[-1]["object"] == "request_end"
