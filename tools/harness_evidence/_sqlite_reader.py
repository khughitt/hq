"""SQLite operations executed inside HQ's read-only SQLite worker."""
from contextlib import ExitStack, closing
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import time

from . import _crush_reader, _opencode_reader
from .sqlite_store import JOURNALS, SQLiteStoreError, _members

COLD_TIMEOUT = 4
BACKUP_TIMEOUT = 8


def _lease(handle) -> None:
    fcntl.fcntl(handle, fcntl.F_SETOWN, os.getpid())
    fcntl.fcntl(handle, fcntl.F_SETLEASE, fcntl.F_RDLCK)


def _leased_copy(db: Path, copy: Path, members: dict[str, tuple[int, int]]) -> None:
    broken = False

    def interrupted(_signal, _frame):
        nonlocal broken
        broken = True

    def checkpoint():
        if broken:
            raise SQLiteStoreError("changed", f"SQLite read lease broke: {db}")
        if time.monotonic() >= deadline:
            raise SQLiteStoreError("busy", f"SQLite cold copy timed out: {db}")

    deadline = time.monotonic() + COLD_TIMEOUT
    old = signal.signal(signal.SIGIO, interrupted)
    try:
        with ExitStack() as stack:
            handles = {}
            for suffix, identity in members.items():
                if suffix == "-shm":
                    continue
                path = db.with_name(db.name + suffix)
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                handle = stack.enter_context(os.fdopen(fd, "rb"))
                info = os.fstat(handle.fileno())
                if (info.st_dev, info.st_ino) != identity:
                    raise SQLiteStoreError("changed", f"SQLite store member replaced: {path}")
                try:
                    _lease(handle)
                except OSError as error:
                    raise SQLiteStoreError("busy", f"Cannot take SQLite read lease for {path}: {error}") from error
                handles[suffix] = handle
            if _members(db) != members:
                raise SQLiteStoreError("changed", f"SQLite store changed before staging: {db}")
            for suffix, handle in handles.items():
                checkpoint()
                with copy.with_name(copy.name + suffix).open("xb") as out:
                    while chunk := handle.read(1 << 20):
                        checkpoint()
                        out.write(chunk)
            if (_members(db) != members or
                    any(fcntl.fcntl(f, fcntl.F_GETLEASE) != fcntl.F_RDLCK for f in handles.values())):
                raise SQLiteStoreError("changed", f"SQLite store changed during staging: {db}")
            checkpoint()
    finally:
        signal.signal(signal.SIGIO, old)


def _check_backup(deadline: float, status: int, remaining: int, total: int) -> None:
    if time.monotonic() >= deadline:
        raise SQLiteStoreError("busy", "SQLite backup timed out")


def _backup(conn) -> None:
    deadline = time.monotonic() + BACKUP_TIMEOUT
    with closing(sqlite3.connect("snapshot.db")) as dest:
        conn.backup(dest, pages=64, sleep=0.05,
                    progress=lambda status, remaining, total: _check_backup(deadline, status, remaining, total))
        dest.execute("PRAGMA journal_mode=DELETE").fetchone()
        if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SQLiteStoreError("format", "SQLite snapshot integrity check failed")


def _read(db: Path, members: dict, view: Path | None, operation: str, session_id: str | None, reader):
    if _members(db) != members or (view is not None and _members(view) != members):
        raise SQLiteStoreError("changed", f"SQLite store changed before opening: {db}")
    hot = view is not None
    image = view if hot else Path.cwd() / "leased.db"
    try:
        if not hot:
            _leased_copy(db, image, members)
        # Recovery can change bytes only in the private copy.
        uri = image.as_uri() + ("?mode=ro" if hot else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as conn:
            if not hot:
                conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            payload = reader.read(conn, operation, session_id)
            if operation == "backup" and reader is _crush_reader:
                _backup(conn)
        if _members(db) != members:
            raise SQLiteStoreError("changed", f"SQLite store replaced or sidecars changed during read: {db}")
        return payload
    finally:
        if not hot:
            for suffix in ("", *JOURNALS):
                image.with_name(image.name + suffix).unlink(missing_ok=True)


def entry() -> None:
    request = json.load(sys.stdin)
    operation = request["operation"]
    readers = {"crush": _crush_reader, "opencode": _opencode_reader}
    reader = readers[request["harness"]]
    if operation not in ("sessions", "transcripts", "backup"):
        raise ValueError(f"unsupported SQLite operation: {operation}")
    info = Path.cwd().stat()
    if [info.st_dev, info.st_ino] != request["scratch_identity"]:
        raise ValueError("SQLite scratch redirected")
    result = {}
    for source in request["databases"]:
        value = source["path"]
        try:
            members = {suffix: tuple(identity) for suffix, identity in source["members"].items()}
            view = Path.cwd() / source["view"] if source["view"] is not None else None
            result[value] = _read(Path(value), members, view, operation, request["session_id"], reader)
        except SQLiteStoreError as error:
            result = {"error": error.reason, "detail": f"{value}: {error}"}
            break
        except (OSError, RuntimeError, sqlite3.Error) as error:
            sqlite_code = getattr(error, "sqlite_errorcode", 0) & 255
            busy = sqlite_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            result = {"error": "busy" if busy else "read", "detail": f"{value}: {error}"}
            break
    print(json.dumps(result, ensure_ascii=True))
