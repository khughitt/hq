"""OpenCode picker, source-qualified resume and transcript archive."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from harness_evidence import opencode_store
from harness_evidence.sqlite_store import SQLiteStoreError

from .model import Adapter, Home, Session, SourceError

if TYPE_CHECKING:
    from session_archive.config import SnapshotInput, SnapshotSource

VERSION = "opencode v2.4.3"


def homes(user_home: Path) -> tuple[Home, ...]:
    return (Home("opencode", "opencode", "personal", opencode_store.root(user_home, os.environ)),)


def home_available(home: Home) -> bool:
    try:
        if home.path.is_dir():
            return True
        if not os.path.lexists(home.path):
            return False
    except OSError as error:
        raise SourceError(f"OpenCode data directory {home.path}: {error}") from error
    raise SourceError(f"OpenCode data path is not a directory: {home.path}")


def list_sessions(home: Home, archived: bool) -> tuple[list[Session], dict[str, int]]:
    try:
        stores = opencode_store.discover(home.path)
        present = {path: identity for path, identity in stores.items() if identity is not None}
        rows = opencode_store.sessions(present)
    except SQLiteStoreError as error:
        raise SourceError(f"OpenCode: {error}") from error
    return [
        Session(home, row.id, row.directory, row.time_updated, row.title or "", path,
                excluded="child" if row.parent_id else None, archived=row.time_archived is not None,
                store_identity=present[path])
        for path, sessions in rows.items() for row in sessions
        if archived or row.time_archived is None
    ], {"missing": len(stores) - len(present)}


def notes_segment(notes: dict[str, int]) -> str | None:
    if missing := notes.get("missing"):
        return f"opencode {missing} absent databases"
    return None


def resume_argv(session: Session, flags: list[str]) -> list[str]:
    return ["opencode", "--standalone", *flags, "--session", session.id, session.cwd]


def _probe(executable: Path, args: list[str], env: dict[str, str]) -> str:
    result = subprocess.run([str(executable), *args], env=env, capture_output=True,
                            encoding="utf-8", timeout=2)
    if result.returncode:
        raise SourceError(f"OpenCode resume could not verify {' '.join(args)} (exit {result.returncode})")
    return result.stdout.strip()


def prepare_resume(session: Session, flags: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    if set(flags) - {"--print-logs"}:
        raise SourceError("OpenCode resume only permits --print-logs as an extra flag")
    path = shutil.which("opencode", path=env.get("PATH", os.defpath))
    if path is None:
        raise SourceError("OpenCode executable not found on PATH")
    launch_env = {**env, "OPENCODE_DB": str(session.transcript)}
    try:
        executable = Path(path).resolve(strict=True)
        identity = executable.stat()
        if _probe(executable, ["--version"], launch_env) != VERSION:
            raise SourceError(f"OpenCode resume requires verified {VERSION}")
        if _probe(executable, ["debug", "paths", "db"], launch_env) != str(session.transcript):
            raise SourceError("OpenCode resolved a different database from the selected store")
        rows = opencode_store.sessions({session.transcript: session.store_identity}, session.id)[session.transcript]
        if (len(rows) != 1 or rows[0].parent_id or rows[0].directory != session.cwd
                or (rows[0].time_archived is not None) != session.archived):
            raise SourceError(f"OpenCode session {session.id} changed after listing")
        if rows[0].schema != "session_v2":
            raise SourceError("OpenCode resume requires a migrated v2 session in the selected database")
        if not os.path.samestat(identity, executable.stat()):
            raise SourceError("OpenCode executable changed during resume checks")
    except (OSError, RuntimeError, UnicodeError, subprocess.TimeoutExpired, SQLiteStoreError) as error:
        raise SourceError(f"OpenCode resume could not verify the selected session: {error}") from error
    command = resume_argv(session, flags)
    command[0] = str(executable)
    return command, launch_env


def _discover_snapshots(directory: Path) -> tuple["SnapshotInput", ...] | None:
    from session_archive.config import SnapshotInput

    try:
        stores = opencode_store.discover(directory)
    except SQLiteStoreError as error:
        raise OSError(str(error)) from error
    if not any(identity is not None for identity in stores.values()) and not directory.is_dir():
        return None
    return tuple(SnapshotInput(path, identity, ()) for path, identity in stores.items())


def _stage_snapshot(source: "SnapshotInput", destination: Path) -> None:
    try:
        # Keep any private SQLite recovery copy outside the archive directory.
        with TemporaryDirectory(prefix="hq-opencode-snapshot-") as directory:
            staged = Path(directory) / "session-data.db"
            opencode_store.snapshot(source.path, staged, source.identity)
            with staged.open("rb") as reader, destination.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
    except SQLiteStoreError as error:
        raise OSError(str(error)) from error


def snapshot_sources(user_home: Path) -> tuple["SnapshotSource", ...]:
    from session_archive.config import SnapshotSource

    directory = homes(user_home)[0].path
    return (SnapshotSource("opencode", lambda: _discover_snapshots(directory), _stage_snapshot,
                           mapping_name="databases.json"),)


ADAPTER = Adapter(
    slug="opencode", alias="opencode", colour=None, home_variable=None,
    homes=homes, list_sessions=list_sessions, notes_segment=notes_segment, exclusion_reasons=("child",),
    resume_argv=resume_argv, short_id=lambda sid: sid[-8:], archive_sources=lambda _home: (),
    episode_env="SESSION_LOGS_OPENCODE", episode_root=lambda user_home: homes(user_home)[0].path,
    prepare_resume=prepare_resume, home_available=home_available, snapshot_sources=snapshot_sources,
    supports_archived=True,
)
