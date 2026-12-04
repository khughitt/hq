"""Native OpenCode SQLite queries and the allowlisted transcript snapshot."""
from contextlib import closing
import sqlite3

from .sqlite_store import SQLiteStoreError

SESSION_COLUMNS = (
    ("id", "TEXT"), ("parent_id", "TEXT"), ("directory", "TEXT"), ("title", "TEXT"),
    ("time_created", "INTEGER"), ("time_updated", "INTEGER"), ("time_archived", "INTEGER"),
)
MESSAGE_COLUMNS = (
    ("id", "TEXT"), ("session_id", "TEXT"), ("time_created", "INTEGER"), ("data", "TEXT"),
)
TRANSCRIPT_COLUMNS = {
    "session": SESSION_COLUMNS,
    "session_v2": SESSION_COLUMNS,
    "message": MESSAGE_COLUMNS,
    "part": (*MESSAGE_COLUMNS, ("message_id", "TEXT")),
    "session_message": (*MESSAGE_COLUMNS, ("type", "TEXT"), ("seq", "INTEGER")),
    "session_part": (("message_id", "TEXT"), ("session_id", "TEXT"), ("ordinal", "INTEGER"),
                     ("type", "TEXT"), ("data", "TEXT")),
}


def _columns(table):
    return ", ".join(column for column, _ in TRANSCRIPT_COLUMNS[table])


def _tables(conn):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if "session" not in tables and "session_v2" not in tables:
        raise SQLiteStoreError("format", "OpenCode database has no supported session table")
    return tables


def _sessions(conn, tables, session_id):
    result = []
    selected = set()
    for table in ("session_v2", "session"):
        if table not in tables:
            continue
        sql = f"SELECT {_columns(table)} FROM {table}"
        rows = conn.execute(sql + " ORDER BY id") if session_id is None else conn.execute(
            sql + " WHERE id = ?", (session_id,)
        )
        for row in rows:
            if row["id"] not in selected:
                result.append({**dict(row), "schema": table})
                selected.add(row["id"])
    return result


def _transcript(conn, session, tables):
    parameters = (session["id"],)
    if session["schema"] == "session_v2":
        messages = [dict(row) for row in conn.execute(
            "SELECT id, type, time_created, data FROM session_message WHERE session_id = ? ORDER BY seq, id",
            parameters,
        )]
        if "session_part" in tables:
            parts = {}
            for row in conn.execute(
                """SELECT message_id, type, data FROM session_part WHERE session_id = ?
                   ORDER BY message_id, ordinal""",
                parameters,
            ):
                parts.setdefault(row["message_id"], []).append(dict(row))
            for row in messages:
                if row["type"] == "assistant" and row["id"] in parts:
                    row["parts"] = parts[row["id"]]
        return messages
    messages = [dict(row) for row in conn.execute(
        "SELECT id, time_created, data FROM message WHERE session_id = ? ORDER BY id", parameters,
    )]
    parts = {}
    for row in conn.execute(
        "SELECT id, message_id, time_created, data FROM part WHERE session_id = ? ORDER BY id", parameters,
    ):
        parts.setdefault(row["message_id"], []).append(dict(row))
    return [{**row, "parts": parts.get(row["id"], [])} for row in messages]


def _snapshot(conn, tables):
    required = set()
    if "session" in tables:
        required.update(("message", "part"))
    if "session_v2" in tables:
        required.add("session_message")
    if missing := required - tables:
        raise SQLiteStoreError("format", f"OpenCode transcript tables missing: {', '.join(sorted(missing))}")
    # Build from empty pages. Dropping tables from a native backup would retain their bytes.
    with closing(sqlite3.connect("snapshot.db")) as dest, dest:
        for table, columns in TRANSCRIPT_COLUMNS.items():
            if table not in tables:
                continue
            declaration = ", ".join(f"{name} {kind}" for name, kind in columns)
            placeholders = ", ".join("?" for _ in columns)
            dest.execute(f"CREATE TABLE {table} ({declaration})")
            order = "message_id, ordinal" if table == "session_part" else "id"
            rows = conn.execute(f"SELECT {_columns(table)} FROM {table} ORDER BY {order}")
            dest.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
        if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SQLiteStoreError("format", "OpenCode transcript snapshot integrity check failed")


def read(conn, operation: str, session_id: str | None):
    tables = _tables(conn)
    if operation == "backup":
        _snapshot(conn, tables)
        return None
    sessions = _sessions(conn, tables, session_id)
    if operation == "sessions":
        return sessions
    return [{"session": row, "messages": _transcript(conn, row, tables)} for row in sessions]
