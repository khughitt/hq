"""Picker metadata and source-qualified, in-process Crush launch."""
from contextlib import closing
import errno
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
from typing import TYPE_CHECKING

from harness_evidence import crush_store, sqlite_store
from hq_cli import color

from .model import Adapter, Home, Session, SourceError

if TYPE_CHECKING:
    from session_archive.config import SnapshotInput, SnapshotSource

VERSION = "crush version v0.104.0"
FLAGS = frozenset({"--debug", "-d"})


def homes(user_home: Path) -> tuple[Home, ...]:
    return (Home("crush", "crush", "personal", crush_store.registry_dir(user_home, os.environ)),)


def home_available(home: Home) -> bool:
    try:
        mode = home.path.stat().st_mode
    except FileNotFoundError:
        return False
    except OSError as error:
        raise SourceError(f"Crush registry directory {home.path}: {error}") from error
    if not stat.S_ISDIR(mode):
        raise SourceError(f"Crush registry path is not a directory: {home.path}")
    return True


def discover(root: Path) -> crush_store.Discovery:
    return crush_store.discover(root / "projects.json")


def list_sessions(home: Home, _archived: bool) -> tuple[list[Session], dict[str, int]]:
    try:
        registry = discover(home.path)
        if not registry.present:
            return [], {"registry_absent": 1}
        present = {store.database: store for store in registry.stores if store.identity is not None}
        identities = {db: store.identity for db, store in present.items() if store.identity is not None}
        rows = crush_store.sessions(tuple(present), identities=identities)
    except sqlite_store.SQLiteStoreError as error:
        raise SourceError(f"Crush: {error}") from error
    sessions = []
    for db, records in rows.items():
        store = present[db]
        cwd = str(store.cwd) if store.cwd is not None else None
        for record in records:
            excluded = None
            if record.parent_session_id:
                excluded = "child"
            elif cwd is None:
                excluded = "ambiguous workspace"
            sessions.append(Session(
                home, record.id, cwd, record.updated_at * 1000, record.title or "", db,
                excluded=excluded, store_identity=store.identity,
            ))
    return sessions, {"missing": len(registry.stores) - len(present)}


def notes_segment(notes: dict[str, int]) -> str | None:
    if notes.get("registry_absent"):
        return "crush registry absent"
    if missing := notes.get("missing"):
        return f"crush {missing} missing databases"
    return None


def resume_argv(session: Session, flags: list[str]) -> list[str]:
    return ["crush", *flags, "--cwd", session.cwd, "--data-dir", str(session.transcript.parent),
            "--session", session.id]


def _require_database(session: Session) -> None:
    db = session.transcript
    info = db.lstat()
    if (db.resolve() != db or not stat.S_ISREG(info.st_mode) or
            (info.st_dev, info.st_ino) != session.store_identity):
        raise SourceError(f"Crush database replaced: {db}")


def prepare_resume(session: Session, flags: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    for flag in flags:
        if flag not in FLAGS:
            raise SourceError(f"Crush resume flag is not permitted: {flag!r}")
    if session.transcript.name != "crush.db":
        raise SourceError(f"Crush resume requires the selected database to be named crush.db: {session.transcript}")
    path = shutil.which("crush", path=env.get("PATH", os.defpath))
    if path is None:
        raise SourceError("Crush executable not found on PATH")
    launch_env = {**env, "CRUSH_CLIENT_SERVER": "false"}
    try:
        executable = Path(path).resolve(strict=True)
        identity = executable.stat()
        probe = subprocess.run([str(executable), "--version"], env=launch_env, capture_output=True,
                               text=True, encoding="utf-8", timeout=2)
        if probe.returncode or probe.stdout.strip() != VERSION:
            raise SourceError(f"Crush resume requires verified {VERSION}")
        _require_database(session)
        rows = crush_store.sessions((session.transcript,), session_id=session.id,
                                    identities={session.transcript: session.store_identity})[session.transcript]
        _require_database(session)
        if len(rows) != 1 or rows[0].parent_session_id:
            raise SourceError(f"Crush session {session.id} is no longer an available root session")
        if not os.path.samestat(identity, executable.stat()):
            raise SourceError("Crush executable changed during resume checks")
    except (OSError, RuntimeError, UnicodeError, subprocess.TimeoutExpired, sqlite_store.SQLiteStoreError) as error:
        raise SourceError(f"Crush resume could not verify version or selected database: {error}") from error
    command = resume_argv(session, flags)
    command[0] = str(executable)
    return command, launch_env


def _registered_route(path: Path, canonical: Path) -> tuple[tuple[tuple[str, str], ...], str | None]:
    """Record the surviving link hops, including links into an absent directory."""
    pending = list(reversed(path.parts[1:]))
    directory = Path("/")
    links = []
    missing = None
    while pending:
        component = pending.pop()
        if component == "..":
            directory = directory.parent
            continue
        candidate = directory / component
        try:
            target = os.readlink(candidate)
        except OSError as error:
            if error.errno == errno.ENOENT and missing is None:
                missing = str(candidate)
            elif error.errno not in (errno.EINVAL, errno.ENOENT):
                raise
            directory = candidate
            continue
        links.append((str(candidate), target))
        if len(links) > 40:
            raise OSError(f"too many links in Crush registration: {path}")
        link_path = Path(target)
        if link_path.is_absolute():
            directory = Path("/")
            pending.extend(reversed(link_path.parts[1:]))
        else:
            pending.extend(reversed(link_path.parts))
    if directory != canonical:
        raise OSError(f"Crush registration changed during discovery: {path}")
    return tuple(links), missing


def _discover_snapshots(registry: Path) -> tuple["SnapshotInput", ...] | None:
    from session_archive.config import SnapshotInput, SnapshotRegistration

    try:
        result = crush_store.discover(registry)
    except sqlite_store.SQLiteStoreError as error:
        raise OSError(str(error)) from error
    if not result.present:
        return None
    return tuple(
        SnapshotInput(store.database, store.identity, tuple(
            SnapshotRegistration(row.workspace, row.data_dir,
                                 *_registered_route(row.data_dir / "crush.db", store.database))
            for row in store.registrations
        ))
        for store in result.stores
    )


def _stage_snapshot(source: "SnapshotInput", destination: Path) -> None:
    try:
        crush_store.backup(source.path, destination, identity=source.identity)
        uri = destination.as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise OSError(f"invalid staged SQLite snapshot of {source.path}")
    except (sqlite_store.SQLiteStoreError, sqlite3.Error) as error:
        raise OSError(str(error)) from error


def snapshot_sources(user_home: Path) -> tuple["SnapshotSource", ...]:
    from session_archive.config import SnapshotSource

    registry = homes(user_home)[0].path / "projects.json"
    return (SnapshotSource("crush", lambda: _discover_snapshots(registry), _stage_snapshot),)


ADAPTER = Adapter(
    slug="crush", alias="crush", colour=color.harness_colour("crush"), home_variable=None,
    homes=homes, list_sessions=list_sessions, notes_segment=notes_segment,
    exclusion_reasons=("child", "ambiguous workspace"), resume_argv=resume_argv,
    short_id=lambda sid: sid.replace("-", "")[-8:], archive_sources=lambda _home: (),
    episode_env="SESSION_LOGS_CRUSH", episode_root=lambda user_home: homes(user_home)[0].path,
    prepare_resume=prepare_resume, home_available=home_available, snapshot_sources=snapshot_sources,
)
