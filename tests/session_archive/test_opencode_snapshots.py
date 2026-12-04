"""Only selected OpenCode session data crosses the archive boundary."""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3

from harness_evidence import opencode, sqlite_store
from session_archive import cli
from session_archive.testing import write_config


def test_captures_both_transcript_stores_without_native_credentials(home, archive, manifest, monkeypatch, capsys):
    write_config(home, archive)
    data = home / "xdg/opencode"
    data.mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(data.parent))
    if os.environ.get("HQ_CRUSH_TEST_NAMESPACE") != "1":
        monkeypatch.setattr(sqlite_store, "_worker_command", lambda *_: sqlite_store._python_command())
    for name, session in (("opencode.db", "ses_release"), ("opencode-local.db", "ses_local")):
        with closing(sqlite3.connect(data / name)) as db:
            db.executescript("""
                CREATE TABLE credential (data TEXT);
                INSERT INTO credential VALUES ('excluded-credential-sentinel');
                CREATE TABLE account (access_token TEXT);
                INSERT INTO account VALUES ('excluded-account-sentinel');
                CREATE TABLE session (id, parent_id, directory, title, time_created, time_updated,
                                      time_archived, secret_extension);
                CREATE TABLE message (id, session_id, time_created, data);
                CREATE TABLE part (id, session_id, time_created, data, message_id);
            """)
            db.execute("INSERT INTO session VALUES (?, NULL, ?, NULL, 10, 11, NULL, 'excluded-column-sentinel')",
                       (session, str(home)))
            db.execute("INSERT INTO message VALUES ('msg_a', ?, 10, '{\"role\":\"user\"}')", (session,))
            db.execute("INSERT INTO part VALUES ('prt_a', ?, 10, '{\"type\":\"text\",\"text\":\"hello\"}', 'msg_a')",
                       (session,))
            if name == "opencode.db":
                db.executescript("""
                    CREATE TABLE session_v2 AS SELECT id, parent_id, directory, title, time_created,
                        time_updated, time_archived FROM session;
                    CREATE TABLE session_message (id, session_id, time_created, data, type, seq);
                    INSERT INTO session_message VALUES
                        ('msg_v2', 'ses_release', 11, '{"content":[],"finish":"stop"}', 'assistant', 1);
                    CREATE TABLE session_part
                        (message_id, session_id, ordinal, type, call_id, time_created, time_updated, data);
                    INSERT INTO session_part VALUES
                        ('msg_v2', 'ses_release', 0, 'text', NULL, 11, 11, '{"type":"text","text":"split assistant"}');
                """)
            db.commit()
    original = {p.name: p.read_bytes() for p in data.iterdir()}
    rc = cli.main(["capture"])
    streams = capsys.readouterr()
    assert rc == 0, streams.err
    for name, session in (("opencode.db", "ses_release"), ("opencode-local.db", "ses_local")):
        key = "stores/" + sha256(os.fsencode(data / name)).hexdigest() + ".db"
        version = manifest.latest("opencode", key)
        assert version is not None
        target = archive / Path(version.location)
        assert b"excluded-" not in target.read_bytes()
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("SELECT id FROM session").fetchall() == [(session,)]
            assert db.execute("SELECT json_extract(data, '$.text') FROM part").fetchall() == [("hello",)]
            tables = {table for table, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            expected = {"message", "part", "session"}
            if name == "opencode.db":
                expected.update(("session_message", "session_part", "session_v2"))
                decoded, = opencode.decode_sessions(target)
                assert [e.text for e in decoded.events if e.kind == "assistant"] == ["split assistant"]
            assert tables == expected
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert {p.name: p.read_bytes() for p in data.iterdir()} == original
    assert cli.main(["capture"]) == 0
    assert len([row for row in manifest.all_versions() if row.source == "opencode"]) == 3
