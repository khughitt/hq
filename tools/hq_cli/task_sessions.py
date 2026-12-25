"""Resolve and filter `hq sessions --task <task-id>` via `tasks show` and harness stores."""
from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess

import harness_stores
from harness_stores import Adapter, Home, Session

from .selection import Selection

__all__ = [
    "LiveClaim",
    "TaskSessionError",
    "TaskSessionRef",
    "collect",
    "extract_refs",
    "fetch_task",
    "parse_ref",
]


class TaskSessionError(Exception):
    """`tasks show` failed, returned unexpected JSON, or yielded no resumable sessions."""


@dataclass(frozen=True)
class TaskSessionRef:
    slug: str | None            # canonical adapter slug when known, None for bare or unknown prefix
    unknown_prefix: str | None  # non-None when tagged with an unrecognized or malformed prefix
    session_id: str
    raw: str
    source: str                 # "claim", "park", or "note"
    host: str | None = None

    @property
    def display(self) -> str:
        if self.slug is not None:
            return f"{self.slug}:{self.session_id}"
        if self.unknown_prefix is not None:
            return self.raw
        return self.session_id


@dataclass(frozen=True)
class LiveClaim:
    ref_key: tuple[str | None, str | None, str]
    display: str
    host: str | None
    pid: int | None
    unverified: str | None


