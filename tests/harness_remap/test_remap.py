import contextlib
import hashlib
import io
import json
import pathlib
import shutil
import sqlite3
import tempfile
import unittest

from harness_remap import _run as remap
from hq_cli import cli


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.base = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

OLD_URL = "git@github.com:old/science.git"
NEW_URL = "git@github.com:new/science.git"


def claude_line(cwd, i=0):
    return json.dumps({"type": "user", "timestamp": f"2026-09-0{i + 1}T00:00:00Z", "cwd": cwd, "message": {"role": "user", "content": f"turn {i}"}})


def claude_wire_line(cwd, ingest):
    """An assistant record in current Claude Code's key order: the message and the per-tool
    ingest context come before the top-level cwd, so a nested cwd is the first textual match."""
    return json.dumps({"parentUuid": "p", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1"}]},
                       "wireIngestContext": {f"toolu_{i}": {"cwd": c} for i, c in enumerate(ingest, 1)},
                       "type": "assistant", "cwd": cwd, "sessionId": "s"})


def rollout(path, cwd, url=None, turns=2):
    git = {"git": {"repository_url": url}} if url else {}
    meta = {"timestamp": "2026-07-01T00:00:00Z", "type": "session_meta", "payload": {"id": path.stem, "cwd": cwd, **git}}
    lines = [json.dumps(meta)]
    for i in range(turns):
        lines.append(json.dumps({"type": "turn_context", "payload": {"cwd": cwd, "workspace_roots": [cwd], "turn": i}}))
        lines.append(json.dumps({"type": "response_item", "payload": {"text": f"<cwd>{cwd}</cwd> unchanged content"}}))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def snapshot(root):
    """Every file and directory under root with a digest: bytes for ordinary files, the
    logical state for databases (whose WAL side files come and go), "dir" for directories."""
    out = {}
    for p in sorted(pathlib.Path(root).rglob("*")):
        if p.name.endswith(("-journal", "-wal", "-shm")):
            continue
        if p.is_dir():
            out[str(p.relative_to(root))] = "dir"
        elif p.suffix in (".sqlite", ".db"):
            out[str(p.relative_to(root))] = remap.digest_database(p)
        else:
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class Fixture(Sandbox):
    """A home with every store, an old tree already moved to its new place, and a
    mapping with a plain entry, a discriminated entry, and an archived entry."""

    def setUp(self):
        super().setUp()
        self.home = self.base / "home"
        self.tree = self.base / "d"
        self.old = str(self.tree / "old")
        self.new = str(self.tree / "proto" / "old")
        self.sci_old = str(self.tree / "science")  # the discriminated path, still occupied
        self.sci_new = str(self.tree / "proto" / "science")
        self.guide = str(self.tree / "guide")
        self.stores = remap.stores(self.home)
        # The moved tree, with a nested project, a worktree, and a skipped directory.
        for rel in ("", "sub/nested", ".worktrees/wt", ".git/objects", "node_modules/x"):
            (pathlib.Path(self.new) / rel).mkdir(parents=True, exist_ok=True)
        pathlib.Path(self.sci_old).mkdir(parents=True)
        pathlib.Path(self.sci_new).mkdir(parents=True)
        # Claude project directories.
        projects = self.stores["claude_projects"]
        self.dir(projects / remap.encode(self.old), transcripts=[self.old], memory=["a.md"])
        (projects / remap.encode(self.old) / "memory" / "empty").mkdir()  # an empty directory must survive apply + restore
        self.dir(projects / remap.encode(self.old + "/sub/nested"), transcripts=[self.old + "/sub/nested"])
        self.dir(projects / remap.encode(self.old + "/.worktrees/wt"), transcripts=[self.old + "/.worktrees/wt"])
        self.dir(projects / remap.encode(self.old + "/gone"), memory=["historic.md"])  # explained only by history
        self.dir(projects / remap.encode(self.new), memory=["b.md"])  # a populated destination
        self.dir(projects / remap.encode(self.old + "-v2"), transcripts=[self.old + "-v2"])  # unexplained, stays
        self.dir(projects / remap.encode(self.sci_old), transcripts=[self.sci_old])  # the new science, stays
        self.dir(projects / remap.encode(self.guide), memory=["guide.md"])
        # history.jsonl: a plain entry, a nested path, a historic path, science before and after the cutoff.
        history = self.stores["claude_history"]
        history.write_text("".join(json.dumps(r) + "\n" for r in [
            {"display": "a", "project": self.old, "timestamp": 1700000000000},
            {"display": "b", "project": self.old + "/gone", "timestamp": 1700000000000},
            {"display": "c", "project": self.sci_old, "timestamp": 1700000000000},  # 2023: before
            {"display": "d", "project": self.sci_old, "timestamp": 1790000000000},  # 2026-09: after
            {"display": "e", "project": self.old + "-v2", "timestamp": 1700000000000},
        ]))
        # ~/.claude.json
        self.stores["claude_json"].write_text(json.dumps({"numStartups": 1, "projects": {
            self.old: {"allowedTools": [], "disabledMcpServers": ["x"]},
            self.old + "/sub/nested": {"allowedTools": ["Bash"]},
            self.guide: {"allowedTools": []},
            self.sci_old: {"allowedTools": ["Read"]},
            self.old + "-v2": {"allowedTools": []},
        }, "githubRepoPaths": {}}, indent=2) + "\n")
        # Codex rollouts and threads.
        sessions = self.stores["codex_sessions"] / "2026" / "07" / "01"
        rollout(sessions / "r-plain.jsonl", self.old)
        rollout(sessions / "r-nested.jsonl", self.old + "/sub/nested")
        rollout(sessions / "r-sci-old.jsonl", self.sci_old, OLD_URL)
        rollout(sessions / "r-sci-new.jsonl", self.sci_old, NEW_URL)
        rollout(sessions / "r-sci-nourl.jsonl", self.sci_old)
        rollout(sessions / "r-v2.jsonl", self.old + "-v2")
        rollout(self.stores["codex_archived"] / "r-archived.jsonl", self.old)
        self.torn = sessions / "r-torn.jsonl"  # a known torn line naming an old path, tolerated by the mapping
        rollout(self.torn, self.old)
        self.torn_line = '{"type":"response_item","payload":{"input":"workdir: ' + self.old + '/x'
        self.torn.write_text(self.torn.read_text() + self.torn_line + "\n")
        con = sqlite3.connect(self.stores["codex_db"])
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, cwd TEXT NOT NULL, title TEXT NOT NULL DEFAULT '')")
        con.execute("CREATE TABLE other (id INTEGER PRIMARY KEY, note TEXT)")
        for name, cwd in (("r-plain", self.old), ("r-nested", self.old + "/sub/nested"), ("r-sci-old", self.sci_old),
                          ("r-sci-new", self.sci_old), ("r-sci-nourl", self.sci_old), ("r-v2", self.old + "-v2")):
            con.execute("INSERT INTO threads VALUES (?, ?, ?, ?)", (name, str(sessions / f"{name}.jsonl"), cwd, name))
        con.execute("INSERT INTO threads VALUES ('r-archived', ?, ?, '')", (str(self.stores["codex_archived"] / "r-archived.jsonl"), self.old))
        con.execute("INSERT INTO threads VALUES ('r-missing', ?, ?, '')", (str(sessions / "r-missing.jsonl"), self.sci_old))
        con.commit()
        con.close()
        # opencode
        self.stores["opencode_db"].parent.mkdir(parents=True)
        con = sqlite3.connect(self.stores["opencode_db"])
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE project (id TEXT PRIMARY KEY, worktree TEXT NOT NULL)")
        con.execute("CREATE TABLE session (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, directory TEXT NOT NULL)")
        con.execute("INSERT INTO project VALUES ('p1', ?)", (self.old,))
        con.execute("INSERT INTO project VALUES ('p2', ?)", (self.old + "-v2",))
        con.execute("INSERT INTO session VALUES ('s1', 'p1', ?)", (self.old,))
        con.execute("INSERT INTO session VALUES ('s2', 'p1', ?)", (self.old + "/sub",))
        con.execute("INSERT INTO session VALUES ('s3', 'p2', ?)", (self.old + "-v2",))
        con.commit()
        con.close()
        self.backups = self.base / "backups"
        self.mapping_path = self.base / "mapping.toml"
        self.mapping_path.write_text(f'''
backup_dir = "{self.backups}"

[[entry]]
old = "{self.old}"
new = "{self.new}"

[[entry]]
old = "{self.sci_old}"
new = "{self.sci_new}"
repository_url = "{OLD_URL}"
before = "2026-08-04"

[[entry]]
old = "{self.guide}"
new = "{self.new}"
claude_json = "archive"

[[tolerate]]
path = "{self.torn}"
line = 6
sha256 = "{hashlib.sha256(self.torn_line.encode()).hexdigest()[:16]}"
''')
        self.before = snapshot(self.home)

    def dir(self, path, transcripts=(), memory=()):
        path.mkdir(parents=True, exist_ok=True)
        for i, cwd in enumerate(transcripts):
            (path / f"t{i}.jsonl").write_text("\n".join(claude_line(cwd, j) for j in range(3)) + "\n")
        for name in memory:
            (path / "memory").mkdir(exist_ok=True)
            (path / "memory" / name).write_text(name)

    def remap(self, mode="dry", budget=None):
        run = remap.Run(remap.Mapping(self.mapping_path), self.home, mode, budget=budget)
        remap.apply(run)
        return run

    def verify(self):
        run = remap.Run(remap.Mapping(self.mapping_path), self.home, "verify")
        remap.verify(run)
        return run

    def read_jsonl(self, path):
        return [json.loads(l) for l in pathlib.Path(path).read_text().splitlines() if l.strip()]

    def threads(self):
        con = sqlite3.connect(self.stores["codex_db"])
        rows = dict(con.execute("SELECT id, cwd FROM threads").fetchall())
        con.close()
        return rows

    def projects(self):
        return json.loads(self.stores["claude_json"].read_text())["projects"]


