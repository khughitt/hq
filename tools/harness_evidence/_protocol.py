"""Shared request validation for reader and incremental index transports."""
from pathlib import PurePath
import re


class ProtocolError(Exception):
    """The request, rather than a source file, violates the wire contract."""


class IndexShortRead(ProtocolError):
    """A held index source stopped supplying bytes within its declared span."""


def _fields(value, allowed, required=()):
    if not isinstance(value, dict) or value.keys() - set(allowed) or set(required) - value.keys():
        raise ProtocolError("invalid object fields")


def _integer(value, minimum):
    if type(value) is not int or value < minimum:
        raise ProtocolError("expected an integer in range")


def _path(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ProtocolError("expected a nonempty path string")


def validate(value):
    """Reject the complete request before any response for it is emitted."""
    _fields(value, {"id", "files", "roots", "context", "cross_file", "text", "raw", "extract",
                    "append_only"}, {"id", "files"})
    if type(value["id"]) is not int:
        raise ProtocolError("id must be an integer")
    if not isinstance(value["files"], list):
        raise ProtocolError("files must be an array")
    profile = value.get("extract")
    index = profile == "index"
    meters = profile == "meters"
    consumer = profile == "consumer"
    if "extract" in value and not (index or meters or consumer):
        raise ProtocolError("unsupported extraction profile")
    if "append_only" in value and not index:
        raise ProtocolError("append_only requires extract:index")
    append_only = value.get("append_only", False)
    if type(append_only) is not bool:
        raise ProtocolError("append_only must be boolean")
    if index and (value.get("cross_file", False) or value.get("raw", False) or value.get("context")):
        raise ProtocolError("index extraction requires cross_file:false, raw:false and no context")
    if meters and any(value.get(key, False) for key in ("cross_file", "raw", "text", "context")):
        raise ProtocolError("meters extraction requires cross_file:false, raw:false, text:false and no context")
    if consumer and any(value.get(key, False) for key in ("cross_file", "raw", "context")):
        raise ProtocolError("consumer extraction requires cross_file:false, raw:false and no context")
    for file in value["files"]:
        required = {"path", "size", "identity"} if index else {"path", "size"}
        allowed = required if meters else required | {"read_path", "state"}
        if consumer:
            allowed = required | {"read_path", "harness"}
        _fields(file, allowed, required)
        if consumer and "harness" in file and file["harness"] not in ("claude-code", "codex", "agy", "pi"):
            raise ProtocolError("unsupported consumer harness")
        if index:
            _fields(file["identity"], {"device", "inode"}, {"device", "inode"})
            for number in file["identity"].values():
                _integer(number, 0)
        _path(file["path"])
        if file.get("read_path") is not None:
            if append_only:
                raise ProtocolError("append_only cannot use read_path")
            _path(file["read_path"])
        _integer(file["size"], 0)
        state = file.get("state")
        if state is not None:
            state_fields = {"next_line", "next_offset", "digest"} | ({"index"} if index else set())
            _fields(state, state_fields, state_fields)
            if index and not isinstance(state["index"], dict):
                raise ProtocolError("opaque index state must be an object")
            _integer(state["next_line"], 1)
            _integer(state["next_offset"], 0)
            if not isinstance(state["digest"], str) or re.fullmatch("[0-9a-f]{64}", state["digest"]) is None:
                raise ProtocolError("invalid checkpoint digest")
    roots = value.get("roots")
    if roots is not None:
        if not isinstance(roots, list):
            raise ProtocolError("roots must be an array or null")
        for root in roots:
            _fields(root, {"harness", "path"}, {"harness", "path"})
            if root["harness"] not in ("claude-code", "codex", "agy", "pi"):
                raise ProtocolError("unsupported root harness")
            _path(root["path"])
            if root["harness"] == "agy" and PurePath(root["path"]).name != "brain":
                raise ProtocolError("agy root must be a brain directory")  # As discover.roots.
    if not isinstance(value.get("context", []), list):
        raise ProtocolError("context must be an array")
    for path in value.get("context", []):
        _path(path)
    for key in ("cross_file", "text", "raw"):
        if type(value.get(key, False)) is not bool:
            raise ProtocolError(f"{key} must be boolean")
    return value
