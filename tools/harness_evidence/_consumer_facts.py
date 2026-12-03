"""Per-line native fields needed by the HQ transcript consumers."""
import json
import re

from . import index_agy, index_codex, index_codex_runs, index_events, labels, records


CONVENTIONS = {
    "claude-code": {
        "blocks[].hook_refused": ["message.content[].is_error", "message.content[].content"],
        "blocks[].interrupted": ["message.content[].content"],
        "blocks[].input_chars": ["message.content[].input"],
        "blocks[].result_chars": ["message.content[].content"],
        "schedule_response": ["message.content[].id", "message.content[].name",
                              "message.content[].tool_use_id", "toolUseResult"],
        "unwrapped_text": ["message.content"], "slash_text": ["message.content"],
    },
    "codex": {
        "nested_completion": ["type", "payload.type", "payload.item.id", "payload.item.type",
                              "payload.started_at_ms", "payload.completed_at_ms"],
        "running_cell": ["payload.output"], "shell_command": ["payload.name", "payload.arguments"],
        "identity": ["payload.id", "payload.forked_from_id", "payload.parent_thread_id",
                     "payload.source.subagent.thread_spawn.parent_thread_id"],
        "dispatch": ["payload.call_id", "payload.name", "payload.item.id", "payload.item.agent_thread_id"],
    },
    "agy": {
        "call_id": ["step_index", "tool_calls", "type", "status", "content"],
        "background_result": ["content"], "request_text": ["content"],
    },
    "pi": {
        "branch": ["id", "parentId"], "blocks[].call_id": ["id", "message.content[].id"],
        "call_id": ["message.toolCallId", "id", "message.content[].id"], "skill_command": ["message.content"],
    },
}


def _fields(source, names):
    return {target: source[key] for key, target in names.items() if key in source}


_METADATA_TYPES = {
    "step_index": (int,), "version": (str, int),
    "at": (str, int, float), "started_at_ms": (int, float), "completed_at_ms": (int, float),
    "pre": (int,), "post": (int,), "dropped": (int,), "ms": (int, float),
    "sidechain": (bool,), "meta": (bool,), "summary": (bool,), "is_error": (bool,),
}


def _metadata(source, names):
    projected = _fields(source, names)
    for name, value in projected.items():
        if value is not None and type(value) not in _METADATA_TYPES.get(name, (str,)):
            raise TypeError(f"invalid native consumer field: {name}")
    return projected


def _texts(content):
    if isinstance(content, list):
        return [_fields(part, {"type": "kind", "text": "text"})
                for part in content if isinstance(part, dict)]
    return content if isinstance(content, str) else None


def _blocks(content, text):
    if isinstance(content, str):
        return [{"kind": "text", "form": "text", **({"text": content} if text else {})}]
    blocks = []
    for index, block in enumerate(content if isinstance(content, list) else ()):
        if not isinstance(block, dict):
            continue
        value = _metadata(block, {"type": "kind", "id": "id", "name": "name",
                                "tool_use_id": "result_id", "is_error": "is_error"})
        value["index"] = index
        value["form"] = {"tool_use": "call", "toolCall": "call", "tool_result": "result",
                         "text": "text"}.get(value.get("kind"), "other")
        kind = value.get("kind")
        if kind == "tool_use":
            args = block.get("input", {})
            value["input_chars"] = len(json.dumps(args))
            value["dispatch"] = records._is_dispatch(block)
            if text and isinstance(args, dict):
                if "command" in args:
                    value["command"] = args["command"]
                if value.get("name") in ("CronCreate", "CronDelete", "ScheduleWakeup"):
                    value["schedule_input"] = args
        elif kind == "tool_result":
            result = block.get("content", "")
            value["result_chars"] = len(json.dumps(result))
            joined = _joined_text(result, kinds=None, separator="")
            value["hook_refused"] = bool(block.get("is_error")) and joined.startswith("PreToolUse:") and " hook error" in joined
            value["interrupted"] = _joined_text(result).lstrip().startswith(records._INTERRUPT)
            if text:
                value["result"] = _texts(result)
                value["result_text"] = _joined_text(result)
        elif text and kind == "toolCall":
            args = block.get("arguments")
            if isinstance(args, dict) and "command" in args:
                value["command"] = args["command"]
        if text and "text" in block:
            value["text"] = block["text"]
        blocks.append(value)
    return blocks


