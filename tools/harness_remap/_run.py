"""Backup, remap and verify native harness session stores."""
from contextlib import closing
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import shutil
import sqlite3
import textwrap
import tomllib
from urllib.parse import unquote, urlsplit

from harness_stores import pi

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__"}
WALK_DEPTH = 6
HARNESSES = ("claude", "codex", "opencode", "pi", "agy")
ROLLOUT_TYPES = ("session_meta", "turn_context")


class RemapError(Exception):
    pass


class Interrupted(Exception):
    """Raised by the write budget in tests to simulate a crash mid-run."""


# ---------------------------------------------------------------- mapping and paths


class Entry:
    def __init__(self, table):
        self.old = table["old"].rstrip("/")
        self.new = table["new"].rstrip("/")
        self.repository_url = table.get("repository_url")
        self.before = table.get("before")
        self.claude_json = table.get("claude_json")
        if self.claude_json not in (None, "archive"):
            raise RemapError(f"entry {self.old}: claude_json must be 'archive'")
        if self.before is not None:
            self.before_ms = dt.datetime.fromisoformat(self.before).replace(tzinfo=dt.timezone.utc).timestamp() * 1000

    @property
    def plain(self):
        return self.repository_url is None and self.before is None

    def match(self, value):
        """The path under old that value names ('' for old itself), else None."""
        if not isinstance(value, str):
            return None
        if value == self.old:
            return ""
        if value.startswith(self.old + "/"):
            return value[len(self.old) + 1:]
        return None

    def target(self, rel):
        return self.new if rel == "" else f"{self.new}/{rel}"


class Mapping:
    def __init__(self, path):
        try:
            table = tomllib.loads(pathlib.Path(path).read_text())
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise RemapError(f"{path}: {exc}") from None
        self.path = pathlib.Path(path)
        self.backup_dir = pathlib.Path(os.path.expanduser(table["backup_dir"]))
        self.entries = [Entry(t) for t in table.get("entry", [])]
        if not self.entries:
            raise RemapError("mapping has no [[entry]] tables")
        olds = [e.old for e in self.entries]
        if len(set(olds)) != len(olds):
            raise RemapError("mapping repeats an old path")
        self.tolerated = {}
        for t in table.get("tolerate", []):
            self.tolerated[(str(pathlib.Path(os.path.expanduser(t["path"]))), int(t["line"]))] = t["sha256"]

    def check_batch(self):
        for entry in self.entries:
            for source in self.entries:
                if source.match(entry.new) is not None or source.old.startswith(entry.new + "/"):
                    raise RemapError(f"{entry.new}: destination overlaps an old path ({source.old})")

    def pairs(self):
        """The identity of a mapping for the prior-run check: its old/new pairs."""
        return sorted((e.old, e.new) for e in self.entries)

    def tolerates(self, path, index, raw):
        """Whether the mapping names this line (1-based index) as known damage."""
        want = self.tolerated.get((str(path), index))
        return want is not None and hashlib.sha256(raw).hexdigest().startswith(want)

    def check_tolerated(self):
        """Every declared torn line must still be there, unchanged, and still unparseable;
        a declaration that no longer matches is stale and stops the run."""
        for (path, index), want in sorted(self.tolerated.items()):
            try:
                lines = pathlib.Path(path).read_bytes().split(b"\n")
                raw = lines[index - 1]
            except (OSError, IndexError):
                raise RemapError(f"[[tolerate]] {path}:{index}: no such line")
            if not hashlib.sha256(raw).hexdigest().startswith(want):
                raise RemapError(f"[[tolerate]] {path}:{index}: the line has changed since it was declared")
            if parse_line(raw.decode("utf-8", errors="replace")) is not None:
                raise RemapError(f"[[tolerate]] {path}:{index}: the line parses; drop the declaration")

    @property
    def plain(self):
        return [e for e in self.entries if e.plain]

    def olds(self):
        return [e.old for e in self.entries]


def encode(path):
    """Claude Code's project directory name for a path: '/' and '.' become '-'."""
    return path.replace("/", "-").replace(".", "-")


def stores(home):
    home = pathlib.Path(home)
    return {
        "claude_projects": home / ".claude" / "projects",
        "claude_history": home / ".claude" / "history.jsonl",
        "claude_json": home / ".claude.json",
        "codex_sessions": home / ".codex" / "sessions",
        "codex_archived": home / ".codex" / "archived_sessions",
        "codex_db": home / ".codex" / "state_5.sqlite",
        "opencode_db": home / ".local" / "share" / "opencode" / "opencode.db",
    }


# ---------------------------------------------------------------- the run


