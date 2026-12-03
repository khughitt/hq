"""Normalized, ordered evidence from Crush SQLite message parts."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path

from . import crush_store

__all__ = ["DecodedEvent", "DecodedSession", "decode_sessions"]

FINISH = {
    "end_turn": "completed", "canceled": "interrupted", "tool_use": "tool_use",
    "error": "unknown", "max_tokens": "unknown", "content_filter": "unknown", "unknown": "unknown",
}
NON_PROMPT_PARTS = {"shell_command", "sub_agent_report"}
SYNTHETIC_TEXT = ("<subagent-report ", "<system_info>")


@dataclass(frozen=True)
class DecodedEvent:
    position: tuple[str, int]
    role: str
    at_ms: int
    kind: str
    basis: str = "recorded"
    text: str = ""
    context: str = ""
    provider_id: str | None = None
    tool: str | None = None
    command: str | None = None
    call_position: tuple[str, int] | None = None
    error: bool | None = None
    finish: str | None = None
    raw_sha256: str | None = None
    malformed: bool = False
    unsupported: bool = False


@dataclass(frozen=True)
class DecodedSession:
    metadata: crush_store.CrushSession
    events: tuple[DecodedEvent, ...]
    malformed: int
    unsupported: int
    unknown_origin: int


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")).hexdigest()


def _kind(part: object) -> str | None:
    if isinstance(part, dict) and isinstance(part.get("type"), str):
        return part["type"]
    return None


def _clock(value, fallback: int, multiplier: int = 1) -> int:
    return value * multiplier if type(value) is int and value > 0 else fallback


def _text(event: DecodedEvent, data: dict, prompt: bool) -> DecodedEvent:
    text, context, hidden = data.get("text"), data.get("context", ""), data.get("hidden", False)
    if not isinstance(text, str) or not isinstance(context, str) or type(hidden) is not bool:
        return replace(event, kind="unknown_user" if event.role == "user" else "unsupported", malformed=True)
    if hidden or text.lstrip().startswith(SYNTHETIC_TEXT):
        kind, basis = "injected", "recorded" if hidden else "convention"
    elif event.role == "user":
        kind, basis = ("human", "convention") if prompt and text.strip() else ("unknown_user", "unknown")
    elif event.role == "assistant":
        kind, basis = "assistant", "recorded"
    else:
        kind, basis = "text", "recorded"
    return replace(event, kind=kind, basis=basis, text=text, context=context)


def _command(data: dict) -> str | None:
    inputs = data.get("input")
    if not isinstance(inputs, str):
        return None
    try:
        value = json.loads(inputs)
    except ValueError:
        return None
    command = value.get("command") if isinstance(value, dict) else None
    return command if isinstance(command, str) and command.strip() else None


def _tool_call(event: DecodedEvent, data: dict, pending: dict[str, list[DecodedEvent]]) -> DecodedEvent:
    provider, name = data.get("id"), data.get("name")
    if event.role != "assistant" or not all(isinstance(value, str) and value for value in (provider, name)):
        return replace(event, malformed=True)
    local_bash = name == "bash" and not data.get("provider_executed", False)
    command = _command(data) if local_bash else None
    event = replace(event, provider_id=provider, tool=name, command=command,
                    at_ms=_clock(data.get("started_at_ms"), event.at_ms),
                    malformed=local_bash and command is None)
    pending.setdefault(provider, []).append(event)
    return event


def _tool_result(event: DecodedEvent, data: dict, pending: dict[str, list[DecodedEvent]]) -> DecodedEvent:
    provider, name, text, error = (data.get(key) for key in ("tool_call_id", "name", "content", "is_error"))
    if event.role not in ("tool", "user") or not isinstance(provider, str) or not provider:
        return replace(event, malformed=True)
    malformed = (not isinstance(text, str) or type(error) is not bool
                 or (name is not None and not isinstance(name, str)))
    held = pending.get(provider, [])
    possible = [entry for entry in held if name in (None, "", entry.tool)]
    call = possible[0] if len(possible) == 1 and not malformed else None
    if call is not None:
        held.remove(call)
        if not held:
            del pending[provider]
    return replace(event, provider_id=provider, tool=name if isinstance(name, str) else None,
                   text=text if isinstance(text, str) else "", error=error if type(error) is bool else None,
                   at_ms=_clock(data.get("finished_at_ms"), event.at_ms),
                   call_position=call.position if call is not None else None,
                   malformed=malformed)


def _message_stop(part: object) -> bool:
    if _kind(part) != "finish":
        return False
    data = part.get("data")
    return isinstance(data, dict) and data.get("reason") == "stop"


def _decode_part(event: DecodedEvent, part, prompt: bool, summary: bool, pending, finish_count: int):
    kind = _kind(part)
    data = part.get("data") if kind is not None else None
    if kind is None or not isinstance(data, dict):
        return replace(event, kind="unsupported", malformed=True)
    if summary:
        return replace(event, kind="summary")
    event = replace(event, kind=kind)
    if kind == "text":
        return _text(event, data, prompt)
    if kind == "tool_call":
        return _tool_call(event, data, pending)
    if kind == "tool_result":
        return _tool_result(event, data, pending)
    if kind == "finish":
        reason = data.get("reason")
        when = _clock(data.get("time"), event.at_ms, 1000)
        if event.role in ("user", "tool"):
            # Observed on stored user and tool rows. Only an assistant marker can end a turn.
            return replace(event, kind="message_finish", at_ms=when,
                           unsupported=not _message_stop(part), malformed=finish_count != 1)
        known = isinstance(reason, str) and reason in FINISH
        valid = event.role == "assistant" and finish_count == 1
        return replace(event, finish=FINISH[reason] if valid and known else "unknown",
                       at_ms=when, unsupported=not known, malformed=not valid)
    if kind in NON_PROMPT_PARTS or kind in {"reasoning", "image_url", "binary"}:
        return event
    return replace(event, kind="unsupported", unsupported=True)


def _decode(transcript: crush_store.CrushTranscript) -> DecodedSession:
    events, seen, pending = [], set(), {}
    malformed = 0
    meta = transcript.session
    for row in transcript.messages:
        mid, role, created = row["id"], row["role"], row["created_at"]
        if (not isinstance(mid, str) or not mid or mid in seen or not isinstance(role, str)
                or type(created) is not int):
            malformed += 1
            continue
        seen.add(mid)
        summary = bool(row["is_summary_message"])
        try:
            parts = json.loads(row["parts"])
        except (TypeError, ValueError):
            malformed += 1
            parts = None
        if parts is not None and not isinstance(parts, list):
            malformed += 1
            parts = None
        parts = parts or []
        kinds = [_kind(part) for part in parts]
        finish_count = kinds.count("finish")
        prompt = (role == "user" and not meta.parent_session_id and not meta.channel
                  and all(kind in {"text", "image_url", "binary"} or (finish_count == 1 and _message_stop(part))
                          for kind, part in zip(kinds, parts)))
        decoded = []
        for index, part in enumerate(parts):
            event = DecodedEvent((mid, index), role, created * 1000, "part", raw_sha256=_digest(part))
            decoded.append(_decode_part(event, part, prompt, summary, pending, finish_count))
        boundary = "summary" if summary else "message"
        if role == "user" and not summary:
            results = [event for event in decoded if event.kind == "tool_result"]
            continuation = (results and all(event.call_position is not None for event in results)
                            and all(event.kind in {"tool_result", "message_finish"}
                                    and not event.malformed and not event.unsupported for event in decoded))
            if not continuation:
                boundary = "input_boundary"
                pending.clear()
                decoded = [replace(event, call_position=None) if event.call_position is not None else event
                           for event in decoded]
        events.append(DecodedEvent((mid, -1), role, created * 1000, boundary))
        events.extend(decoded)
    return DecodedSession(meta, tuple(events), malformed + sum(event.malformed for event in events),
                          sum(event.unsupported for event in events),
                          sum(event.kind == "unknown_user" for event in events))


def decode_sessions(database: Path, session_id: str | None = None, *,
                    identity: tuple[int, int] | None = None) -> tuple[DecodedSession, ...]:
    """Decode all selected rows from one protected SQLite snapshot."""
    return tuple(_decode(row) for row in crush_store.read_sessions(database, session_id, identity=identity))