class MatchingTests(Sandbox):
    def test_boundary(self):
        e = remap.Entry({"old": "/d/science", "new": "/d/proto/science"})
        self.assertEqual(e.match("/d/science"), "")
        self.assertEqual(e.match("/d/science/x/y"), "x/y")
        self.assertIsNone(e.match("/d/science-commons"))
        self.assertIsNone(e.match("/d/science-web/x"))
        self.assertIsNone(e.match(None))
        self.assertEqual(e.target("x/y"), "/d/proto/science/x/y")
        self.assertEqual(e.target(""), "/d/proto/science")

    def test_encode(self):
        self.assertEqual(remap.encode("/data/sync/atoms/.worktrees/a8"), "-data-sync-atoms--worktrees-a8")
        self.assertEqual(remap.encode("/data/sync/proto/science"), remap.encode("/data/sync/proto-science"))

    def test_replace_scalar_keeps_the_rest(self):
        raw = '{"cwd":"/d/old","note":"/d/old","payload":{"cwd":"/d/old"}}'
        self.assertEqual(remap.replace_scalar(raw, "cwd", "/d/old", "/d/new"),
                         '{"cwd":"/d/new","note":"/d/old","payload":{"cwd":"/d/old"}}')
        with self.assertRaises(remap.RemapError):
            remap.replace_scalar(raw, "cwd", "/d/other", "/d/new")

    def test_mapping_rejects_bad_tables(self):
        path = self.base / "m.toml"
        path.write_text('backup_dir = "b"\n')
        with self.assertRaises(remap.RemapError):
            remap.Mapping(path)
        path.write_text('backup_dir = "b"\n[[entry]]\nold = "/a"\nnew = "/b"\nclaude_json = "merge"\n')
        with self.assertRaises(remap.RemapError):
            remap.Mapping(path)

    def test_mapping_rejects_missing_or_unparseable_input(self):
        missing = self.base / "missing.toml"
        with self.assertRaises(remap.RemapError):
            remap.Mapping(missing)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["remap", str(missing), "--home", str(self.base)])
        self.assertEqual(code, 1)
        self.assertTrue(err.getvalue().startswith(f"hq remap: {missing}:"), err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        broken = self.base / "broken.toml"
        broken.write_text("backup_dir = [\n")
        with self.assertRaises(remap.RemapError):
            remap.Mapping(broken)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["remap", str(broken), "--home", str(self.base)])
        self.assertEqual(code, 1)
        self.assertTrue(err.getvalue().startswith(f"hq remap: {broken}:"), err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


class DryRunTests(Fixture):
    def test_narrow_report_wraps_the_store_at_field_boundaries_and_separates_notes(self):
        run = self.remap("dry")
        self.assertIn("\n\nNotes\n", remap.report(run))
        text = remap.report(run, width=34)
        self.assertIn("claude transcripts\n", text)
        self.assertIn("matched: 9", text)
        self.assertIn("\n\nNotes\n", text)
        data, notes = text.split("\n\nNotes\n", 1)
        self.assertTrue(all(len(line) <= 34 for line in data.splitlines()))
        self.assertIn("known torn line", notes)

    def test_dry_run_counts_and_writes_nothing(self):
        run = self.remap("dry")
        self.assertEqual(snapshot(self.home), self.before)
        self.assertFalse(self.backups.exists())
        rows = run.rows
        self.assertEqual(rows["claude directories"]["matched"], 5)  # old, sub/nested, .worktrees/wt, gone, guide
        self.assertEqual(rows["claude transcripts"]["matched"], 9)  # 3 lines x 3 transcripts
        self.assertEqual(rows["claude history"]["matched"], 3)  # a, b, c
        self.assertEqual(rows["claude.json"]["matched"], 3)  # old, nested, guide
        self.assertEqual(rows["codex rollouts"]["matched"], 15)  # 5 rollouts x (meta + 2 turn_context)
        self.assertEqual(rows["codex threads"]["matched"], 4)  # plain, nested, sci-old, archived
        self.assertEqual(rows["opencode"]["matched"], 3)
        self.assertIn("unexplained Claude project directory left alone: " + remap.encode(self.old + "-v2"), run.notes)
        self.assertTrue(any("r-missing" in n for n in run.notes))
        self.assertTrue(any("known torn line" in n for n in run.notes))


class ApplyTests(Fixture):
    def test_apply_rewrites_every_store(self):
        run = self.remap("apply")
        projects = self.stores["claude_projects"]
        # Directories: renamed, nested renamed, worktree renamed, historic merged, populated destination kept, v2 untouched.
        self.assertFalse((projects / remap.encode(self.old)).exists())
        self.assertEqual(sorted(p.name for p in (projects / remap.encode(self.new) / "memory").iterdir()), ["a.md", "b.md", "empty", "guide.md"])
        self.assertTrue((projects / remap.encode(self.new + "/sub/nested") / "t0.jsonl").exists())
        self.assertTrue((projects / remap.encode(self.new + "/.worktrees/wt") / "t0.jsonl").exists())
        self.assertTrue((projects / remap.encode(self.new + "/gone") / "memory" / "historic.md").exists())
        self.assertTrue((projects / remap.encode(self.old + "-v2") / "t0.jsonl").exists())
        self.assertTrue((projects / remap.encode(self.sci_old) / "t0.jsonl").exists())
        for rec in self.read_jsonl(projects / remap.encode(self.new) / "t0.jsonl"):
            self.assertEqual(rec["cwd"], self.new)
        # history: a, b, c mapped; d (after the cutoff) and e untouched.
        history = self.read_jsonl(self.stores["claude_history"])
        self.assertEqual([r["project"] for r in history], [self.new, self.new + "/gone", self.sci_new, self.sci_old, self.old + "-v2"])
        # ~/.claude.json: renamed, nested renamed, guide archived, science and v2 untouched.
        self.assertEqual(sorted(self.projects()), sorted([self.new, self.new + "/sub/nested", self.sci_old, self.old + "-v2"]))
        self.assertEqual(self.projects()[self.new]["disabledMcpServers"], ["x"])
        archived = json.loads((run.backup / "archived-projects.json").read_text())
        self.assertEqual(list(archived), [self.guide])
        # Rollouts: plain and nested and archived rewritten, sci-old by discriminator, sci-new, sci-nourl and v2 untouched.
        sessions = self.stores["codex_sessions"] / "2026" / "07" / "01"
        for name, cwd in (("r-plain", self.new), ("r-nested", self.new + "/sub/nested"), ("r-sci-old", self.sci_new),
                          ("r-sci-new", self.sci_old), ("r-sci-nourl", self.sci_old), ("r-v2", self.old + "-v2")):
            records = self.read_jsonl(sessions / f"{name}.jsonl")
            self.assertEqual(records[0]["payload"]["cwd"], cwd, name)
            self.assertEqual(records[1]["payload"]["workspace_roots"], [cwd], name)
            self.assertIn("unchanged content", records[2]["payload"]["text"])
        self.assertEqual(self.read_jsonl(self.stores["codex_archived"] / "r-archived.jsonl")[0]["payload"]["cwd"], self.new)
        # Threads follow the same rule; the row whose rollout is missing is left.
        self.assertEqual(self.threads(), {"r-plain": self.new, "r-nested": self.new + "/sub/nested", "r-sci-old": self.sci_new,
                                          "r-sci-new": self.sci_old, "r-sci-nourl": self.sci_old, "r-v2": self.old + "-v2",
                                          "r-archived": self.new, "r-missing": self.sci_old})
        con = sqlite3.connect(self.stores["opencode_db"])
        self.assertEqual(dict(con.execute("SELECT id, worktree FROM project")), {"p1": self.new, "p2": self.old + "-v2"})
        self.assertEqual(dict(con.execute("SELECT id, directory FROM session")), {"s1": self.new, "s2": self.new + "/sub", "s3": self.old + "-v2"})
        con.close()
        self.assertEqual(run.rows["codex rollouts"]["changed"], 15)
        self.assertEqual(self.torn.read_text().splitlines()[5], self.torn_line)  # the torn line kept byte for byte
        self.assertTrue(all(r["residual"] == 0 for r in run.rows.values()))
        # The backup holds the mapping, the two copies, both databases, the journal, the manifest, and the state.
        self.assertEqual(sorted(p.name for p in run.backup.iterdir()),
                         [".claude.json", "archived-projects.json", "codex-state.sqlite", "dir-mapping.json", "history.jsonl",
                          "journal.jsonl", "manifest.jsonl", "mapping.toml", "opencode.sqlite", "run.json", "state.json"])
        self.assertTrue((projects / remap.encode(self.new) / "memory" / "empty").is_dir())
        self.verify()

    def test_second_apply_changes_nothing(self):
        self.remap("apply")
        after = snapshot(self.home)
        run = self.remap("apply")
        self.assertEqual(snapshot(self.home), after)
        self.assertTrue(all(r["changed"] == 0 and r["residual"] == 0 for r in run.rows.values()), run.rows)

    def test_verify_fails_on_a_stale_record(self):
        self.remap("apply")
        con = sqlite3.connect(self.stores["codex_db"])
        con.execute("UPDATE threads SET cwd = ? WHERE id = 'r-plain'", (self.old,))
        con.commit()
        con.close()
        with self.assertRaises(remap.RemapError) as ctx:
            self.verify()
        self.assertIn("r-plain", str(ctx.exception))

    def test_verify_fails_on_a_malformed_cwd_line_and_ignores_content_lines(self):
        self.remap("apply")
        t = self.stores["claude_projects"] / remap.encode(self.new) / "t0.jsonl"
        t.write_text(t.read_text() + '{"type":"torn","text":"content only\n')
        self.verify()  # a torn line naming no path and no cwd is not the tool's concern
        t.write_text(t.read_text() + '{"cwd":"' + self.new + '","torn\n')
        with self.assertRaises(remap.RemapError) as ctx:
            self.verify()
        self.assertIn("not JSON", str(ctx.exception))

    def test_nul_padded_records_are_rewritten_with_their_padding(self):
        t = self.stores["claude_projects"] / remap.encode(self.old) / "t0.jsonl"
        t.write_text(t.read_text() + "\x00\x00" + claude_line(self.old) + "\n")
        self.remap("apply")
        lines = (self.stores["claude_projects"] / remap.encode(self.new) / "t0.jsonl").read_text().splitlines()
        self.assertTrue(lines[3].startswith("\x00\x00"))
        self.assertEqual(json.loads(lines[3].lstrip("\x00"))["cwd"], self.new)
        self.verify()

    def test_nested_ingest_cwd_before_the_top_level_one_is_rewritten_with_it(self):
        t = self.stores["claude_projects"] / remap.encode(self.old) / "t0.jsonl"
        t.write_text(t.read_text() + claude_wire_line(self.old, [self.old]) + "\n"
                     + claude_wire_line(self.old, [self.old + "/sub", self.old]) + "\n")
        self.assertEqual(self.remap("dry").rows["claude transcripts"]["matched"], 11)
        self.remap("apply")
        records = self.read_jsonl(self.stores["claude_projects"] / remap.encode(self.new) / "t0.jsonl")
        self.assertEqual([r["cwd"] for r in records[3:]], [self.new, self.new])
        self.assertEqual(records[3]["wireIngestContext"], {"toolu_1": {"cwd": self.new}})
        self.assertEqual(records[4]["wireIngestContext"], {"toolu_1": {"cwd": self.new + "/sub"}, "toolu_2": {"cwd": self.new}})
        self.verify()

    def test_verify_fails_on_a_stale_nested_ingest_cwd(self):
        self.remap("apply")
        t = self.stores["claude_projects"] / remap.encode(self.new) / "t0.jsonl"
        t.write_text(t.read_text() + claude_wire_line(self.new, [self.old]) + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            self.verify()
        self.assertIn("wireIngestContext", str(ctx.exception))

    def test_an_unmapped_cwd_object_before_the_top_level_cwd_still_refuses(self):
        t = self.stores["claude_projects"] / remap.encode(self.old) / "t0.jsonl"
        line = json.dumps({"message": {"content": [{"type": "tool_use", "input": {"cwd": self.old}}]}, "cwd": self.old})
        t.write_text(t.read_text() + line + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("more than the mapped fields", str(ctx.exception))

    def test_an_unlisted_torn_line_naming_an_old_path_is_an_error(self):
        t = self.stores["claude_projects"] / remap.encode(self.old) / "t0.jsonl"
        t.write_text(t.read_text() + '{"type":"torn","workdir":"' + self.old + '"\n')
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("[[tolerate]]", str(ctx.exception))

    def test_a_tolerated_line_must_still_match_its_digest(self):
        self.torn.write_text(self.torn.read_text().replace("workdir: ", "workdir:  "))
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("changed since it was declared", str(ctx.exception))

    def test_a_declared_line_is_checked_even_when_it_names_no_old_path(self):
        self.torn.write_text(self.torn.read_text().replace(self.torn_line, '{"type":"response_item","payload":{"input":"nothing'))
        for mode in ("dry", "apply"):
            with self.assertRaises(remap.RemapError):
                self.remap(mode)
        with self.assertRaises(remap.RemapError):
            self.verify()

    def test_a_declaration_naming_a_line_that_parses_is_stale(self):
        first = self.torn.read_text().splitlines()[0]
        self.mapping_path.write_text(self.mapping_path.read_text().replace(
            "line = 6", "line = 1").replace(hashlib.sha256(self.torn_line.encode()).hexdigest()[:16], hashlib.sha256(first.encode()).hexdigest()[:16]))
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("drop the declaration", str(ctx.exception))

    def test_verify_fails_on_a_torn_history_record(self):
        self.remap("apply")
        with open(self.stores["claude_history"], "a") as fh:
            fh.write('{"display":"x","project":"' + self.old + '","timesta\n')
        with self.assertRaises(remap.RemapError) as ctx:
            self.verify()
        self.assertIn("not JSON", str(ctx.exception))

    def test_collision_in_claude_json_is_an_error(self):
        doc = json.loads(self.stores["claude_json"].read_text())
        doc["projects"][self.new] = {"allowedTools": ["Write"]}
        self.stores["claude_json"].write_text(json.dumps(doc, indent=2) + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("apply")
        self.assertIn("collides", str(ctx.exception))

    def test_two_renames_to_one_key_is_an_error(self):
        doc = json.loads(self.stores["claude_json"].read_text())
        doc["projects"][self.tree.as_posix() + "/guide"] = {"allowedTools": ["Write"]}  # the archived entry now also renames
        self.mapping_path.write_text(self.mapping_path.read_text().replace('claude_json = "archive"\n', ""))
        self.stores["claude_json"].write_text(json.dumps(doc, indent=2) + "\n")
        before = snapshot(self.home)
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("apply")
        self.assertIn("both rename to", str(ctx.exception))
        self.assertEqual(snapshot(self.home), before)  # no store was touched
        self.assertFalse(self.backups.exists())

    def test_merge_refuses_to_overwrite_before_any_write(self):
        dst = self.stores["claude_projects"] / remap.encode(self.new) / "memory" / "a.md"
        dst.write_text("theirs")
        before = snapshot(self.home)
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("apply")
        self.assertIn("refusing to overwrite", str(ctx.exception))
        self.assertEqual(snapshot(self.home), before)
        self.assertFalse(self.backups.exists())

    def test_two_sources_claiming_one_target_refuse_before_any_write(self):
        # The archived entry's directory and the plain entry's both merge into the same
        # destination; give them the same memory file.
        (self.stores["claude_projects"] / remap.encode(self.guide) / "memory" / "a.md").write_text("guide's")
        before = snapshot(self.home)
        for mode in ("dry", "apply"):
            with self.assertRaises(remap.RemapError) as ctx:
                self.remap(mode)
            self.assertIn("would come from both", str(ctx.exception))
        self.assertEqual(snapshot(self.home), before)
        self.assertFalse(self.backups.exists())

    def test_two_paths_encoding_alike_is_an_error(self):
        (pathlib.Path(self.new) / "sub.nested").mkdir()
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("two paths encode", str(ctx.exception))

    def test_foreign_cwd_in_a_mapped_directory_is_an_error(self):
        t = self.stores["claude_projects"] / remap.encode(self.old) / "t0.jsonl"
        t.write_text(t.read_text() + claude_line("/elsewhere") + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("/elsewhere", str(ctx.exception))

    def test_a_record_naming_another_mapped_project_is_an_error(self):
        # The nested project's directory must not accept a record at its parent's path.
        t = self.stores["claude_projects"] / remap.encode(self.old + "/sub/nested") / "t0.jsonl"
        t.write_text(t.read_text() + claude_line(self.old) + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("dry")
        self.assertIn("is not under", str(ctx.exception))
        t.write_text("\n".join(claude_line(self.old + "/sub/nested", j) for j in range(3)) + "\n")
        self.remap("apply")
        t = self.stores["claude_projects"] / remap.encode(self.new + "/sub/nested") / "t0.jsonl"
        t.write_text(t.read_text() + claude_line(self.new) + "\n")  # a later record at the parent
        with self.assertRaises(remap.RemapError) as ctx:
            self.verify()
        self.assertIn("is not under", str(ctx.exception))

    def test_verify_catches_stale_rollout_fields(self):
        self.remap("apply")
        path = self.stores["codex_sessions"] / "2026" / "07" / "01" / "r-plain.jsonl"
        lines = path.read_text().splitlines()
        lines[1] = json.dumps({"type": "turn_context", "payload": {"cwd": self.new, "workspace_roots": [self.old], "turn": 0}})
        path.write_text("\n".join(lines) + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            self.verify()
        self.assertIn("still at an old path", str(ctx.exception))

    def test_mixed_rollout_paths_repair_independently_of_session_cwd(self):
        self.remap("apply")
        cases = []
        for i, cwd in enumerate((self.old, self.new, self.old + "-v2")):
            for j, url in enumerate((OLD_URL, NEW_URL, None)):
                path = self.stores["codex_archived"] / f"mixed-{i}-{j}.jsonl"
                rollout(path, cwd, url, turns=1)
                lines = path.read_text().splitlines()
                roots = [self.old + "/sub", self.guide, self.sci_old, self.old + "-v2"]
                lines[1] = json.dumps({"type": "turn_context", "payload": {
                    "cwd": self.guide, "workspace_roots": roots}})
                path.write_text("\n".join(lines) + "\n")
                cases.append((path, cwd, url, lines[2]))
        before = snapshot(self.home)
        dry = self.remap("dry")
        self.assertGreaterEqual(dry.rows["codex rollouts"]["matched"], len(cases))
        self.assertEqual(snapshot(self.home), before)

        run = self.remap("apply")
        for path, cwd, url, content in cases:
            with self.subTest(cwd=cwd, url=url):
                records = self.read_jsonl(path)
                self.assertEqual(records[0]["payload"]["cwd"], self.new if cwd == self.old else cwd)
                self.assertEqual(records[1]["payload"], {"cwd": self.new, "workspace_roots": [
                    self.new + "/sub", self.new,
                    self.sci_new if url == OLD_URL else self.sci_old, self.old + "-v2"]})
                self.assertEqual(path.read_text().splitlines()[2], content)
        self.verify()
        self.assertTrue(all(row["changed"] == 0 for row in self.remap("apply").rows.values()))
        remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)
        self.assertEqual(snapshot(self.home), before)

    def test_saved_thread_settings_cannot_restore_an_old_index_cwd(self):
        self.remap("apply")
        paths = []
        for i, url in enumerate((OLD_URL, NEW_URL, None)):
            path = self.stores["codex_archived"] / f"settings-{i}.jsonl"
            rollout(path, self.new, url, turns=0)
            with path.open("a") as fh:
                for cwd in (self.sci_old, self.guide):
                    fh.write(json.dumps({"type": "event_msg", "payload": {
                        "type": "thread_settings_applied", "thread_settings": {
                            "cwd": cwd, "model": "keep", "instructions": cwd}}}) + "\n")
            paths.append(path)
        before = snapshot(self.home)
        with self.assertRaises(remap.RemapError):
            self.verify()
        run = self.remap("apply")
        for i, path in enumerate(paths):
            records = self.read_jsonl(path)
            settings = [r["payload"]["thread_settings"] for r in records[1:]]
            self.assertEqual([s["cwd"] for s in settings], [
                self.sci_new if i == 0 else self.sci_old, self.new])
            self.assertEqual([s["instructions"] for s in settings], [self.sci_old, self.guide])
            # Codex's metadata extractor lets the last saved settings override session_meta.
            self.assertEqual(settings[-1]["cwd"], records[0]["payload"]["cwd"])
        self.verify()
        self.assertTrue(all(r["changed"] == 0 for r in self.remap("apply").rows.values()))
        remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)
        self.assertEqual(snapshot(self.home), before)

    def test_prior_run_check_ignores_other_mappings(self):
        self.remap("apply")
        other = self.base / "other.toml"
        other.write_text(f'backup_dir = "{self.backups}"\n[[entry]]\nold = "{self.old}-v2"\nnew = "{self.new}-v2"\n')
        run = remap.Run(remap.Mapping(other), self.home, "dry")
        remap.apply(run)  # a different mapping over the same backup root: no "cannot explain"
        self.assertEqual(run.rows["claude directories"]["matched"], 1)

    def test_retry_after_unused_worktree_is_removed(self):
        worktree = pathlib.Path(self.new) / ".worktrees" / "unused"
        worktree.mkdir()
        run = self.remap("apply")
        recorded = json.loads((run.backup / "dir-mapping.json").read_text())
        self.assertTrue(any(row[3] == str(worktree) for row in recorded))
        worktree.rmdir()
        before = snapshot(self.home)
        backups = list(self.backups.iterdir())
        self.remap("dry")
        self.assertTrue(all(row["changed"] == 0 for row in self.remap("apply").rows.values()))
        self.verify()
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(list(self.backups.iterdir()), backups)

    def test_recorded_mapping_must_stay_explained(self):
        self.remap("apply")
        # A later run that has lost the sources for a recorded directory must say so.
        self.stores["claude_history"].write_text("")
        self.stores["claude_json"].write_text(json.dumps({"projects": {}}) + "\n")
        # The migrated destination alone still needs an explanation.
        with self.assertRaisesRegex(remap.RemapError, "cannot explain"):
            self.remap("apply")
        (self.stores["claude_projects"] / remap.encode(self.new + "/gone")).rename(self.stores["claude_projects"] / remap.encode(self.old + "/gone"))
        with self.assertRaises(remap.RemapError) as ctx:
            self.remap("apply")
        self.assertIn("cannot explain", str(ctx.exception))


class InterruptionTests(Fixture):
    def test_every_interruption_point_converges(self):
        reference = self.base / "reference"
        shutil.copytree(self.home, reference, symlinks=True)
        budget = 0
        while True:
            shutil.rmtree(self.home)
            shutil.copytree(reference, self.home, symlinks=True)
            if self.backups.exists():
                shutil.rmtree(self.backups)
            try:
                self.remap("apply", budget=budget)
            except remap.Interrupted:
                self.remap("apply")  # the retry
                self.verify()
                budget += 1
                continue
            break
        self.assertGreater(budget, 5)  # the fixture has more than a handful of writes
        # A clean run over the pristine copy ends in the same logical state.
        expected = self.remap("apply").rows
        self.assertTrue(all(r["changed"] == 0 for r in expected.values()))


class RestoreTests(Fixture):
    def test_restore_reproduces_the_original(self):
        run = self.remap("apply")
        remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)
        self.assertEqual(snapshot(self.home), self.before)
        self.assertTrue((self.stores["claude_projects"] / remap.encode(self.guide) / "memory" / "guide.md").exists())
        self.assertEqual(self.threads()["r-plain"], self.old)

    def test_restore_refuses_when_an_original_path_is_occupied(self):
        run = self.remap("apply")
        recreated = self.stores["claude_projects"] / remap.encode(self.old) / "memory" / "a.md"
        recreated.parent.mkdir(parents=True)
        recreated.write_text("new work")
        with self.assertRaises(remap.RemapError) as ctx:
            remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)
        self.assertIn("occupied", str(ctx.exception))
        self.assertEqual(recreated.read_text(), "new work")

    def test_restore_refuses_when_a_moved_file_changed(self):
        run = self.remap("apply")
        (self.stores["claude_projects"] / remap.encode(self.new) / "memory" / "a.md").write_text("edited")
        with self.assertRaises(remap.RemapError) as ctx:
            remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)
        self.assertIn("changed since the run", str(ctx.exception))

    def test_restore_refuses_after_history_append(self):
        run = self.remap("apply")
        with open(self.stores["claude_history"], "a") as fh:
            fh.write(json.dumps({"display": "later", "project": self.new, "timestamp": 1790000000000}) + "\n")
        with self.assertRaises(remap.RemapError) as ctx:
            remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)
        self.assertIn("history.jsonl", str(ctx.exception))

    def test_restore_refuses_after_a_new_thread(self):
        run = self.remap("apply")
        con = sqlite3.connect(self.stores["codex_db"])
        con.execute("INSERT INTO threads VALUES ('later', '/x', ?, '')", (self.new,))
        con.commit()
        con.close()
        with self.assertRaises(remap.RemapError):
            remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)

    def test_restore_refuses_after_a_title_edit(self):
        run = self.remap("apply")
        con = sqlite3.connect(self.stores["codex_db"])
        con.execute("UPDATE threads SET title = 'renamed' WHERE id = 'r-v2'")
        con.commit()
        con.close()
        with self.assertRaises(remap.RemapError):
            remap.restore(remap.Run(remap.Mapping(self.mapping_path), self.home, "apply"), run.backup)