class Run:
    """One invocation: mode, counters, the backup being written, the write budget."""

    def __init__(self, mapping, home, mode, budget=None, *, paths=None, name=None):
        self.mapping = mapping
        self.home = pathlib.Path(home)
        self.stores = stores(home) if paths is None else paths
        self.name = name
        self.backup_target = None
        self.mode = mode  # dry | apply | verify
        self.budget = budget
        self.rows = {}
        self.notes = []
        self.backup = None
        self.journaled = set()
        self.moves = {}

    def count(self, store, **fields):
        row = self.rows.setdefault(store, {"scanned": 0, "matched": 0, "changed": 0, "residual": 0})
        for k, v in fields.items():
            row[k] += v

    def note(self, text):
        self.notes.append(text)

    def writing(self):
        return self.mode == "apply"

    def spend(self):
        """One write. Raises Interrupted when the test budget is exhausted."""
        if self.budget is not None:
            if self.budget <= 0:
                raise Interrupted()
            self.budget -= 1

    def ensure_backup(self):
        if self.backup is None:
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            self.backup = self.backup_target or self.mapping.backup_dir / stamp
            self.backup.mkdir(parents=True, mode=0o700)
            shutil.copy2(self.mapping.path, self.backup / "mapping.toml")
            identity = {"home": str(self.home), "pairs": self.mapping.pairs()}
            if self.name is not None:
                identity["batch_member"] = self.name
            (self.backup / "run.json").write_text(json.dumps(identity, indent=2) + "\n")
            for key in ("claude_history", "claude_json"):
                src = self.stores.get(key)
                if src is not None and src.exists():
                    shutil.copy2(src, self.backup / src.name)
            for key, name in (("codex_db", "codex-state.sqlite"), ("opencode_db", "opencode.sqlite")):
                src = self.stores.get(key)
                if src is not None and src.exists():
                    backup_database(src, self.backup / name)
        return self.backup

    def journal(self, path, lines):
        """Original bytes of the lines about to change in path, appended before the write."""
        with open(self.ensure_backup() / "journal.jsonl", "a", encoding="utf-8") as fh:
            for index, raw in lines:
                fh.write(json.dumps({"path": str(path), "line": index, "orig": raw.decode("utf-8")}) + "\n")
        self.journaled.add(str(path))

    def manifest(self, record):
        with open(self.ensure_backup() / "manifest.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")


