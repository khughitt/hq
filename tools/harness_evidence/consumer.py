"""Physical transcript facts for HQ's episode, replay and compaction readers."""
import glob
import os
from pathlib import Path

from . import discover
from ._consumer_facts import PROJECTORS, bind, header_facts
from ._protocol import ProtocolError
from .header import _lines
from .lines import Line, _signature, decode

__all__ = ["records", "paths", "replay_roots", "claude_children", "matches", "objects", "check_frames"]


_STORE_PATTERNS = {"claude-code": "*/*.jsonl", "codex": "**/*.jsonl",
                   "agy": "brain/*/.system_generated/logs/transcript_full.jsonl", "pi": "*/*.jsonl"}


def paths(root, harness):
    """Yield the logical paths selected by the harness store pattern, including aliases."""
    root = Path(root)
    return sorted(root.glob(_STORE_PATTERNS[harness])) if root.is_dir() else []


def replay_roots(root, harness):
    """Candidate roots, including archived Codex rollouts in historical replay order."""
    patterns = {"claude-code": ("projects/*/*.jsonl",),
                "codex": ("sessions/*/*/*/rollout-*.jsonl", "archived_sessions/rollout-*.jsonl")}
    return sorted(Path(path) for pattern in patterns[harness] for path in glob.glob(str(Path(root) / pattern)))


def claude_children(path):
    pattern = Path(path).with_suffix("") / "subagents" / "*.jsonl"
    return sorted(map(Path, glob.glob(str(pattern))))


def matches(path, pattern):
    """Apply the caller's byte prefilter to the exact source, including cross-line matches."""
    return pattern.search(Path(path).read_bytes()) is not None


def _records(handle, size, path, harness, text, *, header_only=False, needles=None):
    state = {}
    for number, (offset, data) in enumerate(_lines(handle, size), 1):
        raw = bytes(data)
        if needles is not None and not any(needle in raw for needle in needles):
            continue
        complete = raw.endswith((b"\n", b"\r"))
        position = {"ref": f"file:{path}#L{number}", "line": number, "offset": offset, "end": offset + len(raw), "complete": complete}
        if not raw.strip():
            yield {**position, "object": "blank"}
            continue
        row = decode(Line(number, raw, complete))
        if row is None:
            yield {**position, "object": "unparsed", "reason": "malformed" if complete else "truncated"}
            continue
        facts = header_facts(harness, row, text) if header_only else PROJECTORS[harness](row, text, path)
        if not header_only:
            bind(harness, row, facts, state, number, text)
        yield {**position, "object": "consumer_record", "facts": facts}


def records(path, harness, *, text=False, read_path=None, size=None, header_only=False, needles=None):
    """Iterate physical rows lazily. An early header decision may close the iterator."""
    if harness not in PROJECTORS:
        raise ValueError(f"unsupported consumer harness: {harness}")
    with Path(read_path or path).open("rb") as handle:
        length = os.fstat(handle.fileno()).st_size
        if size is not None and size > length:
            raise ProtocolError("consumer source shorter than its declared span")
        yield from _records(handle, length if size is None else size, Path(path), harness, text,
                            header_only=header_only, needles=needles)


def _detect(handle, size):
    for number, (_, raw) in enumerate(_lines(handle, size), 1):
        row = decode(Line(number, bytes(raw), True))
        if row is None:
            continue
        if row.get("type") == "session" and "version" in row and "id" in row:
            return "pi"
        signature = _signature(row)
        if signature in ("claude", "codex", "agy"):
            return "claude-code" if signature == "claude" else signature
    return None


def objects(request, envelope):
    explicit = request.get("roots")
    roots = discover.roots(explicit=None if explicit is None else [(r["harness"], Path(r["path"])) for r in explicit])
    base = {**envelope, "request": request["id"]}
    for index, source in enumerate(request["files"]):
        path = Path(source["path"])
        root = discover._root_of(path, roots)
        harness = source.get("harness", root.harness if root else None)
        start = {**base, "file": index, "object": "file_start", "path": source["path"]}
        prefix = {**base, "file": index}
        started, count, status = False, 0, "ok"
        try:
            with Path(source.get("read_path") or path).open("rb") as handle:
                if source["size"] > os.fstat(handle.fileno()).st_size:
                    raise ProtocolError("consumer source shorter than its declared span")
                if harness is None:
                    harness = _detect(handle, source["size"])
                    handle.seek(0)
                yield {**start, "harness": harness, "filename_identity": discover.filename_identity(harness, path)}
                started = True
                if harness is None:
                    status = "unknown_format"
                else:
                    for frame in _records(handle, source["size"], path, harness, request.get("text", False)):
                        yield {**prefix, **frame}
                        count += 1
        except (OSError, ProtocolError, TypeError, ValueError, AttributeError, RecursionError) as error:
            if not started:
                yield {**start, "harness": harness, "filename_identity": discover.filename_identity(harness, path)}
            status = ("vanished" if isinstance(error, FileNotFoundError) else
                      "short_read" if isinstance(error, ProtocolError) else
                      "unreadable" if isinstance(error, OSError) else "invalid_source")
        yield {**prefix, "object": "file_end", "count": count, "status": status}
    yield {**base, "object": "request_end", "files": len(request["files"])}


def check_frames(request, frames):
    """Require complete ordered success for precisely the requested files."""
    frames = iter(frames)
    def take():
        frame = next(frames, None)
        if not isinstance(frame, dict) or frame.get("request") != request["id"]:
            raise ProtocolError("missing or mismatched consumer frame")
        return frame
    for index, source in enumerate(request["files"]):
        frame = take()
        if (frame.get("object"), frame.get("file"), frame.get("path")) != ("file_start", index, source["path"]):
            raise ProtocolError("missing consumer file_start")
        count = 0
        frame = take()
        while frame.get("file") == index and frame.get("object") in ("consumer_record", "blank", "unparsed"):
            count += 1
            if frame.get("line") != count:
                raise ProtocolError("consumer physical line sequence changed")
            frame = take()
        if (frame.get("object"), frame.get("file"), frame.get("count"), frame.get("status")) != ("file_end", index, count, "ok"):
            raise ProtocolError("incomplete consumer file")
    frame = take()
    if frame.get("object") != "request_end" or frame.get("files") != len(request["files"]) or next(frames, None) is not None:
        raise ProtocolError("incomplete consumer request")