class GuardTests(Sandbox):
    def proc(self, entries):
        root = self.base / "proc"
        for pid, comm, argv in entries:
            d = root / str(pid)
            d.mkdir(parents=True)
            (d / "comm").write_text(comm + "\n")
            (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (root / "self").mkdir()
        return root

    def test_names_live_harnesses_and_skips_the_daemon(self):
        root = self.proc([
            (10, "claude", ["claude", "--resume"]),
            (11, "claude", ["/home/u/.local/bin/claude", "daemon", "run"]),
            (12, "codex", ["codex"]),
            (13, "node", ["node", "server.js"]),
            (14, "2.1.270", ["claude", "bg-pty-host"]),
        ])
        self.assertEqual(remap.live_harnesses(root), [(10, "claude"), (12, "codex"), (14, "claude")])
        with self.assertRaises(remap.RemapError):
            remap.guard(root)

    def test_recognizes_the_pinned_pi_node_launch_spellings(self):
        root = self.proc([
            (10, "node", ["node", "/example/node_modules/.bin/pi"]),
            (11, "node", ["node", "/example/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"]),
            (12, "node", ["node", "/example/unrelated/bundle/cli.js"]),
        ])
        self.assertEqual(remap.live_harnesses(root), [(10, "pi"), (11, "pi")])
        with self.assertRaises(remap.RemapError):
            remap.guard(root)

    def test_quiet_when_none(self):
        remap.guard(self.proc([(13, "node", ["node"])]))


class DigestTests(Sandbox):
    def test_database_digest_sees_every_row_and_column(self):
        db = self.base / "x.sqlite"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE t (id TEXT PRIMARY KEY, cwd TEXT, title TEXT)")
        con.execute("INSERT INTO t VALUES ('a', '/p', 'one')")
        con.commit()
        first = remap.digest_database(db)
        con.execute("UPDATE t SET title = 'two' WHERE id = 'a'")
        con.commit()
        second = remap.digest_database(db)
        con.execute("INSERT INTO t VALUES ('b', '/p', 'x')")
        con.commit()
        third = remap.digest_database(db)
        con.close()
        self.assertEqual(len({first, second, third}), 3)
