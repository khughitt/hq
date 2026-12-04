"""Native schema queries for a protected Crush read."""
from .sqlite_store import SQLiteStoreError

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


def read(conn, operation: str, session_id: str | None):
    if operation in ("backup", "transcripts"):
        for table in ("sessions", "messages"):
            if not conn.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'",
                                (table,)).fetchone():
                raise SQLiteStoreError("format", f"Missing Crush schema table {table}")
        _message_rows(conn, "")
    rows = _session_rows(conn, "" if operation == "backup" else session_id)
    if operation == "backup":
        return None
    if operation == "sessions":
        return rows
    return [{"session": row, "messages": _message_rows(conn, row["id"])} for row in rows]