def backup_database(src, dst):
    """A copy through the backup API, which includes committed pages still in the WAL."""
    source, target = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def atomic_write(run, path, data):
    run.spend()
    tmp = path.with_name(path.name + ".remap-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------- JSON lines


def replace_scalar(raw, key, old, new):
    """The first `"key":"old"` in raw becomes `"key":"new"`; the rest of the line is untouched."""
    for sep in (":", ": "):
        needle = json.dumps(key) + sep + json.dumps(old)
        if needle in raw:
            return raw.replace(needle, json.dumps(key) + sep + json.dumps(new), 1)
    raise RemapError(f"cannot locate {key}={old!r} in line")


def replace_in_list(raw, key, old, new):
    """Every `"old"` inside the JSON array that follows `"key":`."""
    pattern = re.compile(re.escape(json.dumps(key)) + r":\s*\[[^\]]*\]")
    m = pattern.search(raw)
    if not m:
        raise RemapError(f"cannot locate list {key} in line")
    inner = m.group(0).replace(json.dumps(old), json.dumps(new))
    return raw[: m.start()] + inner + raw[m.end():]


def rewrite_jsonl(run, store, path, edit, olds):
    """edit(record) -> list of (path-in-record, old, new); each is applied as a byte-level
    replacement and checked against a re-serialisation before the file is replaced."""
    data = path.read_bytes()
    lines = data.split(b"\n")
    changed = []
    residual = 0
    needles = [o.encode() for o in olds]
    for i, raw in enumerate(lines):
        if not raw.strip() or not any(n in raw for n in needles):
            continue
        run.count(store, scanned=1)
        text = raw.decode("utf-8", errors="replace")
        record = parse_line(text)
        if record is None:
            if run.mapping.tolerates(path, i + 1, raw):
                run.note(f"{path}:{i + 1}: known torn line, left alone")
                continue
            raise RemapError(f"{path}:{i + 1}: names an old path but is not JSON; list it under [[tolerate]] if it is known damage")
        edits = edit(record)
        if not edits:
            continue
        expect = parse_line(text)
        for keys, old, new in edits:
            node = expect
            for k in keys[:-1]:
                node = node[k]
            if isinstance(node[keys[-1]], list):
                text = replace_in_list(text, keys[-1], old, new)
                node[keys[-1]] = [new if v == old else v for v in node[keys[-1]]]
            else:
                text = replace_scalar(text, keys[-1], old, new)
                node[keys[-1]] = new
        if parse_line(text) != expect:
            raise RemapError(f"{path}:{i + 1}: rewrite changed more than the mapped fields")
        changed.append((i, raw, text.encode("utf-8")))
    run.count(store, matched=len(changed))
    if not changed:
        return
    if run.mode != "apply":
        run.count(store, residual=len(changed))
        return
    run.journal(path, [(i, raw) for i, raw, _ in changed])
    out = list(lines)
    for i, _, new in changed:
        out[i] = new
    data_out = b"\n".join(out)
    if data_out.count(b"\n") != data.count(b"\n"):
        raise RemapError(f"{path}: line count changed")
    for before, after in zip(lines, out):  # changed lines parse; the rest are identical
        if before is not after and parse_line(after.decode("utf-8")) is None:
            raise RemapError(f"{path}: a rewritten line does not parse")
    atomic_write(run, path, data_out)
    run.count(store, changed=len(changed))


# ---------------------------------------------------------------- Claude Code


def claude_transcript_fields(record):
    """A transcript record's working-directory fields: the top-level cwd and, in current
    Claude Code, one cwd per tool call under wireIngestContext. That object is written
    before the top-level cwd, so a rewrite must name both: replace_scalar takes the first
    textual match, and with equal values N edits consume the N occurrences in turn."""
    yield ("cwd",), record.get("cwd")
    ingest = record.get("wireIngestContext")
    if isinstance(ingest, dict):
        for tool, ctx in ingest.items():
            if isinstance(ctx, dict):
                yield ("wireIngestContext", tool, "cwd"), ctx.get("cwd")


def claude_transcript_edit(mapping):
    def edit(record):
        edits = []
        for keys, value in claude_transcript_fields(record):
            for e in mapping.plain:
                rel = e.match(value)
                if rel is not None:
                    edits.append((keys, value, e.target(rel)))
                    break
        return edits
    return edit


def history_edit(mapping):
    def edit(record):
        project = record.get("project")
        for e in mapping.entries:
            rel = e.match(project)
            if rel is None:
                continue
            if e.before is not None:
                stamp = record.get("timestamp")
                if not isinstance(stamp, (int, float)) or stamp >= e.before_ms:
                    continue
            elif not e.plain:
                continue
            return [(("project",), project, e.target(rel))]
        return []
    return edit


def claude_json_projects(run):
    """(text, document) of ~/.claude.json, or (None, None) when absent."""
    path = run.stores["claude_json"]
    if not path.exists():
        return None, None
    text = path.read_text(encoding="utf-8")
    return text, json.loads(text)


def remap_claude_json(run):
    text, doc = claude_json_projects(run)
    if doc is None:
        return
    projects = doc.get("projects", {})
    renames, archived = [], []
    for key in list(projects):
        for e in run.mapping.plain:
            rel = e.match(key)
            if rel is None:
                continue
            if e.claude_json == "archive":
                archived.append(key)
            else:
                renames.append((key, e.target(rel)))
            break
    run.count("claude.json", scanned=len(projects), matched=len(renames) + len(archived))
    if not renames and not archived:
        return
    targets = {}
    for old, new in renames:
        if new in projects:
            raise RemapError(f"~/.claude.json: {old} -> {new} collides with an existing project record")
        if targets.setdefault(new, old) != old:
            raise RemapError(f"~/.claude.json: {targets[new]} and {old} both rename to {new}; archive one with claude_json = \"archive\"")
    if run.mode != "apply":
        run.count("claude.json", residual=len(renames) + len(archived))
        return
    backup = run.ensure_backup()
    archive_path = backup / "archived-projects.json"
    archive = json.loads(archive_path.read_text()) if archive_path.exists() else {}
    for key in archived:
        archive[key] = projects.pop(key)
    archive_path.write_text(json.dumps(archive, indent=2, ensure_ascii=False) + "\n")
    for old, new in renames:
        projects[new] = projects.pop(old)
    out = json.dumps(doc, indent=2, ensure_ascii=False)
    if text.endswith("\n"):
        out += "\n"
    atomic_write(run, run.stores["claude_json"], out.encode("utf-8"))
    run.count("claude.json", changed=len(renames) + len(archived))


def parse_line(text):
    """The record on a JSON line, or None. A torn write can leave a line padded with NUL
    bytes before its record (two such lines in history.jsonl on this machine); the
    record after the padding still counts, and a rewrite keeps the padding."""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass
    stripped = text.lstrip("\x00")
    if stripped is text or not stripped.strip():
        return None
    try:
        return json.loads(stripped)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def parsed_lines(run, path):
    """Records of a JSON-lines file; a line that does not parse is skipped with a note,
    and the rewrite leaves such lines byte-for-byte alone."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh, 1):
            if not line.strip("\x00\r\n "):
                continue
            record = parse_line(line)
            if record is None:
                run.note(f"{path}:{i}: not JSON, left alone")
            else:
                yield record


def real_paths(run):
    """Every (entry, rel) a Claude project directory could encode, from the moved trees,
    ~/.claude.json, and history.jsonl — the last two read under old and new spellings."""
    found = {}
    for e in run.mapping.plain:
        root = pathlib.Path(e.new)
        if root.is_dir():
            found[(e, "")] = True
            for current, dirs, _ in os.walk(root):
                rel = os.path.relpath(current, root)
                depth = 0 if rel == "." else rel.count("/") + 1
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS) if depth < WALK_DEPTH else []
                for d in dirs:
                    found[(e, d if rel == "." else f"{rel}/{d}")] = True
    values = []
    _, doc = claude_json_projects(run)
    if doc:
        values.extend(doc.get("projects", {}))
    history = run.stores["claude_history"]
    if history.exists():
        for record in parsed_lines(run, history):
            values.append(record.get("project"))
    for value in values:
        for e in run.mapping.plain:
            for base in (e.old, e.new):
                if value == base:
                    found[(e, "")] = True
                elif isinstance(value, str) and value.startswith(base + "/"):
                    found[(e, value[len(base) + 1:])] = True
    return sorted(found, key=lambda k: (k[0].old, k[1]))


def directory_mapping(run):
    """[(source name, target name, old path, new path)] for every real path the mapping
    names, whether or not the source directory still exists; the same name for both when
    the encodings coincide. Two real paths encoding to one name is an error."""
    sources, targets, rows = {}, {}, {}
    for e, rel in real_paths(run):
        old = e.old if rel == "" else f"{e.old}/{rel}"
        src, dst = encode(old), encode(e.target(rel))
        for names, name, path in ((sources, src, old), (targets, dst, e.target(rel))):
            if names.setdefault(name, path) != path:
                raise RemapError(f"two paths encode to {name}: {names[name]} and {path}")
        rows[src] = (src, dst, old, e.target(rel))
    for name in sources.keys() & targets.keys():
        if rows[name][1] != name:  # a source named like another pair's target
            raise RemapError(f"two paths encode to {name}: {sources[name]} and {targets[name]}")
    return sorted(rows.values())


def pending_renames(run, rows):
    root = run.stores["claude_projects"]
    return [r for r in rows if r[0] != r[1] and (root / r[0]).is_dir()]


def check_recorded_mapping(run, rows):
    """A later run of the same mapping over the same home must still explain every
    existing Claude directory an earlier run named; backups of other mappings are
    not consulted. Walked paths with neither store directory left need no repair."""
    recorded = run.mapping.backup_dir
    if not recorded.is_dir():
        return
    explained = {r[0] for r in rows}
    root = run.stores["claude_projects"]
    for earlier in sorted(recorded.iterdir()):
        member = run.name is not None and (earlier / run.name).is_dir()
        if member:
            earlier = earlier / run.name
        elif run.name not in (None, "claude"):
            continue
        ident, path = earlier / "run.json", earlier / "dir-mapping.json"
        if not ident.exists() or not path.exists():
            continue
        identity = json.loads(ident.read_text())
        if identity.get("batch_member") != (run.name if member else None):
            continue
        earlier_home = identity.get("home")
        if (not isinstance(earlier_home, str) or pathlib.Path(earlier_home).resolve() != run.home.resolve()
                or [tuple(p) for p in identity.get("pairs", [])] != run.mapping.pairs()):
            continue
        for row in json.loads(path.read_text()):
            if row[0] not in explained and any((root / name).exists() for name in row[:2]):
                raise RemapError(f"{row[0]} was mapped by {earlier.name} and this run cannot explain it")


def unexplained_directories(run, rows):
    root = run.stores["claude_projects"]
    if not root.is_dir():
        return []
    explained = {r[0] for r in rows} | {r[1] for r in rows}
    out = []
    for e in run.mapping.plain:
        prefix = encode(e.old) + "-"
        for d in sorted(root.iterdir()):
            if d.is_dir() and d.name.startswith(prefix) and d.name not in explained:
                out.append(d.name)
    return sorted(set(out))


def remap_claude_directories(run):
    root = run.stores["claude_projects"]
    if not root.is_dir():
        return
    rows = directory_mapping(run)
    check_recorded_mapping(run, rows)
    for name in unexplained_directories(run, rows):
        run.note(f"unexplained Claude project directory left alone: {name}")
    olds = run.mapping.olds()
    edit = claude_transcript_edit(run.mapping)
    # Transcripts: every directory the mapping names, at whichever side it sits. Two
    # entries can share a target (natural-systems and its earlier home), so a target
    # directory accepts a cwd from any of the old paths that converge on it.
    for dst, (new, accepted, names) in destination_groups(rows).items():
        for name in sorted(names):
            if not (root / name).is_dir():
                continue
            for transcript in sorted((root / name).glob("*.jsonl")):
                check_transcript_cwd(run, transcript, accepted, new)
                rewrite_jsonl(run, "claude transcripts", transcript, edit, olds)
    renames = pending_renames(run, rows)
    check_merges(root, renames)
    run.count("claude directories", scanned=len(rows), matched=len(renames))
    if not renames:
        return
    if run.mode != "apply":
        run.count("claude directories", residual=len(renames))
        return
    backup = run.ensure_backup()
    (backup / "dir-mapping.json").write_text(json.dumps(rows, indent=2) + "\n")
    for src, dst, _, _ in renames:
        move_directory(run, root / src, root / dst)
        run.count("claude directories", changed=1)


def destination_groups(rows):
    """{target name: (new path, accepted paths, directory names)} — the paths a record's
    cwd may sit at or below inside those directories, and the directories to look in."""
    groups = {}
    for src, dst, old, new in rows:
        entry = groups.setdefault(dst, (new, {new}, {dst}))
        entry[1].add(old)
        entry[2].add(src)
    return groups


def check_transcript_cwd(run, transcript, accepted, new):
    """Inside a mapped directory every record's cwd is at, or below, one of the paths
    that map to it; a cwd naming another project, mapped or not, is an error."""
    with open(transcript, encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh, 1):
            if '"cwd"' not in line:
                continue
            record = parse_line(line)
            cwd = record.get("cwd") if record else None
            if cwd is None:
                continue
            if not any(cwd == a or cwd.startswith(a + "/") for a in accepted):
                raise RemapError(f"{transcript}:{i}: cwd {cwd} is not under {new} or a path that maps to it")


def check_merges(root, renames):
    """Every file the pending merges would place, checked as one set: a target that
    already exists, or that two sources both claim, is an error found before any write."""
    claimed = {}
    for src, dst, _, _ in renames:
        for f in sorted(p for p in (root / src).rglob("*") if p.is_file()):
            target = root / dst / f.relative_to(root / src)
            if target.exists():
                raise RemapError(f"{target} exists; refusing to overwrite while merging {src}")
            if claimed.setdefault(target, src) != src:
                raise RemapError(f"{target} would come from both {claimed[target]} and {src}; refusing to merge")


def move_directory(run, src, dst):
    """Merge src into dst file by file. The manifest records every directory (src itself
    and each subdirectory) with whether its counterpart under dst existed, and every
    file with its digest, so a restore can put the tree back exactly and refuse when a
    moved file has changed."""
    files = sorted(p for p in src.rglob("*") if p.is_file())
    dirs = [src] + sorted(p for p in src.rglob("*") if p.is_dir())
    for d in dirs:
        target = dst if d == src else dst / d.relative_to(src)
        run.manifest({"kind": "directory", "src": str(d), "dst": str(target), "existed": target.is_dir()})
    run.spend()
    for d in dirs:
        (dst if d == src else dst / d.relative_to(src)).mkdir(parents=True, exist_ok=True)
    for f in files:
        target = dst / f.relative_to(src)
        move_file(run, f, target)
    for d in reversed(dirs):
        d.rmdir()


def move_file(run, source, target):
    run.manifest({"kind": "file", "from": str(source), "to": str(target), "sha256": digest_file(source)})
    run.moves[str(source)] = str(target)
    os.replace(source, target)



# ---------------------------------------------------------------- Codex


def session_meta(path):
    """The first line's payload when it is a session_meta record, else {}."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        first = fh.readline()
    record = parse_line(first) if first.strip() else None
    if not isinstance(record, dict) or record.get("type") != "session_meta":
        return {}
    return record.get("payload", {})


def rollout_entries(mapping, meta):
    """Eligible path mappings; only the repository discriminator is rollout-wide."""
    url = (meta.get("git") or {}).get("repository_url")
    return [e for e in mapping.entries
            if e.plain or (e.repository_url is not None and e.repository_url == url)]


def rollout_fields(record):
    """Path fields used by rollout context and by Codex's metadata replay."""
    payload = record.get("payload", {})
    if record.get("type") in ROLLOUT_TYPES:
        yield ("payload", "cwd"), payload.get("cwd")
        roots = payload.get("workspace_roots")
        if isinstance(roots, list):
            for value in roots:
                yield ("payload", "workspace_roots"), value
    elif record.get("type") == "event_msg" and payload.get("type") == "thread_settings_applied":
        yield ("payload", "thread_settings", "cwd"), payload.get("thread_settings", {}).get("cwd")


def rollout_edit(entries):
    def edit(record):
        edits = []
        for keys, value in rollout_fields(record):
            for entry in entries:
                rel = entry.match(value)
                if rel is not None:
                    edits.append((keys, value, entry.target(rel)))
                    break
        return edits
    return edit


def rollouts(run):
    for key in ("codex_sessions", "codex_archived"):
        root = run.stores.get(key)
        if root is not None and root.is_dir():
            yield from sorted(root.rglob("*.jsonl"))


def remap_rollouts(run):
    for path in rollouts(run):
        entries = rollout_entries(run.mapping, session_meta(path))
        if not entries:
            continue
        rewrite_jsonl(run, "codex rollouts", path, rollout_edit(entries), [e.old for e in entries])


def thread_entry(run, cwd, rollout_path):
    for e in run.mapping.entries:
        if e.match(cwd) is None:
            continue
        if e.plain:
            return e
        if e.repository_url is None:
            continue
        path = pathlib.Path(rollout_path)
        if not path.exists():
            run.note(f"threads row at {cwd}: rollout {rollout_path} missing, discriminator undecidable")
            return None
        url = (session_meta(path).get("git") or {}).get("repository_url")
        if url == e.repository_url:
            return e
    return None


def remap_threads(run):
    db = run.stores["codex_db"]
    if not db.exists():
        return
    con = sqlite3.connect(db) if run.writing() else sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT id, cwd, rollout_path FROM threads").fetchall()
        updates = []
        for tid, cwd, rollout_path in rows:
            e = thread_entry(run, cwd, rollout_path)
            if e is not None:
                updates.append((e.target(e.match(cwd)), tid))
        run.count("codex threads", scanned=len(rows), matched=len(updates))
        if not updates:
            return
        if run.mode != "apply":
            run.count("codex threads", residual=len(updates))
            return
        run.ensure_backup()
        run.spend()
        with con:
            con.executemany("UPDATE threads SET cwd = ? WHERE id = ?", updates)
        run.count("codex threads", changed=len(updates))
    finally:
        con.close()


# ---------------------------------------------------------------- opencode


def remap_opencode(run):
    db = run.stores["opencode_db"]
    if not db.exists():
        return
    con = sqlite3.connect(db) if run.writing() else sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        updates = []
        for table, column in (("project", "worktree"), ("session", "directory")):
            for rid, value in con.execute(f"SELECT id, {column} FROM {table}").fetchall():
                run.count("opencode", scanned=1)
                for e in run.mapping.plain:
                    rel = e.match(value)
                    if rel is not None:
                        updates.append((table, column, e.target(rel), rid))
                        break
        run.count("opencode", matched=len(updates))
        if not updates:
            return
        if run.mode != "apply":
            run.count("opencode", residual=len(updates))
            return
        run.ensure_backup()
        run.spend()
        with con:
            for table, column, value, rid in updates:
                con.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (value, rid))
        run.count("opencode", changed=len(updates))
    finally:
        con.close()


