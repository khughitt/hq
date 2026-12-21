"""Codex: the `threads` table of `<home>/state_5.sqlite`.
Contract: docs/sessions.md."""
import os
import sqlite3
from functools import partial
from pathlib import Path

from harness_evidence.homes import homes as evidence_homes
from hq_cli import color

from .model import Adapter, Home, Session, SourceError


homes = partial(evidence_homes, harness="codex")


CODEX_COLUMNS = ("id", "rollout_path", "source", "thread_source", "archived", "preview", "cwd",
                 "recency_at_ms", "name", "title")


def check_thread(path: Path, row: dict) -> None:
    """Values the list relies on; anything else is schema drift and stops the list."""
    expected = {
        "id": lambda v: isinstance(v, str) and v != "",
        "source": lambda v: isinstance(v, str),
        "thread_source": lambda v: v is None or isinstance(v, str),
        "cwd": lambda v: isinstance(v, str) and os.path.isabs(v),
        "rollout_path": lambda v: isinstance(v, str) and os.path.isabs(v),
        "recency_at_ms": lambda v: isinstance(v, int),
        "archived": lambda v: v in (0, 1) and isinstance(v, int),
        "name": lambda v: v is None or isinstance(v, str),
        "title": lambda v: v is None or isinstance(v, str),
    }
    for column, valid in expected.items():
        if not valid(row[column]):
            raise SourceError(f"{path}: thread {row['id']!r} has {column} = {row[column]!r}; "
                              "Codex's state schema changed")


def read_codex(home: Home, archived: bool) -> tuple[list[Session], dict[str, int]]:
    """Threads with a preview (Codex's own visible indexes require one); archived ones only
    when asked. Codex's schema is internal: a missing column stops the list."""
    path = home.path / "state_5.sqlite"
    if not path.is_file():
        raise SourceError(f"{path}: Codex state database is missing")
    try:
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise SourceError(f"{path}: {error}") from None
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
        if not columns:
            raise SourceError(f"{path}: no threads table; Codex's state schema changed")
        missing = [column for column in CODEX_COLUMNS if column not in columns]
        if missing:
            raise SourceError(f"{path}: threads lacks {', '.join(missing)}; Codex's state schema changed")
        query = f"SELECT {', '.join(CODEX_COLUMNS)} FROM threads WHERE preview <> ''"
        if not archived:
            query += " AND archived = 0"
        rows = db.execute(query).fetchall()
    except sqlite3.Error as error:
        raise SourceError(f"{path}: {error}") from None
    finally:
        db.close()
    sessions = []
    for row in rows:
        check_thread(path, dict(zip(CODEX_COLUMNS, row)))
    for tid, rollout, source, thread_source, archived_flag, _, cwd, recency_ms, name, title in rows:
        transcript = Path(rollout)
        # Subagents carry a JSON source, `exec` runs source "exec"; never has_user_event (always 0).
        if source not in ("cli", "vscode") or thread_source not in (None, "user"):
            excluded = "non-interactive"
        elif not transcript.is_file():
            excluded = "transcript gone"
        else:
            excluded = None
        sessions.append(Session(home=home, id=tid, cwd=cwd, recency_ms=recency_ms,
                                label=name if name and name.strip() else (title or ""),
                                transcript=transcript, excluded=excluded, archived=archived_flag == 1))
    return sessions, {}


def resume_argv(session: Session, flags: list[str]) -> list[str]:
    return ["codex", *flags, "resume", session.id]   # Codex takes its flags before the subcommand


def archive_sources(user_home: Path) -> tuple:
    from session_archive.config import PruneHooks, Source
    from session_archive.decide import codex_is_transcript
    from session_archive.inputs import ROLLOUT_RE, codex_units
    from session_archive.prune import delete_codex_unit

    def thread_id(path: Path) -> str | None:
        match = ROLLOUT_RE.fullmatch(path.name)
        return match[1] if match else None

    hooks = PruneHooks(harness="codex", units=codex_units, delete_unit=delete_codex_unit,
                       is_transcript=codex_is_transcript, thread_id=thread_id,
                       needs_probe=True, thread_identity=True)
    personal, work = homes(user_home)
    return (
        Source(personal.name, "codex", personal.path, personal.path / "sessions", hooks),
        Source("codex-archived", "codex", personal.path, personal.path / "archived_sessions", None),
        Source(work.name, "codex", work.path, work.path / "sessions", None),
    )


ADAPTER = Adapter(
    slug="codex", alias="codex", colour=color.harness_colour("codex"), home_variable="CODEX_HOME",
    homes=homes, list_sessions=read_codex, notes_segment=lambda notes: None,
    exclusion_reasons=("non-interactive", "transcript gone"), resume_argv=resume_argv,
    short_id=lambda tid: tid[-8:],   # a UUIDv7 starts with its timestamp; the tail is random
    archive_sources=archive_sources, episode_env="SESSION_LOGS_CODEX",
    episode_root=lambda user_home: user_home / ".codex" / "sessions",
    supports_archived=True)