_PASTE = re.compile(r"^</?pasted_content\b[^>\n]*>[ \t]*\n?", re.M)
_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_PI_SKILL = re.compile(r'^<skill name="([^"]+)" location="([^"]+)">\n[\s\S]*?\n</skill>(?:\n\n([\s\S]+))?$')


def _joined_text(content, *, kinds=("text",), separator="\n"):
    if kinds == ("text",):
        return separator.join(index_events._text_blocks(content))
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else ()
    return separator.join(b.get("text", "") for b in blocks if isinstance(b, dict) and
                          (kinds is None or b.get("type") in kinds))


def _prompt(facts, content, harness, text):
    kinds = ("input_text", "output_text") if harness == "codex" else ("text",)
    body = _joined_text(content, kinds=kinds)
    stripped = body.strip()
    facts["prompt_shape"] = {
        "bracketed": stripped.startswith("<"), "pasted": stripped.startswith("<pasted_content"),
        "interrupted": stripped.startswith(records._INTERRUPT),
        "injected": records._injected_prefix(stripped) if harness == "codex" else None,
    }
    if text:
        facts["message_text"] = body
        facts["unwrapped_text"] = _PASTE.sub("", stripped).strip() or stripped
        if harness == "claude-code":
            spaced = _joined_text(content, separator=" ")
            facts["space_joined_text"] = spaced
            command = _COMMAND.search(spaced)
            if command:
                args = _ARGS.search(spaced)
                facts["slash_text"] = (command.group(1).strip() + " " + (args.group(1).strip() if args else "")).strip()


def claude(row, text, path):
    facts = _metadata(row, {"type": "kind", "timestamp": "at", "uuid": "uuid", "parentUuid": "parent_uuid",
                          "sessionId": "session", "agentId": "agent", "isSidechain": "sidechain",
                          "entrypoint": "entrypoint", "isMeta": "meta", "isCompactSummary": "summary",
                          "turnOrigin": "turn_origin", "version": "version", "subtype": "subtype",
                          "parent_tool_use_id": "parent_call"})
    if text:
        facts.update(_fields(row, {"cwd": "cwd"}))
    message = records._dict(row, "message")
    facts.update(_metadata(message, {"role": "role", "stop_reason": "stop", "id": "message_id"}))
    content = message.get("content")
    facts["blocks"] = _blocks(content, text)
    kind = row.get("type")
    facts["event"] = {"assistant": "assistant", "user": "user"}.get(kind, "other")
    if kind == "api-request-blob":
        facts["copy"] = {"kind": "request_blob", "basis": "native", "rule": "api_request_blob"}
    if kind in ("assistant", "user"):
        _prompt(facts, content, "claude-code", text)
    if kind == "user":
        flags = [flag for key, flag in (("isMeta", "meta"), ("isCompactSummary", "compaction_summary"))
                 if row.get(key)]
        facts["origin"] = labels.origin(content, "claude-code", records._dict(row, "origin").get("kind"), flags)
        role, rule, role_flags = records._user_role(row, records._lead(content))
        facts["origin_label"] = _label_origin(role, rule, role_flags, facts["origin"])
    if row.get("subtype") == "compact_boundary":
        meta = records._dict(row, "compactMetadata")
        compaction = _metadata(meta, {"trigger": "trigger", "preTokens": "pre", "postTokens": "post",
                                    "cumulativeDroppedTokens": "dropped", "durationMs": "ms"})
        preserved = _fields(records._dict(meta, "preservedMessages"),
                            {"allUuids": "all_uuids", "uuids": "uuids"})
        for uuids in preserved.values():
            if uuids is not None and (not isinstance(uuids, list) or
                                      not all(uuid is None or isinstance(uuid, str) for uuid in uuids)):
                raise TypeError("invalid preserved UUID list")
        compaction.update(preserved)
        facts["compaction"] = compaction
        facts["event"] = "compaction"
    return facts