def pi_directory(cwd):
    # Same encoding as the pinned Pi session manager's getDefaultSessionDirPath.
    path = re.sub(r"[/\\:]", "-", cwd.lstrip("/"))
    return f"--{path}--"


def pi_paths(mapping, source, cwd):
    mapped_destination = False
    for entry in mapping.plain:
        rel = entry.match(cwd)
        if rel is not None:
            return cwd, entry.target(rel)
        if cwd == entry.new or cwd.startswith(entry.new + "/"):
            old = entry.old + cwd[len(entry.new):]
            if source.parent.name in (pi_directory(old), pi_directory(cwd)):
                return old, cwd
            mapped_destination = True
    if mapped_destination:
        raise RemapError(f"{source}: session directory disagrees with its cwd")
    return None


def remap_pi(run):
    """Rewrite the header and move the session to Pi's directory for the new cwd."""
    store = "pi sessions"
    root = run.stores["pi_sessions"]
    pending = {}
    for source in pi.session_files(root):
        run.count(store, scanned=1)
        with source.open("rb") as handle:
            first = handle.readline()
        try:
            record = json.loads(first)
        except (json.JSONDecodeError, UnicodeDecodeError):
            if any(old.encode() in first for old in run.mapping.olds()):
                raise RemapError(f"{source}: malformed Pi header names an old path") from None
            continue
        cwd = record.get("cwd") if isinstance(record, dict) else None
        paths = pi_paths(run.mapping, source, cwd) if isinstance(cwd, str) else None
        if paths is None:
            continue
        header = pi.read_header(source, first)
        old, new = paths
        target = root / pi_directory(new) / source.name
        if source.parent.name not in (pi_directory(old), target.parent.name):
            raise RemapError(f"{source}: session directory disagrees with its cwd")
        if source == target and header["cwd"] == new:
            continue
        if target.parent.is_symlink() or (target.parent.exists() and not target.parent.is_dir()):
            raise RemapError(f"{target.parent}: destination directory is obstructed or linked")
        if source != target and (target.exists() or target.is_symlink()):
            raise RemapError(f"{target}: destination already exists or is linked")
        if source.is_symlink() or source.parent.is_symlink() or root.is_symlink():
            raise RemapError(f"{source}: refusing a symlinked Pi session path")
        if target in pending:
            raise RemapError(f"{target}: more than one Pi session claims the destination")
        pending[target] = source, header, new

    for target, (source, header, new) in pending.items():
        run.count(store, matched=1)
        if not run.writing():
            run.count(store, residual=1)
            continue
        if header["cwd"] != new:
            data = source.read_bytes()
            first, newline, remainder = data.partition(b"\n")
            header = {**header, "cwd": new}
            rewritten = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode()
            ending = b"\r" if first.endswith(b"\r") else b""
            run.journal(source, [(0, first)])
            atomic_write(run, source, rewritten + ending + newline + remainder)
        if source != target:
            if not target.parent.exists():
                run.manifest({"kind": "created_directory", "path": str(target.parent)})
                run.spend()
                target.parent.mkdir()
            run.spend()
            move_file(run, source, target)
        run.count(store, changed=1)


