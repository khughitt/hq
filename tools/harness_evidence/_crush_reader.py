"""SQLite operations executed inside HQ's read-only Crush worker."""
from contextlib import ExitStack, closing
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import time

from .crush_store import CrushStoreError, JOURNALS, _members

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
            raise CrushStoreError("changed", f"Crush read lease broke: {db}")
        if time.monotonic() >= deadline:
            raise CrushStoreError("busy", f"Crush cold copy timed out: {db}")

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
                    raise CrushStoreError("changed", f"Crush store member replaced: {path}")
                try:
                    _lease(handle)
                except OSError as error:
                    raise CrushStoreError("busy", f"Cannot take Crush read lease for {path}: {error}") from error
                handles[suffix] = handle
            if _members(db) != members:
                raise CrushStoreError("changed", f"Crush store changed before staging: {db}")
            for suffix, handle in handles.items():
                checkpoint()
                with copy.with_name(copy.name + suffix).open("xb") as out:
                    while chunk := handle.read(1 << 20):
                        checkpoint()
                        out.write(chunk)
            if (_members(db) != members or
                    any(fcntl.fcntl(f, fcntl.F_GETLEASE) != fcntl.F_RDLCK for f in handles.values())):
                raise CrushStoreError("changed", f"Crush store changed during staging: {db}")
            checkpoint()
    finally:
        signal.signal(signal.SIGIO, old)


def _session_rows(conn, session_id):
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}
    channel = "channel" if "channel" in columns else "NULL AS channel"
    sql = f"""SELECT id, parent_session_id, title, message_count, created_at, updated_at, {channel}
              FROM sessions"""
    if session_id is not None:
        return [dict(row) for row in conn.execute(sql + " WHERE id = ?", (session_id,))]
    return [dict(row) for row in conn.execute(sql + " ORDER BY id")]


def _message_rows(conn, session_id):
    return [dict(row) for row in conn.execute(
        """SELECT id, role, parts, is_summary_message, created_at
           FROM messages WHERE session_id = ? ORDER BY created_at, rowid""", (session_id,)
    )]


def _check_backup(deadline: float, status: int, remaining: int, total: int) -> None:
    if time.monotonic() >= deadline:
        raise CrushStoreError("busy", "Crush SQLite backup timed out")


def _backup(conn) -> None:
    deadline = time.monotonic() + BACKUP_TIMEOUT
    with closing(sqlite3.connect("snapshot.db")) as dest:
        conn.backup(dest, pages=64, sleep=0.05,
                    progress=lambda status, remaining, total: _check_backup(deadline, status, remaining, total))
        dest.execute("PRAGMA journal_mode=DELETE").fetchone()
        if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise CrushStoreError("format", "Crush snapshot integrity check failed")


def _read(db: Path, members: dict, view: Path | None, operation: str, session_id: str | None):
    if _members(db) != members or (view is not None and _members(view) != members):
        raise CrushStoreError("changed", f"Crush store changed before opening: {db}")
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
            if operation in ("backup", "transcripts"):
                for table in ("sessions", "messages"):
                    if not conn.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'",
                                        (table,)).fetchone():
                        raise CrushStoreError("format", f"Missing Crush schema table {table}: {db}")
                _message_rows(conn, "")
            if operation == "backup":
                _session_rows(conn, "")
                _backup(conn)
                payload = None
            else:
                rows = _session_rows(conn, session_id)
                payload = (rows if operation == "sessions" else
                           [{"session": row, "messages": _message_rows(conn, row["id"])} for row in rows])
        if _members(db) != members:
            raise CrushStoreError("changed", f"Crush store replaced or sidecars changed during read: {db}")
        return payload
    finally:
        if not hot:
            for suffix in ("", *JOURNALS):
                image.with_name(image.name + suffix).unlink(missing_ok=True)


def entry() -> None:
    request = json.load(sys.stdin)
    operation = request["operation"]
    if operation not in ("sessions", "transcripts", "backup"):
        raise ValueError(f"unsupported Crush SQLite operation: {operation}")
    info = Path.cwd().stat()
    if [info.st_dev, info.st_ino] != request["scratch_identity"]:
        raise ValueError("Crush SQLite scratch redirected")
    result = {}
    for source in request["databases"]:
        value = source["path"]
        try:
            members = {suffix: tuple(identity) for suffix, identity in source["members"].items()}
            view = Path.cwd() / source["view"] if source["view"] is not None else None
            result[value] = _read(Path(value), members, view, operation, request["session_id"])
        except CrushStoreError as error:
            result = {"error": error.reason, "detail": str(error)}
            break
        except (OSError, RuntimeError, sqlite3.Error) as error:
            sqlite_code = getattr(error, "sqlite_errorcode", 0) & 255
            busy = sqlite_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            result = {"error": "busy" if busy else "read", "detail": f"{value}: {error}"}
            break
    print(json.dumps(result, ensure_ascii=True))
