"""The `hq` entry point: it parses every command and applies the shared output controls.
`hq sessions` lists recent sessions across harness homes (`-i` picks one and resumes it);
the other commands dispatch to their own modules."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import select
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import harness_stores
from harness_stores import Session, SourceError

from . import (
    homes, launch, links, listing, output, pause, projects, quiesce, remap, task_sessions, usage,
)
from .selection import Selection

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "hq.toml"
# What a command prints when neither a flag nor HQ_FORMAT says. pause and quiesce answer in
# text that agents read and the global instructions quote; remap has only text.
DEFAULT_OUTPUT = {"sessions": "json", "usage": "json", "homes": "json",
                  "pause": "pretty", "quiesce": "pretty", "remap": "pretty"}


class UsageError(Exception):
    pass


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="hq", description="A command line over the harness homes.")
    commands = top.add_subparsers(dest="command", required=True)
    recent = commands.add_parser(
        "sessions", help="list recent agent sessions; -i resumes one",
        description="Recent Claude Code, Codex, agy, pi, Crush and OpenCode sessions across personal and work homes, newest first.")
    recent.add_argument("-i", "--interactive", action="store_true",
                        help="pick a session (fzf when on PATH, else a numbered prompt) and resume it")
    recent.add_argument("--harness", choices=tuple(adapter.alias for adapter in harness_stores.ADAPTERS))
    recent.add_argument("--home", choices=("personal", "work"))
    recent.add_argument("--here", action="store_true",
                        help="only sessions whose cwd is in this checkout or one of its worktrees")
    recent.add_argument("--task", metavar="TASK_ID",
                        help="only sessions referenced by a tasks record (claim, park, or stamped notes)")
    recent.add_argument("--archived", action="store_true", help="include archived Codex and OpenCode sessions")
    recent.add_argument("-n", "--limit", type=positive, default=20, help="rows to show (default 20)")
    recent.add_argument("--show-home", action="store_true",
                        help="add a column with each session's home, personal or work")
    pause.add_parser(commands)
    usage.add_parser(commands)
    homes.add_parser(commands)
    quiesce.add_parser(commands)
    remap.add_parser(commands)
    output.add_flags(top)
    return top


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def checkout_roots(cwd: str) -> set[str]:
    """Every worktree of the checkout holding cwd, as recorded and resolved, plus the
    resolved `.worktrees/` directory, so a removed worktree's sessions still match."""
    result = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=cwd,
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise UsageError(f"--here needs a git checkout: {result.stderr.strip()}")
    paths = [line[len("worktree "):] for line in result.stdout.splitlines() if line.startswith("worktree ")]
    roots = set(paths) | {os.path.realpath(path) for path in paths}
    roots.add(os.path.realpath(os.path.join(paths[0], ".worktrees")))
    return roots


def here_filter(roots: set[str]):
    def keep(session: Session) -> bool:
        if session.cwd is None:
            return False
        candidates = {os.path.normpath(session.cwd), os.path.realpath(session.cwd)}
        return any(inside(path, root) for path in candidates for root in roots)
    return keep


def collect(args, user_home: Path) -> Selection:
    """Sessions to show, newest first, and what the stores held beyond them."""
    chosen = [home for home in harness_stores.homes(user_home)
              if (args.harness is None or home.harness == args.harness)
              and (args.home is None or home.kind == args.home)]
    keep = here_filter(checkout_roots(os.getcwd())) if args.here else (lambda session: True)
    present, absent = [], []
    for home in chosen:
        if harness_stores.by_alias(home.harness).home_available(home):
            present.append(home)
        else:
            absent.append(home.name)
    found: list[Session] = []
    notes: dict[str, dict[str, int]] = {}
    for home in present:
        read, home_notes = harness_stores.by_alias(home.harness).list_sessions(home, args.archived)
        for key, value in home_notes.items():
            notes.setdefault(home.harness, {}).setdefault(key, 0)
            notes[home.harness][key] += value
        found.extend(session for session in read if keep(session))
    listed = sorted((s for s in found if s.excluded is None), key=lambda s: s.recency_ms, reverse=True)
    harnesses = {home.harness for home in present}
    adapters = [adapter for adapter in harness_stores.ADAPTERS if adapter.alias in harnesses]

    excluded = {adapter.alias: {reason: sum(1 for s in found if s.home.harness == adapter.alias
                                            and s.excluded == reason) for reason in adapter.exclusion_reasons}
                for adapter in adapters if adapter.exclusion_reasons}
    parts = [f"{min(len(listed), args.limit)} of {len(listed)} shown"]
    for adapter in adapters:   # a person reads only the counts that say something was left out
        skipped = notes.get(adapter.alias, {})
        if any(skipped.values()) and (segment := adapter.notes_segment(skipped)):
            parts.append(segment)
    reasons = [f"{alias} " + ", ".join(f"{count} {reason}" for reason, count in counts.items() if count)
               for alias, counts in excluded.items() if any(counts.values())]
    if reasons:
        parts.append("excluded: " + "; ".join(reasons))
    if absent:
        parts.append("absent: " + ", ".join(absent))
    return Selection(listed[:args.limit], len(listed),
                     {"skipped": notes, "excluded": excluded, "absent": absent}, parts)