def codex(row, text, path):
    p = records._dict(row, "payload")
    facts = _metadata(row, {"type": "kind", "timestamp": "at"})
    facts.update(_metadata(p, {"type": "payload_kind", "role": "role", "id": "payload_id",
                             "call_id": "call_id", "name": "name", "namespace": "namespace",
                             "turn_id": "turn_id", "started_at_ms": "started_at_ms",
                             "completed_at_ms": "completed_at_ms", "reason": "abort_reason"}))
    category, subtype = row.get("type"), p.get("type")
    facts["event"] = "other"
    if category == "session_meta":
        facts["event"] = "header"
        facts.update(_metadata(p, {"thread_source": "thread_source", "originator": "entrypoint",
                                 "agent_id": "agent", "cli_version": "version"}))
        facts["thread"] = records._thread(p)
        if text:
            facts.update(_fields(p, {"cwd": "cwd"}))
    elif category == "response_item":
        if subtype == "message":
            role = p.get("role")
            facts["event"] = role if role in ("assistant", "user") else "message"
            _prompt(facts, p.get("content") if isinstance(p.get("content"), list) else [], "codex", text)
        else:
            facts["event"] = {"function_call": "call", "custom_tool_call": "custom_call",
                              "function_call_output": "result", "custom_tool_call_output": "result"}.get(subtype, "other")
    elif category == "event_msg":
        facts["event"] = {"task_started": "turn_start", "task_complete": "turn_end",
                          "turn_aborted": "turn_aborted"}.get(subtype, "other")
    item = records._dict(p, "item")
    if category == "event_msg" and subtype == "item_completed":
        if item.get("type") == "UserMessage":
            facts["event"] = "submitted_prompt"
            if text:
                facts["submitted_text"] = " ".join(b.get("text", "") for b in item.get("content") or []
                                                  if isinstance(b, dict) and isinstance(b.get("text", ""), str))
        elif str(item.get("id") or "").startswith("exec-"):
            facts["event"] = "nested_completion"
    facts.update(_metadata(item, {"id": "item_id", "type": "item_kind"}))
    if p.get("role") == "user":
        facts["origin"] = labels.origin(p.get("content"), "codex")
    if text:
        if "content" in p:
            facts["content"] = _texts(p["content"])
        if "content" in item:
            facts["item_content"] = _texts(item["content"])
        if "arguments" in p:
            args = p["arguments"] if isinstance(p["arguments"], dict) else records._arguments(p["arguments"])
            facts["arguments"] = _fields(args, {"command": "command", "cmd": "cmd", "cell_id": "cell_id"})
            command = args.get("command")
            if isinstance(command, list) and command:
                command = (str(command[2]) if len(command) >= 3 and command[0] in ("bash", "sh", "zsh")
                           and command[1] in ("-lc", "-c") else " ".join(map(str, command)))
            elif not isinstance(command, str):
                command = args.get("cmd")
            if p.get("name") in ("exec_command", "shell") and isinstance(command, str):
                facts["shell_command"] = command
        if "output" in p:
            output = p["output"]
            facts["output"] = _texts(output)
            shown = _joined_text(output, kinds=None, separator="")
            facts["result_text"] = shown
            running = index_codex_runs.RUNNING.match(shown)
            if running:
                facts["running_cell"] = running.group(1)
            if isinstance(output, str):
                decoded = records._arguments(output)
                if isinstance(decoded.get("output"), str):
                    facts["wrapped_output"] = decoded["output"]
        facts.update(_fields(p, {"input": "custom_input", "last_agent_message": "last_agent_message"}))
    return facts


