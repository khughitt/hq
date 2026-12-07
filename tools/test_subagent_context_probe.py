"""harnesses/probes/subagent-context-probe.py classification: which request is the root's or
a child's, where each nonce landed, and the ambient-context set it adds up to."""
import importlib.util
import json
from pathlib import Path

PROBE = Path(__file__).resolve().parent.parent / "harnesses" / "probes" / "subagent-context-probe.py"
spec = importlib.util.spec_from_file_location("subagent_context_probe", PROBE)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

NONCES = {"global-instructions": "PROBE-G-1", "project-memory": "PROBE-M-1", "session-start-hooks": "PROBE-S-1",
          "skills": "PROBE-K-1", "subagent-start-hook": "PROBE-A-1", "subagent-start-hook-tail": "PROBE-T-1",
          "agy-config-agents": "PROBE-C-1", "agy-pre-invocation": "PROBE-P-1"}


def message(text, role="user"):
    return {"role": role, "content": [{"type": "text", "text": text}]}


def test_nonces_are_distinct_and_cover_every_source():
    nonces = probe.make_nonces()
    assert set(probe.SOURCES) <= set(nonces)
    assert len(set(nonces.values())) == len(nonces)


def test_locate_names_each_section_holding_a_nonce():
    found = probe.locate({"system": "x PROBE-G-1", "messages": "PROBE-G-1 PROBE-A-1", "tools": ""}, NONCES)
    assert found["global-instructions"] == ["messages", "system"]
    assert found["subagent-start-hook"] == ["messages"]
    assert found["skills"] == []


def test_ambient_uses_the_shared_vocabulary_and_leaves_out_the_subagent_hook():
    found = {"global-instructions": ["messages"], "subagent-start-hook": ["messages"], "skills": []}
    assert probe.ambient(found, connectors=True) == ["connectors", "global-instructions"]
    assert probe.ambient({"agy-config-agents": ["s"], "agy-pre-invocation": ["c"]}, False) == [
        "global-instructions", "session-start-hooks"]


def test_the_root_prompt_naming_child_markers_is_still_the_root():
    root = {"messages": [message("ROOTTASK-1 then CHILDTASK-general-purpose-1 and CHILDTASK-Plan-1")]}
    child = {"messages": [message("<system-reminder>x</system-reminder>"), message("CHILDTASK-Plan-1. Reply OK.")]}
    first_child = {"messages": [message("CHILDTASK-Plan-1. Reply OK.")]}
    title = {"messages": [message("Write a title")]}
    labels = [label for label, _ in probe.claude_requests(
        [root, first_child, child, title], "ROOTTASK-1",
        {"general-purpose": "CHILDTASK-general-purpose-1", "Plan": "CHILDTASK-Plan-1"})]
    assert labels == ["root", "Plan", "other", "other"]


def test_context_window_shows_a_spilled_hook_context():
    text = "additional context: <persisted-output>\nFull output saved to: /x.txt\n\nPreview (first 2KB):\nnote: PROBE-A-1 filler"
    body = {"messages": [message("hello"), message(text, role="system")]}
    window = probe.context_window(body, "PROBE-A-1")
    assert window["role"] == "system" and window["block_chars"] == len(text)
    assert window["before"].endswith("Preview (first 2KB):\nnote: ")
    assert probe.context_window(body, "PROBE-T-1") is None


def test_codex_first_request_stops_at_the_first_model_output():
    records = [{"type": "session_meta", "payload": {}},
               {"type": "response_item", "payload": {"type": "message", "role": "developer"}},
               {"type": "response_item", "payload": {"type": "agent_message"}},
               {"type": "response_item", "payload": {"type": "reasoning"}},
               {"type": "response_item", "payload": {"type": "message", "role": "assistant"}}]
    assert [r["payload"].get("type") for r in probe.codex_first_request(records)] == [
        None, "message", "agent_message"]