def inspect_agy(run):
    """Report affected workspaces from agy's summary DB without editing its native records."""
    path = run.stores["agy_db"]
    if not path.is_file():
        return
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        for (value,) in db.execute("SELECT workspace_uris FROM conversation_summaries"):
            run.count("agy workspaces", scanned=1)
            uris = json.loads(value) if value != "" else []
            if not isinstance(uris, list) or not all(isinstance(uri, str) for uri in uris):
                raise RemapError(f"{path}: invalid workspace_uris")
            parsed = [urlsplit(uri) for uri in uris]
            if any(entry.match(unquote(uri.path)) is not None for entry in run.mapping.plain
                   for uri in parsed if uri.scheme == "file" and uri.netloc in ("", "localhost")):
                run.count("agy workspaces", matched=1, residual=1)
    if run.rows.get("agy workspaces", {}).get("residual"):
        run.note("agy workspaces need separate relocation before applying this mapping")



# ---------------------------------------------------------------- digests, guard, verify, restore


def digest_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def digest_database(path):
    """The complete logical state: schema, then every row of every table, all columns,
    tables in name order, rows in primary-key order."""
    h = hashlib.sha256()
    con = sqlite3.connect(f"{pathlib.Path(path).absolute().as_uri()}?mode=ro", uri=True)
    try:
        for name, sql in con.execute("SELECT name, sql FROM sqlite_master ORDER BY name"):
            h.update(f"{name}\n{sql}\n".encode())
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for table in tables:
            columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
            try:
                rows = con.execute(f'SELECT rowid, * FROM "{table}" ORDER BY rowid')
            except sqlite3.OperationalError:  # WITHOUT ROWID
                rows = con.execute(f'SELECT * FROM "{table}" ORDER BY {", ".join(chr(34) + c + chr(34) for c in columns)}')
            for row in rows:
                h.update(repr(row).encode())
                h.update(b"\n")
    finally:
        con.close()
    return h.hexdigest()