def agy(row, text, path):
    facts = _metadata(row, {"type": "kind", "step_index": "step_index", "created_at": "at",
                          "source": "source", "status": "status"})
    facts["event"] = {"PLANNER_RESPONSE": "assistant", "GENERIC": "result", "SYSTEM_MESSAGE": "notification",
                      "ERROR_MESSAGE": "error", "USER_INPUT": "user"}.get(row.get("type"), "other")
    body = row.get("content") if isinstance(row.get("content"), str) else ""
    if text:
        facts["text"] = body
        facts.update(_fields(row, {"error": "error"}))
    if row.get("type") == "USER_INPUT":
        facts["origin"] = index_agy._origin(body, str(facts.get("source")))
        request = index_agy._WRAPPER["USER_REQUEST"].search(body)
        if text and request:
            facts["request_text"] = request.group(1).strip()
    elif row.get("type") == "PLANNER_RESPONSE":
        conversation = path.parents[2].name if len(path.parents) >= 3 else None
        calls = []
        for index, native in enumerate(row.get("tool_calls") or ()):
            call = index_agy._call(conversation, facts.get("step_index"), index, native, None)
            calls.append(_fields(call, {"native_name": "name", "block": "index",
                                        **({"id": "id"} if conversation else {}),
                                        **({"command": "command"} if text else {})}))
        facts["calls"] = calls
    elif row.get("type") == "GENERIC":
        started = index_agy._BACKGROUND.search(body)
        if started:
            facts["background_id"] = started.group(1)
    elif row.get("type") == "SYSTEM_MESSAGE":
        ended = index_agy._wake_up(body)
        if ended:
            sender, status, result = ended
            facts.update(sender=sender, background_status=status)
            if text:
                facts["background_result"] = result.strip().removesuffix("</SYSTEM_MESSAGE>").strip()
    return facts


def pi(row, text, path):
    facts = _metadata(row, {"type": "kind", "timestamp": "at", "id": "entry_id",
                          "parentId": "parent_entry", "version": "version", "parentSession": "parent_session"})
    if text:
        facts.update(_fields(row, {"cwd": "cwd"}))
    message = records._dict(row, "message")
    facts.update(_metadata(message, {"role": "role", "toolCallId": "result_call_id", "stopReason": "stop"}))
    if text:
        facts.update(_fields(message, {"errorMessage": "error"}))
    content = message.get("content")
    facts["blocks"] = _blocks(content, text)
    facts["event"] = "header" if row.get("type") == "session" else "other"
    if row.get("type") == "message":
        facts["event"] = {"user": "user", "assistant": "assistant", "toolResult": "result"}.get(message.get("role"), "other")
        if text:
            body = _joined_text(content)
            facts["message_text"] = body
            skill = _PI_SKILL.match(body.strip()) if message.get("role") == "user" else None
            if skill:
                args = (skill.group(3) or "").strip()
                facts["skill_command"] = "/skill:" + skill.group(1) + (" " + args if args else "")
    return facts


PROJECTORS = {"claude-code": claude, "codex": codex, "agy": agy, "pi": pi}

def header_facts(harness, row, text):
    """Only fields consulted while screening a source, even for a malformed body."""
    if harness == "claude-code":
        facts = _metadata(row, {"type": "kind", "timestamp": "at", "sessionId": "session",
                              "isSidechain": "sidechain", "entrypoint": "entrypoint"})
    elif harness == "codex":
        facts = _metadata(row, {"type": "kind"})
        if facts.get("kind") != "session_meta":
            return facts
        row = records._dict(row, "payload")
        facts["thread"] = records._thread(row)
        facts.update(_metadata(row, {"id": "payload_id", "originator": "entrypoint",
                                   "thread_source": "thread_source", "agent_id": "agent"}))
    elif harness == "pi":
        facts = _metadata(row, {"type": "kind", "version": "version", "id": "entry_id"})
    else:
        return _metadata(row, {"type": "kind", "source": "source", "step_index": "step_index", "created_at": "at"})
    if text:
        facts.update(_fields(row, {"cwd": "cwd"}))
    return facts

