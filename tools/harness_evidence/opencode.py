"""Normalize v1 and v2 OpenCode messages into ordered native evidence."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path

from . import opencode_store
from .sqlite_transcript import DecodedEvent

__all__ = ["DecodedSession", "decode_sessions"]

FINISH = {"stop": "completed", "tool-calls": "tool_use", "error": "unknown", "length": "unknown",
          "content-filter": "unknown"}


@dataclass(frozen=True)
class DecodedSession:
    metadata: opencode_store.Metadata
    events: tuple[DecodedEvent, ...]
    malformed: int
    unsupported: int
    unknown_origin: int


def _object(value):
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def _time(value, default):
    return value if type(value) is int and value > 0 else default


def _text(event, part, prompt):
    value = part.get("text")
    if not isinstance(value, str):
        return replace(event, kind="unsupported", malformed=True)
    if part.get("synthetic") or part.get("ignored"):
        return replace(event, kind="injected")
    if event.role == "user":
        kind = "human" if prompt and value.strip() else "unknown_user"
        return replace(event, kind=kind, basis="convention" if kind == "human" else "unknown", text=value)
    return replace(event, kind="assistant", text=value)


def _result_text(state, v2):
    if state.get("status") == "error":
        value = state.get("error")
        return value if isinstance(value, str) else None
    if not v2:
        value = state.get("output")
        return value if isinstance(value, str) else None
    value = state.get("content")
    if not isinstance(value, list) or not all(isinstance(part, dict) for part in value):
        return None
    parts = [part.get("text") for part in value if part.get("type") == "text"]
    return "\n".join(parts) if parts and all(isinstance(part, str) for part in parts) else None


def _shell_error(state) -> bool | None:
    metadata = state.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if any(metadata.get(key) for key in ("signal", "timeout", "killed", "interrupted")):
        return True
    if metadata.get("status") == "running":
        return None
    exit_code = metadata.get("exit")
    return exit_code != 0 if type(exit_code) is int else None


def _tool(event, part, v2):
    name = part.get("name" if v2 else "tool")
    provider = part.get("id" if v2 else "callID")
    state = part.get("state")
    if (event.role != "assistant" or not isinstance(state, dict)
            or not all(isinstance(v, str) and v for v in (name, provider))):
        return [replace(event, kind="unsupported", malformed=True)]
    clock = (part if v2 else state).get("time")
    clock = clock if isinstance(clock, dict) else {}
    inputs = state.get("input")
    command = inputs.get("command") if name in ("bash", "shell") and isinstance(inputs, dict) else None
    call = replace(event, kind="tool_call", provider_id=provider, tool=name,
                   command=command if isinstance(command, str) and command.strip() else None,
                   at_ms=_time(clock.get("created" if v2 else "start"), event.at_ms))
    status = state.get("status")
    if status not in ("completed", "error"):
        return [call]
    text = _result_text(state, v2)
    if status == "error":
        error = True
    elif text is None:
        error = None
    else:
        error = _shell_error(state) if name in ("bash", "shell") else False
    result = replace(event, kind="tool_result", provider_id=provider, tool=name, text=text or "",
                     error=error, call_position=call.position,
                     at_ms=max(call.at_ms, _time(clock.get("completed" if v2 else "end"), event.at_ms)))
    return [call, result]


def _parts(row, data, v2, role):
    if not v2:
        return [_object(part["data"]) for part in row["parts"]]
    if role == "user":
        return [{"type": "text", "text": data.get("text")}]
    inline = data.get("content")
    if "parts" not in row:
        return inline
    parts = []
    for record in row["parts"]:
        part = _object(record["data"])
        parts.append({**part, "type": record["type"]} if part is not None else None)
    # Match OpenCode's read order for a message with split rows and later inline writes.
    return parts + inline if isinstance(inline, list) else parts


def _decode_message(row, metadata, v2):
    data = _object(row["data"])
    at = _time(row["time_created"], metadata.time_created)
    role = row.get("type") if v2 else data.get("role") if data else None
    event = DecodedEvent((row["id"], -1), role if isinstance(role, str) else "", at,
                         "message", raw_sha256=_digest(row))
    if data is None or not isinstance(role, str):
        return [replace(event, kind="input_boundary", malformed=True)]
    if v2 and role == "idle":
        outcome = data.get("outcome")
        return [replace(event, kind="finish", finish="completed" if outcome == "succeeded" else "unknown")]
    if role in ("synthetic", "system", "location-switched"):
        return [replace(event, kind="injected")]
    if role not in ("user", "assistant"):
        return [replace(event, kind="unsupported", unsupported=True)]
    parts = _parts(row, data, v2, role)
    if not isinstance(parts, list):
        return [replace(event, kind="input_boundary", malformed=True)]
    if role == "user":
        event = replace(event, kind="input_boundary")
    prompt = role == "user" and not metadata.parent_id and not data.get("synthetic")
    events = [event]
    for index, part in enumerate(parts):
        current = replace(event, position=(row["id"], index), kind="part", raw_sha256=_digest(part))
        if not isinstance(part, dict):
            events.append(replace(current, kind="unsupported", malformed=True))
        elif part.get("type") == "text":
            events.append(_text(current, part, prompt))
        elif part.get("type") == "tool":
            events.extend(_tool(current, part, v2))
        elif part.get("type") not in ("reasoning", "step-start", "step-finish", "file", "snapshot", "patch",
                                      "compaction", "agent", "subtask", "retry"):
            events.append(replace(current, kind="unsupported", unsupported=True))
    finish = data.get("finish")
    if role == "assistant" and finish is not None:
        outcome = FINISH.get(finish, "unknown") if isinstance(finish, str) else "unknown"
        events.append(replace(event, position=(row["id"], -2), kind="finish", finish=outcome,
                              at_ms=max(item.at_ms for item in events)))
    return events


def decode_sessions(path: Path, session_id: str | None = None, *,
                    identity: tuple[int, int] | None = None) -> tuple[DecodedSession, ...]:
    sessions = []
    for metadata, messages in opencode_store.read_sessions(path, session_id, identity=identity):
        v2 = metadata.schema == "session_v2"
        events = tuple(event for row in messages for event in _decode_message(row, metadata, v2))
        sessions.append(DecodedSession(metadata, events, sum(event.malformed for event in events),
                                       sum(event.unsupported for event in events),
                                       sum(event.kind == "unknown_user" for event in events)))
    return tuple(sessions)