def record_state(run):
    """Digests of everything the run wrote, kept beside the backup for --restore."""
    files = {}
    full_copies = {str(run.stores[key]) for key in ("claude_history", "claude_json") if key in run.stores}
    for path in sorted(run.journaled | full_copies):
        path = run.moves.get(path, path)  # a journaled transcript may have moved since
        if pathlib.Path(path).exists():
            files[path] = digest_file(path)
    dbs = {str(run.stores[k]): digest_database(run.stores[k]) for k in ("codex_db", "opencode_db") if k in run.stores and run.stores[k].exists()}
    (run.backup / "state.json").write_text(json.dumps({"files": files, "databases": dbs}, indent=2) + "\n")


def live_harnesses(proc="/proc"):
    """(pid, name) for every supported harness process. The claude daemon is
    excluded: it holds only its own log open (checked 2026-09-13 via /proc/<pid>/fd)."""
    out = []
    for entry in pathlib.Path(proc).iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            comm = (entry / "comm").read_text().strip()
        except OSError:
            continue
        name = os.path.basename(argv[0].decode(errors="replace")) if argv and argv[0] else comm
        pi_scripts = (
            b"/node_modules/.bin/pi",
            b"/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js",
            b"/node_modules/@earendil-works/pi-coding-agent/dist/cli.js",
        )
        if name == "node" and len(argv) > 1 and argv[1].endswith(pi_scripts):
            out.append((int(entry.name), "pi"))
        elif comm in HARNESSES or name in HARNESSES:
            if (comm == "claude" or name == "claude") and b"daemon" in argv[1:2]:
                continue
            out.append((int(entry.name), name or comm))
    return sorted(out)