def bind(harness, row, facts, state, line, text):
    """Attach native and convention-based identity in physical order, per source."""
    event = facts["event"]
    if harness == "pi":
        entry = facts.get("entry_id")
        if line == 1 or not all(isinstance(facts.get(key), str) for key in ("kind", "entry_id", "at")):
            return
        previous = state.get("previous")
        facts["branch"] = previous is not None and previous != facts.get("parent_entry")
        state["previous"] = entry
        names = state.setdefault("calls", {})
        if event == "assistant":
            for block in facts["blocks"]:
                if block.get("kind") == "toolCall" and isinstance(block.get("id"), str):
                    block["call_id"] = names[block["id"]] = f"{entry}:{block['id']}"
        if event == "result":
            facts["call_id"] = names.get(facts.get("result_call_id"))
    elif harness == "agy":
        pending = state.setdefault("pending", [])
        background = state.setdefault("background", {})
        if event == "assistant":
            state["pending"] = [c.get("id") for c in facts["calls"]]
        elif event == "result" and pending:
            facts["call_id"] = pending.pop(0)
            if facts.get("status") == "RUNNING" and facts.get("background_id"):
                background[facts["background_id"]] = facts["call_id"]
        elif event == "notification" and facts.get("sender") is not None:
            facts["call_id"] = background.pop(facts["sender"], None)
    elif harness == "codex":
        p = records._dict(row, "payload")
        if event == "header":
            facts["first_header"] = not state.get("header_seen")
            state["header_seen"] = True
            if facts["first_header"]:
                state["thread"] = facts["thread"]
            for parent in (p.get("forked_from_id"), index_codex._parent(p)):
                if parent is not None and not isinstance(parent, str):
                    raise TypeError("invalid Codex parent id")
            index_codex._identity(state, p)
            identity = state.get("identity")
            if identity:
                facts["identity"] = {k: list(v) if isinstance(v, list) else v for k, v in identity.items()}
        elif event == "user":
            lead = records._codex_lead(p.get("content"))
            role = "injected" if records._injected_prefix(lead) else "dispatch" if state.get("thread", {}).get("child") else "human"
            facts["origin_label"] = _label_origin(role, "prefix_rule", (), facts["origin"])
        elif event in ("call", "custom_call") and facts.get("name") == "spawn_agent":
            state.setdefault("spawns", {})[facts.get("call_id")] = line
        item = records._dict(p, "item")
        if row.get("type") == "event_msg" and p.get("type") == "item_completed" and item.get("type") == "SubAgentActivity":
            call = item.get("id")
            if call in state.get("spawns", {}) and item.get("agent_thread_id"):
                facts["dispatch"] = {**_metadata(item, {"agent_thread_id": "child"}),
                                     "call": call, "line": state["spawns"][call],
                                     "basis": "native", "rule": "native_metadata"}
    elif harness == "claude-code":
        if facts.get("kind") == "fork-context-ref" and line == 1:
            facts["fork_context"] = True
        schedule = state.setdefault("schedule", set())
        for block in facts["blocks"]:
            if event == "assistant" and block.get("form") == "call" and block.get("name") in ("CronCreate", "CronDelete", "ScheduleWakeup"):
                schedule.add(block.get("id"))
            if event == "user" and block.get("form") == "result" and block.get("result_id") in schedule:
                schedule.discard(block["result_id"])
                if text and row.get("toolUseResult") is not None:
                    # Only a result bound to a scheduler call may emit its native receipt.
                    facts["schedule_response"] = row["toolUseResult"]
        child = records._dict(row, "toolUseResult").get("agentId")
        if isinstance(child, str) and child:
            facts["launched_agent"] = child
        if facts.get("kind") == "continued-in" and isinstance(row.get("continuedInSessionId"), str):
            facts["continued_in"] = row["continuedInSessionId"]


def _label_origin(role, rule, flags, origin):
    record = {"role": role, "role_basis": rule, "_flags": flags, "origin": origin}
    labels.label(record)
    return _fields(record, {"role": "role", "basis": "basis", "rule": "rule", "conflict": "conflict"})