def _printable(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", text).encode("utf-8", "replace").decode()


def _resolve_adapter(prefix: str) -> Adapter | None:
    try:
        return harness_stores.by_slug(prefix)
    except KeyError:
        pass
    try:
        return harness_stores.by_alias(prefix)
    except KeyError:
        return None


def parse_ref(raw: str) -> tuple[str | None, str | None, str]:
    if ":" not in raw:
        return None, None, raw
    prefix, session_id = raw.split(":", 1)
    if not prefix or not session_id:
        return None, prefix or raw, session_id
    adapter = _resolve_adapter(prefix)
    if adapter is not None:
        return adapter.slug, None, session_id
    return None, prefix, session_id


def _require_nonempty_str(value, field: str, task_id: str) -> str:
    if not isinstance(value, str) or not value:
        raise TaskSessionError(
            f"tasks show {_printable(task_id)}: unexpected {field} {_printable(repr(value))}")
    return value


def _optional_nonempty_str(mapping: dict, key: str, field: str, task_id: str) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    return _require_nonempty_str(value, field, task_id)


def _optional_str(mapping: dict, key: str, field: str, task_id: str) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TaskSessionError(
            f"tasks show {_printable(task_id)}: unexpected {field} {_printable(repr(value))}")
    return value or None


def _error_detail(stderr: str, stdout: str) -> str:
    text = stderr.strip() or stdout.strip()
    if text:
        try:
            payload = json.loads(text)
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                detail = payload["error"].get("detail")
                if isinstance(detail, str) and detail:
                    return detail
        except json.JSONDecodeError:
            pass
    return text or "unknown error"


def fetch_task(task_id: str) -> dict:
    """Read one `tasks show --no-fetch --json -- <task-id>` response object."""
    if not task_id.strip() or "\n" in task_id or "\r" in task_id:
        raise TaskSessionError("task id must be a non-empty single-line identifier")
    tasks = shutil.which("tasks")
    if tasks is None:
        raise TaskSessionError("tasks is not on PATH; --task reads sessions from `tasks show`")
    safe_id = _printable(task_id)
    result = subprocess.run(
        [tasks, "show", "--no-fetch", "--json", "--", task_id],
        capture_output=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        detail = _printable(_error_detail(result.stderr, result.stdout))
        raise TaskSessionError(f"tasks show {safe_id} exited {result.returncode}: {detail}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise TaskSessionError(
            f"tasks show {safe_id}: unexpected output ({_printable(repr(error))})") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("task"), dict):
        raise TaskSessionError(f"tasks show {safe_id}: unexpected output (missing task object)")
    return payload


def extract_refs(payload: dict, task_id: str) -> tuple[list[TaskSessionRef], LiveClaim | None]:
    """Extract session references in ownership order: top-level claim, claim root, top-level park,
    then task.notes newest-first."""
    safe_id = _printable(task_id)
    raw_entries: list[tuple[str, str, str | None, bool]] = []   # (raw, source, host, is_claim_primary)
    live_meta: tuple[str | None, int | None, str | None] | None = None
    claim_root_slug: str | None = None

    claim = payload.get("claim")
    if claim is not None:
        if not isinstance(claim, dict):
            raise TaskSessionError(f"tasks show {safe_id}: unexpected claim {_printable(repr(claim))}")
        session = _require_nonempty_str(claim.get("session"), "claim.session", task_id)
        root_session = _optional_nonempty_str(claim, "root_session", "claim.root_session", task_id)
        host = _optional_str(claim, "host", "claim.host", task_id)
        live = claim.get("live", False)
        if not isinstance(live, bool):
            raise TaskSessionError(f"tasks show {safe_id}: unexpected claim.live {_printable(repr(live))}")
        pid = claim.get("pid")
        if pid is not None and (isinstance(pid, bool) or not isinstance(pid, int)):
            raise TaskSessionError(f"tasks show {safe_id}: unexpected claim.pid {_printable(repr(pid))}")
        unverified = _optional_str(claim, "unverified", "claim.unverified", task_id)
        raw_entries.append((session, "claim", host, True))
        if root_session is not None:
            claim_root_slug, _, _ = parse_ref(root_session)
            raw_entries.append((root_session, "claim", host, False))
        if live:
            live_meta = (host, pid, unverified)

    park = payload.get("park")
    if park is not None:
        if not isinstance(park, dict):
            raise TaskSessionError(f"tasks show {safe_id}: unexpected park {_printable(repr(park))}")
        session = _require_nonempty_str(park.get("session"), "park.session", task_id)
        host = _optional_str(park, "host", "park.host", task_id)
        raw_entries.append((session, "park", host, False))

    task = payload["task"]
    notes = task.get("notes")
    if notes is not None:
        if not isinstance(notes, list):
            raise TaskSessionError(f"tasks show {safe_id}: unexpected notes {_printable(repr(notes))}")
        for index, note in enumerate(notes):
            if not isinstance(note, dict):
                raise TaskSessionError(
                    f"tasks show {safe_id}: unexpected notes[{index}] {_printable(repr(note))}")
        for index in range(len(notes) - 1, -1, -1):
            note = notes[index]
            harness_session = _optional_nonempty_str(
                note, "harness_session", f"notes[{index}].harness_session", task_id)
            root_session = _optional_nonempty_str(
                note, "root_session", f"notes[{index}].root_session", task_id)
            if harness_session is not None:
                raw_entries.append((harness_session, "note", None, False))
            if root_session is not None:
                raw_entries.append((root_session, "note", None, False))

    parsed = [(*parse_ref(raw), raw, source, host, is_claim_primary)
              for raw, source, host, is_claim_primary in raw_entries]

    tagged_slugs_by_id: dict[str, set[str]] = {}
    for slug, _, session_id, _, _, _, _ in parsed:
        if slug is not None:
            tagged_slugs_by_id.setdefault(session_id, set()).add(slug)

    refs: list[TaskSessionRef] = []
    seen: set[tuple[str | None, str | None, str]] = set()
    live_claim: LiveClaim | None = None
    for slug, unknown_prefix, session_id, raw, source, host, is_claim_primary in parsed:
        if slug is None and unknown_prefix is None:
            known = tagged_slugs_by_id.get(session_id, set())
            if len(known) == 1:
                slug = next(iter(known))
            elif is_claim_primary and claim_root_slug == "codex":
                slug = "codex"
        key = (slug, unknown_prefix, session_id)
        ref = TaskSessionRef(slug, unknown_prefix, session_id, raw, source, host)
        if is_claim_primary and live_meta is not None:
            live_host, live_pid, live_unverified = live_meta
            live_claim = LiveClaim(key, ref.display, live_host, live_pid, live_unverified)
        if key not in seen:
            seen.add(key)
            refs.append(ref)
    return refs, live_claim


def _format_live_claim(claim: LiveClaim, display: str, local_host: str) -> str:
    safe_ref = _printable(display)
    if claim.host == local_host:
        details = [_printable(claim.host)]
        if claim.unverified:
            details.append(f"unverified: {_printable(claim.unverified)}")
        elif claim.pid is not None:
            details.append(f"pid {claim.pid}")
        return f"active claim on this host ({', '.join(details)}): {safe_ref}"
    if claim.host:
        return f"active claim on {_printable(claim.host)}: {safe_ref}"
    return f"active claim: {safe_ref}"


def collect(args, user_home: Path, keep: Callable[[Session], bool]) -> Selection:
    """Matched resumable sessions in ownership order, and what the task names beyond them."""
    task_id = args.task
    task = fetch_task(task_id)
    refs, live_claim = extract_refs(task, task_id)
    if not refs:
        raise TaskSessionError(
            f"no resumable sessions for task {_printable(task_id)}: task records no harness sessions")

    filter_slug = harness_stores.by_alias(args.harness).slug if args.harness is not None else None
    session_cache: dict[tuple[str, bool], list[Session]] = {}
    absent_homes: list[str] = []

    def candidate_homes(adapter: Adapter) -> list[Home]:
        available: list[Home] = []
        for home in adapter.homes(user_home):
            if args.home is not None and home.kind != args.home:
                continue
            if adapter.home_available(home):
                available.append(home)
            elif home.name not in absent_homes:
                absent_homes.append(home.name)
        return available

    def read_home(adapter: Adapter, home: Home, archived: bool) -> list[Session]:
        cache_key = (home.name, archived)
        if cache_key not in session_cache:
            sessions, _ = adapter.list_sessions(home, archived)
            session_cache[cache_key] = sessions
        return session_cache[cache_key]

    listed: list[Session] = []
    listed_keys: set[tuple[str, str, Path]] = set()
    unmatched: list[tuple[str, str]] = []
    harness_filtered: list[tuple[str, str]] = []
    live_display = live_claim.display if live_claim is not None else None

    for ref in refs:
        if filter_slug is not None and (
            ref.unknown_prefix is not None or (ref.slug is not None and ref.slug != filter_slug)
        ):
            harness_filtered.append((ref.display, f"filtered by --harness {args.harness}"))
            continue
        if ref.unknown_prefix is not None:
            unmatched.append((ref.display, "unknown harness slug"))
            continue

        if ref.slug is not None:
            adapters = [harness_stores.by_slug(ref.slug)]
        elif args.harness is not None:
            adapters = [harness_stores.by_alias(args.harness)]
        else:
            adapters = list(harness_stores.ADAPTERS)

        homes_by_adapter = [(adapter, home) for adapter in adapters for home in candidate_homes(adapter)]
        matches = [
            session
            for adapter, home in homes_by_adapter
            for session in read_home(adapter, home, args.archived)
            if session.id == ref.session_id
        ]

        if matches:
            resumable = [session for session in matches if session.excluded is None]
            if resumable:
                kept = [session for session in resumable if keep(session)]
                if kept:
                    kept.sort(key=lambda session: session.recency_ms, reverse=True)
                    if (live_claim is not None and ref.slug is None
                            and (ref.slug, ref.unknown_prefix, ref.session_id) == live_claim.ref_key):
                        slugs = {harness_stores.by_alias(s.home.harness).slug for s in kept}
                        if len(slugs) == 1:
                            live_display = f"{next(iter(slugs))}:{ref.session_id}"
                    for session in kept:
                        session_key = (session.home.name, session.id, session.transcript)
                        if session_key not in listed_keys:
                            listed_keys.add(session_key)
                            listed.append(session)
                else:
                    unmatched.append((ref.display, "outside --here"))
            else:
                reasons = list(dict.fromkeys(session.excluded for session in matches if session.excluded))
                unmatched.append((ref.display, ", ".join(reasons)))
            continue

        if not args.archived:
            archived_matches = [
                session
                for adapter, home in homes_by_adapter
                if adapter.supports_archived
                for session in read_home(adapter, home, True)
                if session.id == ref.session_id and session.archived
            ]
            if archived_matches:
                arch_resumable = [session for session in archived_matches if session.excluded is None]
                if arch_resumable:
                    if any(keep(session) for session in arch_resumable):
                        unmatched.append((ref.display, "archived; pass --archived"))
                    else:
                        unmatched.append((ref.display, "archived, outside --here"))
                else:
                    reasons = list(dict.fromkeys(
                        session.excluded for session in archived_matches if session.excluded))
                    unmatched.append((ref.display, "archived, " + ", ".join(reasons)))
                continue

        base = (f"absent in {args.home} home on this host"
                if args.home is not None else "absent on this host")
        reason = f"{base}; recorded on {_printable(ref.host)}" if ref.host else base
        unmatched.append((ref.display, reason))

    if not listed:
        diagnostics = unmatched + harness_filtered
        detail = "; ".join(f"{_printable(name)} ({reason})" for name, reason in diagnostics)
        raise TaskSessionError(f"no resumable sessions for task {_printable(task_id)}: {detail}")

    parts = [f"task {_printable(task_id)}: {min(len(listed), args.limit)} of {len(listed)} shown"]
    if live_claim is not None and live_display is not None:
        parts.append(_format_live_claim(live_claim, live_display, socket.gethostname()))
    if unmatched:
        parts.append("unmatched: " + "; ".join(
            f"{_printable(name)} ({reason})" for name, reason in unmatched))
    if absent_homes:
        parts.append("absent: " + ", ".join(absent_homes))
    coverage = {
        "task": task_id,
        "active_claim": {"session": live_display, "host": live_claim.host, "pid": live_claim.pid,
                         "unverified": live_claim.unverified} if live_claim is not None else None,
        "unmatched": [{"session": name, "reason": reason} for name, reason in unmatched],
        "absent": absent_homes,
    }
    return Selection(listed[:args.limit], len(listed), coverage, parts)