def test_codex_labels_a_worker_by_its_spawning_thread_not_its_encrypted_task():
    worker = [{"type": "session_meta", "payload": {"source": {"subagent": {"thread_spawn": {"depth": 1}}}}},
              {"type": "response_item", "payload": {"type": "agent_message", "content": [
                  {"type": "encrypted_content", "encrypted_content": "gAAA"}]}}]
    root = [{"type": "session_meta", "payload": {"source": "exec"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "ROOTTASK-1."}]}}]
    assert probe.codex_label(worker, "ROOTTASK-1") == "child"
    assert probe.codex_label(root, "ROOTTASK-1") == "root"
    assert probe.codex_label([{"type": "session_meta", "payload": {"source": "exec"}}], "ROOTTASK-1") == "other"


def test_codex_connectors_need_an_offered_app_tool_not_a_mention():
    mention = [{"type": "response_item", "payload": {"text": "apps live in the `codex_apps` MCP"}}]
    offered = [{"type": "response_item", "payload": {"text": "- mcp__codex_apps__calendar: events"}}]
    assert not probe.codex_connectors(mention)
    assert probe.codex_connectors(offered)


def test_agy_child_task_arrives_after_injected_steps():
    child = {"contents": [{"parts": [{"text": "SessionStart note"}]}, {"parts": [{"text": "content=CHILDTASK-s-1."}]}]}
    root = {"contents": [{"parts": [{"text": "ROOTTASK-1."}]}, {"parts": [{"functionCall": {"args": {
        "Prompt": "CHILDTASK-s-1."}}}]}]}
    assert probe.agy_role(child, "ROOTTASK-1", "CHILDTASK-s-1") == "child"
    assert probe.agy_role(root, "ROOTTASK-1", "CHILDTASK-s-1") == "root"
    assert probe.agy_role({"contents": [{"parts": [{"text": "title"}]}]}, "ROOTTASK-1", "CHILDTASK-s-1") == "other"


def test_agy_args_fill_the_schema_with_overrides_first():
    declaration = {"name": "invoke_subagent", "parametersJsonSchema": {
        "properties": {"Prompt": {"type": "string"}, "Role": {"type": "string"}, "TypeName": {"type": "string"},
                       "Model": {"type": "string", "enum": ["inherit", "pro"]}, "Workspace": {"type": "string"}},
        "required": ["TypeName", "Role", "Prompt"]}}
    args = probe.agy_args(declaration, "CHILDTASK-1", {"TypeName": "self", "Role": "Probe Child"})
    assert args == {"Prompt": "CHILDTASK-1", "Role": "Probe Child", "TypeName": "self"}


def test_hook_replies_carry_the_planted_nonces(tmp_path, monkeypatch, capsys):
    nonces = probe.make_nonces()
    (tmp_path / "nonces.json").write_text(json.dumps(nonces))
    monkeypatch.setenv("SUBAGENT_PROBE_DIR", str(tmp_path))
    monkeypatch.setenv("SUBAGENT_PROBE_LARGE", "1")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps({"agent_type": "Explore"})))
    probe.hook("claude-code", "SubagentStart")
    text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert len(text) == probe.LARGE_CONTEXT
    assert text.startswith(f"Subagent note: {nonces['subagent-start-hook']}")
    assert text.endswith(nonces["subagent-start-hook-tail"])
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps({"conversationId": "c-1"})))
    probe.hook("agy", "SessionStart")
    reply = json.loads(capsys.readouterr().out)
    assert reply["injectSteps"][0]["systemMessage"]["systemMessage"].endswith(
        f"{nonces['session-start-hooks']} conversation c-1")
    events = [json.loads(line)["event"] for line in (tmp_path / "hooks.jsonl").read_text().splitlines()]
    assert events == ["SubagentStart", "SessionStart"]


def test_check_link_removes_an_intact_credentials_link(tmp_path):
    live = tmp_path / "live.json"
    live.write_text("{}")
    link = tmp_path / "home" / ".credentials.json"
    link.parent.mkdir()
    link.symlink_to(live)
    assert probe.check_link(link, live) == "symlink intact; removed"
    assert not link.is_symlink() and not link.exists()
    assert live.read_text() == "{}"
