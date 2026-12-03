"""Delivery facts on injection pieces (projection `delivery/1`).

Each Claude Code and Codex injection piece carries four more keys, always present:

- `record`: the native record identity the piece came from (Claude `uuid`), else None.
  A resumed Claude file copies earlier records with their `uuid`, so equal values across
  a session's files name one delivery rather than two.
- `event`: the native hook event for a Claude `hook_*` attachment (`hookEvent`), else None.
- `segments`: for Codex `# AGENTS.md`, every part split into ordered byte segments
  `{part, role, utf8_bytes, sha256}` with role `wrapper`, `user_instructions`,
  `project_doc` or `other`; None when no verified boundary exists or it does not apply.
- `segment_reason`: why `segments` is None for a piece it applies to
  (`unrecognized_wrapper`, `no_separator`, `repeated_separator`), else None.

The Codex boundary is the harness's own layout: a header line and `<INSTRUCTIONS>`,
the user instructions, `--- project-doc ---` between blank lines, the project
documents, then `</INSTRUCTIONS>`. Without exactly one separator the text cannot be
assigned to either source, so it stays unattributed.
"""

from __future__ import annotations

import hashlib

__all__ = ["FIELDS", "PROJECTION", "agents_segments", "piece"]

PROJECTION = "delivery/1"
FIELDS = ("record", "event", "segments", "segment_reason")

_OPEN = "<INSTRUCTIONS>\n"
_CLOSE = "\n</INSTRUCTIONS>"
_SEPARATOR = "\n\n--- project-doc ---\n\n"


def piece(base: dict, *, record=None, event=None, segments=None, segment_reason=None) -> dict:
    """`base` with the delivery keys added."""
    return {**base, "record": record, "event": event, "segments": segments,
            "segment_reason": segment_reason}


def _segment(part: int, role: str, text: str) -> dict:
    data = text.encode("utf-8")
    return {"part": part, "role": role, "utf8_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def agents_segments(blocks: list[str]) -> tuple[list[dict] | None, str | None]:
    """Segments of a Codex `# AGENTS.md` message's text blocks, or (None, reason)."""
    if not blocks:
        return None, "unrecognized_wrapper"
    text = blocks[0]
    start = text.find(_OPEN)
    end = text.rfind(_CLOSE)
    if not text.startswith("# AGENTS.md") or start < 0 or end < start + len(_OPEN):
        return None, "unrecognized_wrapper"
    body = text[start + len(_OPEN):end]
    count = body.count(_SEPARATOR)
    if count != 1:
        return None, "no_separator" if count == 0 else "repeated_separator"
    user, project = body.split(_SEPARATOR)
    segments = [_segment(0, "wrapper", text[:start + len(_OPEN)]),
                _segment(0, "user_instructions", user),
                _segment(0, "wrapper", _SEPARATOR),
                _segment(0, "project_doc", project),
                _segment(0, "wrapper", text[end:])]
    segments += [_segment(i, "other", block) for i, block in enumerate(blocks[1:], 1)]
    return segments, None
