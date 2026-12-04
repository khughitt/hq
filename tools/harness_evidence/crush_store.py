"""Locate native Crush stores and broker write-protected reads."""
from collections.abc import Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat

from .sqlite_store import SQLiteStoreError, directory, run

__all__ = [
    "CrushSession", "CrushStore", "CrushTranscript", "Discovery",
    "Registration", "backup", "discover", "read_sessions", "registry_dir", "sessions",
]

@dataclass(frozen=True)
class Registration:
    workspace: Path
    data_dir: Path


@dataclass(frozen=True)
class CrushStore:
    database: Path
    registrations: tuple[Registration, ...]
    cwd: Path | None
    identity: tuple[int, int] | None


@dataclass(frozen=True)
class Discovery:
    present: bool
    stores: tuple[CrushStore, ...]


@dataclass(frozen=True)
class CrushSession:
    id: str
    parent_session_id: str | None
    title: str
    message_count: int
    created_at: int
    updated_at: int
    channel: str | None


@dataclass(frozen=True)
class CrushTranscript:
    session: CrushSession
    messages: tuple[dict, ...]


def registry_dir(user_home: Path, env: Mapping[str, str]) -> Path:
    if root := env.get("CRUSH_GLOBAL_DATA"):
        return Path(root).absolute()
    root = Path(env.get("XDG_DATA_HOME") or user_home / ".local/share")
    return (root / "crush").absolute()


def _path(value) -> Path:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("expected a nonempty path")
    return Path(value)


def _cwd(registrations: tuple[Registration, ...], database: Path) -> Path | None:
    homes = {r.workspace.resolve() for r in registrations}
    defaults = {home for home in homes if home / ".crush" == database.parent}
    choices = defaults or homes
    return next(iter(choices)) if len(choices) == 1 else None


def discover(registry: Path) -> Discovery:
    try:
        present, record = _read_registry(registry)
        if not present:
            return Discovery(False, ())
        groups: dict[Path, set[Registration]] = {}
        entries = record.get("projects") if isinstance(record, dict) else None
        if not isinstance(entries, list):
            raise ValueError("expected a projects array")
        for row in entries:
            if not isinstance(row, dict):
                raise ValueError("expected a project object")
            workspace = _path(row.get("path"))
            if not workspace.is_absolute():
                raise ValueError("project workspace must be absolute")
            data_dir = workspace / _path(row.get("data_dir"))
            database = (data_dir / "crush.db").resolve()
            groups.setdefault(database, set()).add(Registration(workspace, data_dir))
        stores = []
        for database, registrations in sorted(groups.items()):
            values = tuple(sorted(registrations, key=lambda r: (r.workspace, r.data_dir)))
            try:
                info = database.lstat()
            except FileNotFoundError:
                identity = None
            else:
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f"{database}: expected a regular database file")
                identity = (info.st_dev, info.st_ino)
            stores.append(CrushStore(database, values, _cwd(values, database), identity))
        return Discovery(True, tuple(stores))
    except (OSError, RuntimeError, ValueError) as error:
        raise SQLiteStoreError("registry", f"{registry}: {error}") from error


def _read_registry(registry: Path) -> tuple[bool, object]:
    canonical = registry.resolve()
    try:
        with directory(canonical.parent) as parent:
            fd = os.open(canonical.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        return False, None
    with os.fdopen(fd, encoding="utf-8") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("expected a regular registry file")
        record = json.load(handle)
        after = registry.stat()
        if (not os.path.samestat(before, after)
                or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise ValueError("registry changed while reading")
    return True, record


def sessions(databases: tuple[Path, ...], *, session_id: str | None = None,
             identities: Mapping[Path, tuple[int, int]] | None = None) -> dict[Path, tuple[CrushSession, ...]]:
    if not databases:
        return {}
    if session_id is not None and len(databases) != 1:
        raise ValueError("session lookup requires one Crush database")
    reply = run("crush", "sessions", databases, session_id, identities=identities)
    return {db: tuple(CrushSession(**row) for row in reply[str(db)]) for db in databases}


def read_sessions(database: Path, session_id: str | None = None, *,
                  identity: tuple[int, int] | None = None) -> tuple[CrushTranscript, ...]:
    admitted = {database: identity} if identity is not None else None
    rows = run("crush", "transcripts", (database,), session_id, identities=admitted)[str(database)]
    return tuple(CrushTranscript(CrushSession(**row["session"]), tuple(row["messages"])) for row in rows)


def backup(database: Path, destination: Path, *, identity: tuple[int, int] | None = None) -> None:
    if os.path.lexists(destination):
        raise SQLiteStoreError("destination", f"Crush snapshot destination already exists: {destination}")
    run("crush", "backup", (database,), destination=destination, identities={database: identity} if identity else None)