def guard(proc="/proc"):
    live = live_harnesses(proc)
    if live:
        raise RemapError("harness processes alive: " + ", ".join(f"{n}[{p}]" for p, n in live) + "; stop them and rerun")


def apply(run, *, preflight=True):
    """Every store, in a fixed order. An apply is preceded by a dry pass over the same
    mapping and home: every refusal the stores can raise (collisions, merges that would
    overwrite, a cwd outside its directory, undeclared damage) fires there, before
    anything is written, so a refused apply leaves the stores untouched."""
    run.mapping.check_tolerated()
    if run.mode == "apply" and preflight:
        dry = Run(run.mapping, run.home, "dry", paths=run.stores, name=run.name)
        apply(dry)
        run.notes.extend(n for n in dry.notes if n not in run.notes)
    if "claude_projects" in run.stores:
        remap_claude_directories(run)
        history = run.stores["claude_history"]
        if history.exists():
            rewrite_jsonl(run, "claude history", history, history_edit(run.mapping), run.mapping.olds())
        remap_claude_json(run)
    if "codex_sessions" in run.stores:
        remap_rollouts(run)
        remap_threads(run)
    if "opencode_db" in run.stores:
        remap_opencode(run)
    if "pi_sessions" in run.stores:
        remap_pi(run)
    if "agy_db" in run.stores:
        inspect_agy(run)
    if run.mode == "apply" and run.backup is not None:
        record_state(run)


