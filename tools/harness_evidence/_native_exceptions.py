"""Offline catalogue projections for native relay exceptions. Never used on a live hook."""
from contextlib import closing
import json
import re
import sqlite3
from uuid import UUID

from . import consumer, index_codex
from .lines import Place


def _codex_model(path, inputs):
    def lines(handle):
        offset = 0
        for raw in handle:
            yield offset, raw
            offset += len(raw)

    place = Place("codex", "file", None, "explicit", path.name, path)
    with path.open("rb") as handle:
        contexts = [row for row in index_codex.extract(lines(handle), {}, place=place, text=False)
                    if row.get("native_kind") == "turn_context" and row.get("context")]
    row = contexts[-1]
    context = row["context"]
    at = row["at_ms"]
    if row["identity"]["session"] != inputs["thread"]:
        raise ValueError("different rollout thread")
    reason = None
    if inputs["lo"] < at + 1000:
        reason = "earlier-turn" if inputs["hi"] < at - 1000 else "turn-boundary"
    return {"verified": reason is None, "reason": reason,
            "model": context["model"] if reason is None else None,
            "effort": context["effort"] if reason is None else None,
            "recordModel": context["model"], "recordEffort": context["effort"], "at": at}


def _varint(blob, cursor):
    value = 0
    for shift in range(0, 70, 7):
        if cursor == len(blob):
            raise ValueError("truncated varint")
        byte = blob[cursor]
        cursor += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, cursor
    raise ValueError("oversized varint")


def _fields(blob):
    """Yield protobuf length-delimited fields, skipping well-formed scalar fields."""
    cursor = 0
    while cursor < len(blob):
        tag, cursor = _varint(blob, cursor)
        field, wire = divmod(tag, 8)
        if not field or wire not in (0, 1, 2, 5):
            raise ValueError("invalid field")
        if wire == 0:
            _, cursor = _varint(blob, cursor)
            continue
        if wire == 2:
            size, cursor = _varint(blob, cursor)
        else:
            size = 8 if wire == 1 else 4
        end = cursor + size
        if end > len(blob):
            raise ValueError("truncated field")
        if wire == 2:
            yield field, blob[cursor:end]
        cursor = end


def _generation(blob):
    message = dict(_fields(blob))[1]
    data = {}
    for field, value in _fields(message):
        if field in (19, 21):
            data["model" if field == 19 else "label"] = value.decode()
        elif field == 20:
            pair = dict(_fields(value))
            data[pair[1].decode()] = pair[2].decode()
    return data


def _agy_model(db, inputs):
    step = inputs["step"]
    result = {"step": step, "generation": None, "model": None, "effort": None,
              "reason": "no-generation", "verified": False}
    for idx, blob in db.execute("SELECT idx,data FROM gen_metadata ORDER BY idx DESC"):
        row = _generation(blob)
        if row["cascade_id"] != inputs["conversation"]:
            raise ValueError("generation belongs to another conversation")
        if int(row["last_step_index"]) >= step:
            continue
        result["generation"] = idx
        if row.get("trajectory_id") != inputs["trajectory"]:
            result["reason"] = "trajectory-mismatch"
        elif not row.get("model"):
            result["reason"] = "no-model"
        else:
            label = re.fullmatch(r"[^()]* \(([A-Za-z]+)\)", row.get("label", ""))
            effort = label[1].lower() if label else None
            model = row["model"].removesuffix("-" + effort) if effort else row["model"]
            result.update(verified=True, model=model, effort=effort, reason=None)
        break
    return result


def _agy_role(db, conversation):
    try:
        has_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trajectory_metadata_blob'").fetchone()
        row = has_table and db.execute("SELECT data FROM trajectory_metadata_blob WHERE id='main' LIMIT 1").fetchone()
        if row:
            fields = dict(_fields(row[0]))
            root = fields[6].decode()
            parent = fields.get(5, b"").decode()
            if parent and (root == conversation or parent == conversation or str(UUID(parent)) != parent):
                raise ValueError("invalid parent")
        else:
            row = db.execute("SELECT data FROM gen_metadata ORDER BY idx LIMIT 1").fetchone()
            gen = _generation(row[0])
            if gen["cascade_id"] != conversation:
                raise ValueError("different conversation")
            root = gen["root_cascade_id"]
        if str(UUID(root)) != root:
            raise ValueError("invalid root")
    except (IndexError, KeyError, TypeError, ValueError, sqlite3.Error):
        return {"kind": "unknown", "rootConversationId": None}
    return {"kind": "root" if root == conversation else "subagent", "rootConversationId": root}


def _question(path, inputs):
    facts = [frame["facts"] for frame in consumer.records(path, "codex", text=True)
             if frame["object"] == "consumer_record"]
    call, = [row for row in facts if row["event"] == "call"]
    output, = [row for row in facts if row["event"] == "result"]
    end, = [row for row in facts if row["event"] == "turn_end"]
    builtin = call["name"] == "request_user_input" and call.get("namespace") is None
    answer = json.loads(output["result_text"]) if builtin and output["call_id"] == call["call_id"] else None
    matches = inputs["item"] == call["call_id"]
    receipt = "absent"
    if matches and answer is not None:
        receipt = "consumed" if answer == inputs["answer"] else "mismatch"
    return {"call": call["call_id"], "outputCall": output["call_id"] if answer is not None else None,
            "turn": end["turn_id"], "answer": answer, "provenance": (
                "unidentified" if not matches else "built-in" if builtin else "other"), "receipt": receipt}


def decode(reader, path, inputs):
    if reader in ("agy-classification", "agy-model"):
        uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return _agy_model(db, inputs) if reader == "agy-model" else _agy_role(db, inputs["conversation"])
    if reader == "codex-model":
        return _codex_model(path, inputs)
    if reader == "codex-question":
        return _question(path, inputs)
    if reader == "codex-route":
        request = json.loads(path.read_bytes())[inputs["index"]]
        question, = request["questions"]
        accepted = request["isBlocking"] is True and question["isSecret"] is False
        call = [request[k] for k in ("threadId", "turnId", "itemId")]
        return {"accepted": accepted, "callId": json.dumps(call, separators=(",", ":")) if accepted else None,
                "answer": {"answers": {question["id"]: {"answers": [question["options"][inputs["option"]]["label"]]}}}
                if accepted else None}
    if reader == "codex-initialize":
        response = json.loads(path.read_bytes())[inputs["index"]]
        agent = response.get("userAgent", "")
        return {"accepted": bool(re.match(r"^[^/\s]+/0\.166\.0(?: \(|$)", agent))
                and response.get("codexHome") == inputs["home"]}
    raise ValueError(f"unknown exception reader {reader}")