def pick(lines: list[str], footer: str, painted: bool) -> int:
    """The 0-based index of the chosen row."""
    fzf = shutil.which("fzf")
    if fzf:
        multiline = any("\n" in line for line in lines)
        separator = "\0" if multiline else "\n"
        numbered = "".join(f"{n}\t{line}{separator}" for n, line in enumerate(lines, 1))
        result = subprocess.run([fzf, "--delimiter=\t", "--with-nth=2..", "--no-sort", "--header", footer,
                                 "--prompt", "session> ", *(["--ansi"] if painted else []),
                                 *(["--read0"] if multiline else [])],
                                input=numbered, stdout=subprocess.PIPE, text=True)
        if result.returncode in (1, 130):
            raise UsageError("no session picked")
        if result.returncode != 0:
            raise UsageError(f"fzf exited {result.returncode}")
        answer = result.stdout.split("\t", 1)[0]
    else:
        for n, line in enumerate(lines, 1):
            print(f"{n:>3}  " + line.replace("\n", "\n     "))
        print(footer)
        print("session number: ", end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline().strip()
    if not (answer.isdigit() and 1 <= int(answer) <= len(lines)):
        raise UsageError(f"no session picked: expected 1-{len(lines)}, got {answer!r}")
    return int(answer) - 1


def broken(stream) -> bool:
    """Whether the stream's reader has gone: poll reports POLLERR on a pipe without a reader
    and POLLHUP on a socket whose peer closed (a pipe's write end never reports POLLHUP).
    A stream socket whose peer only shut down reading shows poll nothing, so it is probed."""
    poller = select.poll()
    poller.register(stream.fileno(), 0)
    if any(event & (select.POLLERR | select.POLLHUP) for _, event in poller.poll(0)):
        return True
    return stat.S_ISSOCK(os.fstat(stream.fileno()).st_mode) and reader_shut(stream.fileno())


def reader_shut(fd: int) -> bool:
    """Whether a stream socket's peer shut down reading: a zero-length send carries no data
    and fails with EPIPE only then. Other socket types are not probed, since a zero-length
    datagram is a message."""
    with socket.socket(fileno=os.dup(fd)) as sock:
        if sock.type != socket.SOCK_STREAM:
            return False
        try:
            sock.send(b"", socket.MSG_DONTWAIT | socket.MSG_NOSIGNAL)
        except BrokenPipeError:
            return True
    return False


def silence_broken() -> bool:
    """Point each closed output at /dev/null, so later writes and the exit flush cannot
    raise; the other output keeps what it holds. Whether any output was closed."""
    closed = [stream for stream in (sys.stdout, sys.stderr) if stream is not None and broken(stream)]
    for stream in closed:
        os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
    return bool(closed)


WORKTREE_NAME = re.compile(r"/\.worktrees/([^/]+)")


def entries(shown: list[Session], index: links.Index) -> tuple[list[listing.Entry], int]:
    """Each session with its project and task, and how many cwds tasks could not resolve."""
    for s in shown:
        if s.cwd is None:   # an adapter excludes these ("no workspace"); one listed is a bug
            raise UsageError(f"{s.home.harness} session {s.id} has no workspace and cannot be listed")
    # One id per prefix is enough to learn the colour of a task from another project. The
    # worktree is not known before the call that also answers for colours, so its name is read
    # from the cwd here; an id asked for in vain only adds a colour.
    named = {s.cwd: found[1] if (found := WORKTREE_NAME.search(s.cwd)) else None for s in shown}
    asked = {link.prefix: link.id for s in shown for worktree in (None, named[s.cwd])
             if (link := index.link(s, worktree))}
    places, unresolved, found = projects.resolve(sorted({s.cwd for s in shown}), sorted(asked.values()))
    colours = {place.prefix: place.colour for place in places.values() if place}
    colours |= {prefix: found.get(task_id) for prefix, task_id in asked.items()}
    rows = []
    for s in shown:
        place = places[s.cwd]
        task = index.link(s, place.worktree if place else None)
        rows.append(listing.Entry(s, place, task, colours.get(task.prefix) if task else None,
                                  not os.path.isdir(s.cwd)))
    return rows, unresolved


def sessions_command(args, as_json: bool) -> int:
    user_home, env = Path.home(), dict(os.environ)
    config = Path(os.environ.get("HQ_CONFIG", DEFAULT_CONFIG))
    flags = launch.load_flags(config) if args.interactive else None
    painter = output.painter(args, env, sys.stdout.isatty())
    sizing = not as_json and not args.interactive and output.text_sizing(env, sys.stdout.isatty(), painter)
    with ThreadPoolExecutor(max_workers=2) as pool:   # the task reads run beside the store reads
        index = pool.submit(links.fetch)
        totals = pool.submit(projects.totals) if sizing else None
        if args.task is not None:
            keep = here_filter(checkout_roots(os.getcwd())) if args.here else (lambda session: True)
            chosen = task_sessions.collect(args, user_home, keep)
        else:
            chosen = collect(args, user_home)
        # An empty listing shows no project or task, so it does not depend on the reads.
        rows, unresolved = entries(chosen.sessions, index.result()) if chosen.sessions else ([], 0)
        warnings = index.result().warnings if chosen.sessions else []
    if as_json:
        print(json.dumps({"sessions": [listing.record(row) for row in rows], "total": chosen.total,
                          "unresolved_cwds": unresolved, "warnings": warnings, **chosen.coverage}))
        return 0
    notes = chosen.notes + ([f"unresolved cwds: {unresolved}"] if unresolved else [])
    if warnings:
        notes.append(f"task links may be missing: tasks list gave {len(warnings)} "
                     f"warning{'s' if len(warnings) > 1 else ''} (see --json)")
    width = output.terminal_width()
    if args.interactive:
        width = max(1, width - 5)
    heading, items = listing.render(rows, painter, user_home=user_home, now_ms=int(time.time() * 1000), width=width,
                                    homes=args.show_home, totals=totals.result() if totals and rows else None)
    footer = listing.footer(notes, width, painter)
    if not args.interactive:
        for text in [*heading, *items, *([""] if items else []), *footer]:
            print(text)
        return 0
    if not items:
        raise UsageError(f"no sessions to pick ({' · '.join(notes)})")
    chosen_row = pick(items, "\n".join(footer), painter.depth is not None)
    if broken(sys.stdout) or broken(sys.stderr):   # fzf writes neither: a dead one shows only here
        raise BrokenPipeError("output closed before the launch")
    launch.launch(chosen.sessions[chosen_row], flags, config)
    return 0   # not reached: launch replaces this process


ERROR_KINDS = {SourceError: "session_store", projects.ProjectError: "tasks_read", launch.LaunchError: "launch",
               homes.RegistryError: "home_registry", task_sessions.TaskSessionError: "task_sessions",
               UsageError: "invalid_request"}


def main(argv: list[str]) -> int:
    top = parser()
    if not argv:
        top.print_help(sys.stderr)
        return 2
    args = top.parse_args(argv)
    if args.json and args.pretty:
        top.error("--json and --pretty are mutually exclusive")
    if args.json and args.command == "remap":
        top.error("remap has no JSON output")
    interactive = args.command == "sessions" and args.interactive
    if args.json and interactive:
        top.error("sessions -i picks a row for a person and has no JSON output")
    try:
        output.check(os.environ)
    except output.OutputError as error:
        top.error(str(error))
    as_json = not interactive and output.wants_json(args, os.environ, DEFAULT_OUTPUT[args.command])
    if args.command == "pause":
        args.json = as_json
        return pause.run(args)
    if args.command == "usage":
        return usage.run(args, Path.home(), dict(os.environ))
    if args.command == "remap":
        return remap.run(args)
    if args.command == "quiesce":
        args.json = as_json
        return quiesce.run(args, dict(os.environ))
    try:
        code = homes.run(args, Path.home(), dict(os.environ)) if args.command == "homes" else sessions_command(
            args, as_json)
        sys.stdout.flush()   # inside the try: a short listing is otherwise written at exit
        return code
    except tuple(ERROR_KINDS) as error:
        silence_broken()   # rows already printed into a closed pipe would fail the exit flush
        output.fail(str(error), next(kind for cls, kind in ERROR_KINDS.items() if isinstance(error, cls)), as_json)
        return 1
    except BrokenPipeError:
        if not silence_broken():
            raise   # neither output is a closed pipe: not the reader going away
        if interactive:
            print("hq: output closed before the launch; nothing launched", file=sys.stderr)
            return 1
        return 0   # the reader (`| head`) closed early: stop quietly, as other listing tools do