def verify(run):
    """Everything --apply should have left behind, read back; failures are RemapError."""
    problems = []
    run.mode = "verify"
    apply(run)
    for store, row in run.rows.items():
        if row["residual"]:
            problems.append(f"{store}: {row['residual']} records still at an old path")
    def under(value, entries=run.mapping.entries):
        return isinstance(value, str) and any(value == p or value.startswith(p + "/") for e in entries for p in (e.old, e.new))

    def stale(value, meta):
        """Whether a path field still names an old path the mapping should have moved."""
        for e in run.mapping.entries:
            if e.match(value) is None:
                continue
            if e.plain or (e.repository_url is not None and e.repository_url == (meta.get("git") or {}).get("repository_url")):
                return True
        return False

    root = run.stores.get("claude_projects")
    if root is not None and root.is_dir():
        groups = destination_groups(directory_mapping(run))
        for d in sorted(root.iterdir()):
            group = groups.get(d.name)
            for transcript in sorted(d.glob("*.jsonl")):
                with open(transcript, encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh, 1):
                        if not line.strip():
                            continue
                        record = parse_line(line)
                        if record is None:
                            if '"cwd"' in line:
                                problems.append(f"{transcript}:{i}: not JSON")
                            continue
                        for keys, value in claude_transcript_fields(record):
                            if keys != ("cwd",) and stale(value, {}):
                                problems.append(f"{transcript}:{i}: {'.'.join(keys)} {value} still at an old path")
                        cwd = record.get("cwd")
                        if not cwd:
                            continue
                        if stale(cwd, {}):
                            problems.append(f"{transcript}:{i}: cwd {cwd} still at an old path")
                        if group is not None and not (cwd == group[0] or cwd.startswith(group[0] + "/")):
                            problems.append(f"{transcript}:{i}: cwd {cwd} is not under {group[0]}")
    for path in rollouts(run):
        meta = session_meta(path)
        with open(path, encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                record = parse_line(line)
                if record is None:
                    if run.mapping.tolerates(path, i, line.rstrip("\n").encode("utf-8", errors="replace")):
                        run.note(f"{path}:{i}: known torn line")
                    elif any(o in line for o in run.mapping.olds()):
                        problems.append(f"{path}:{i}: not JSON and names an old path")
                    continue
                for _, value in rollout_fields(record):
                    if stale(value, meta):
                        problems.append(f"{path}:{i}: {value} still at an old path")
    db = run.stores.get("codex_db")
    if db is not None and db.exists():
        con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
        for tid, cwd, rollout_path in con.execute("SELECT id, cwd, rollout_path FROM threads"):
            if under(cwd) and pathlib.Path(rollout_path).exists():
                meta_cwd = session_meta(pathlib.Path(rollout_path)).get("cwd")
                if meta_cwd != cwd:
                    problems.append(f"threads {tid}: cwd {cwd} but rollout says {meta_cwd}")
        con.close()
    db = run.stores.get("opencode_db")
    if db is not None and db.exists():
        con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
        for sid, directory, worktree in con.execute(
            "SELECT s.id, s.directory, p.worktree FROM session s JOIN project p ON p.id = s.project_id"
        ):
            if under(directory) and not (directory == worktree or directory.startswith(worktree + "/")):
                problems.append(f"opencode session {sid}: directory {directory} outside project {worktree}")
        con.close()
    if problems:
        raise RemapError("verify failed:\n  " + "\n  ".join(problems))


def check_restore(backup):
    state = json.loads((backup / "state.json").read_text())
    differences = []
    for path, digest in state["files"].items():
        if not pathlib.Path(path).exists() or digest_file(path) != digest:
            differences.append(path)
    for path, digest in state["databases"].items():
        if not pathlib.Path(path).exists() or digest_database(path) != digest:
            differences.append(path)
    if differences:
        raise RemapError("stores written since the backup; restore by hand from " + str(backup) + ":\n  " + "\n  ".join(differences))
    manifest = backup / "manifest.jsonl"
    records = [json.loads(l) for l in manifest.read_text().splitlines() if l.strip()] if manifest.exists() else []
    recreated_dirs = {pathlib.Path(rec["src"]) for rec in records if rec["kind"] == "directory"}
    for rec in records:  # the whole manifest is checked before anything moves
        if rec["kind"] == "file":
            to, source = pathlib.Path(rec["to"]), pathlib.Path(rec["from"])
            if not to.is_file():
                differences.append(f"{to}: moved file missing")
            elif digest_file(to) != rec["sha256"]:
                differences.append(f"{to}: moved file changed since the run")
            if source.exists() or source.is_symlink():
                differences.append(f"{source}: original path occupied since the run")
            if source.parent not in recreated_dirs and (not source.parent.is_dir() or source.parent.is_symlink()):
                differences.append(f"{source.parent}: original parent missing, obstructed or linked")
        elif rec["kind"] == "directory":
            source = pathlib.Path(rec["src"])
            if source.exists() or source.is_symlink():
                differences.append(f"{source}: original directory recreated since the run")
    if differences:
        raise RemapError("stores written since the backup; restore by hand from " + str(backup) + ":\n  " + "\n  ".join(differences))
    return records


def restore(run, backup, *, checked=None):
    backup = pathlib.Path(backup)
    records = check_restore(backup) if checked is None else checked
    for rec in records:  # directories first (deepest last), then files, so the journal finds its paths
        if rec["kind"] == "directory":
            run.spend()
            pathlib.Path(rec["src"]).mkdir(parents=True, exist_ok=True)
    for rec in reversed(records):
        if rec["kind"] == "file":
            run.spend()
            os.replace(rec["to"], rec["from"])
    for rec in reversed(records):  # created destination directories go, deepest first
        if rec["kind"] == "directory" and not rec["existed"]:
            dst = pathlib.Path(rec["dst"])
            if dst.is_dir() and not any(dst.iterdir()):
                dst.rmdir()
    for rec in reversed(records):
        if rec["kind"] == "created_directory":
            directory = pathlib.Path(rec["path"])
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
    journal = backup / "journal.jsonl"
    if journal.exists():
        by_path = {}
        with open(journal, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                by_path.setdefault(rec["path"], {})[rec["line"]] = rec["orig"]
        for path, originals in by_path.items():
            lines = pathlib.Path(path).read_bytes().split(b"\n")
            for index, orig in originals.items():
                lines[index] = orig.encode("utf-8")
            atomic_write(run, pathlib.Path(path), b"\n".join(lines))
    for key in ("claude_history", "claude_json"):
        if key not in run.stores:
            continue
        src = backup / run.stores[key].name
        if src.exists():
            run.spend()
            shutil.copy2(src, run.stores[key])
    for key, name in (("codex_db", "codex-state.sqlite"), ("opencode_db", "opencode.sqlite")):
        src = backup / name
        if key in run.stores and src.exists():
            run.spend()
            backup_database(src, run.stores[key])


# ---------------------------------------------------------------- CLI


def report(run, *, width=100):
    labels = ("store", "scanned", "matched", "changed", "residual")
    rows = [(store, *(str(row[label]) for label in labels[1:]))
            for store, row in run.rows.items()]
    sizes = [max(map(len, cells)) for cells in zip(labels, *rows)]
    out = ["Stores"]
    if sum(sizes) + 2 * (len(sizes) - 1) <= width:
        out.append("  ".join(label.ljust(size) for label, size in zip(labels, sizes)).rstrip())
        for store, *counts in rows:
            out.append("  ".join([store.ljust(sizes[0]),
                                  *(count.rjust(size) for count, size in zip(counts, sizes[1:]))]))
    else:
        for store, *counts in rows:
            out.extend(("", store))
            line = ""
            for label, count in zip(labels[1:], counts):
                field = f"{label}: {count}"
                if line and len(line) + 2 + len(field) > width:
                    out.append(line)
                    line = ""
                line = f"{line}  {field}" if line else f"  {field}"
            out.append(line)
    if run.notes or run.backup is not None:
        out.extend(("", "Notes"))
        for note in run.notes:
            out.extend(textwrap.wrap(note, width=width, initial_indent="  ", subsequent_indent="  ",
                                     break_long_words=False, break_on_hyphens=False))
        if run.backup is not None:
            out.extend(textwrap.wrap(f"backup: {run.backup}", width=width, initial_indent="  ",
                                     subsequent_indent="  ", break_long_words=False, break_on_hyphens=False))
    return "\n".join(out)
