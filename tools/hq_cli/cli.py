"""The `hq` entry point: `hq sessions` lists recent sessions across harness homes (`-i` picks one
and resumes it); `hq pause` and `hq usage` dispatch to their own modules."""
import argparse
import os
import re
import select
import shutil
import socket
import stat
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import harness_stores
from harness_stores import Session, SourceError

from . import color, homes, launch, pause, projects, quiesce, remap, task_sessions, usage

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "hq.toml"
LABEL_WIDTH = 60
MISSING = " (cwd missing)"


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
    listing = commands.add_parser(
        "sessions", help="list recent agent sessions; -i resumes one",
        description="Recent Claude Code, Codex, agy, pi, Crush and OpenCode sessions across personal and work homes, newest first.")
    listing.add_argument("-i", "--interactive", action="store_true",
                         help="pick a session (fzf when on PATH, else a numbered prompt) and resume it")
    listing.add_argument("--harness", choices=tuple(adapter.alias for adapter in harness_stores.ADAPTERS))
    listing.add_argument("--home", choices=("personal", "work"))
    listing.add_argument("--here", action="store_true",
                         help="only sessions whose cwd is in this checkout or one of its worktrees")
    listing.add_argument("--task", metavar="TASK_ID",
                         help="only sessions referenced by a tasks record (claim, park, or stamped notes)")
    listing.add_argument("--archived", action="store_true", help="include archived Codex and OpenCode sessions")
    listing.add_argument("-n", "--limit", type=positive, default=20, help="rows to show (default 20)")
    listing.add_argument("--color", choices=("auto", "always", "never"), default="auto",
                         help="colour classes and age: auto (when stdout is a terminal and NO_COLOR "
                              "is unset), always, or never")
    pause.add_parser(commands)
    usage.add_parser(commands)
    homes.add_parser(commands)
    quiesce.add_parser(commands)
    remap.add_parser(commands)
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


def collect(args, user_home: Path):
    """Rows to show, sorted newest first, and the footer line describing the rest."""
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

    def count(harness: str, reason: str) -> int:
        return sum(1 for s in found if s.home.harness == harness and s.excluded == reason)

    parts = [f"{min(len(listed), args.limit)} of {len(listed)} shown"]
    for adapter in adapters:
        segment = adapter.notes_segment(notes.get(adapter.alias, {}))
        if segment:
            parts.append(segment)
    excluded = [f"{adapter.alias} " + ", ".join(f"{count(adapter.alias, reason)} {reason}"
                                                for reason in adapter.exclusion_reasons)
                for adapter in adapters if adapter.exclusion_reasons]
    if excluded:
        parts.append("excluded: " + "; ".join(excluded))
    if absent:
        parts.append("absent: " + ", ".join(absent))
    return listed[:args.limit], " · ".join(parts)


def age(recency_ms: int, now_ms: int) -> str:
    seconds = max(0, (now_ms - recency_ms) // 1000)
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86_400:
        return f"{seconds // 3600}h"
    if seconds < 30 * 86_400:
        return f"{seconds // 86_400}d"
    try:
        return datetime.fromtimestamp(recency_ms / 1000).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "unknown"


def tilde(path: str, user_home: Path) -> str:
    home = str(user_home)
    return "~" + path[len(home):] if inside(path, home) else path


def printable(text: str) -> str:
    """C0 and C1 controls and lone surrogates (from \\udcXX escapes in a source's JSON) as
    `?`: a control could break the row or drive the terminal, and no UTF-8 stream takes a
    lone surrogate. One character for one, so widths hold."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", text).encode("utf-8", "replace").decode()


def label(text: str) -> str:
    flat = printable(re.sub(r"\s+", " ", text).strip())
    return flat if len(flat) <= LABEL_WIDTH else flat[:LABEL_WIDTH - 1] + "…"


def place_parts(cwd: str, place: projects.Place | None, user_home: Path,
                painter: color.Painter) -> list[tuple[str, tuple[str, ...]]]:
    """Where a session ran, as (text, SGR params) parts: `prefix` in its project's colour,
    `prefix@worktree` with the worktree dimmed, then any `/relpath`; the shortened path
    outside every project."""
    if place is None:
        return [(printable(tilde(cwd, user_home)), ())]
    parts = [(place.prefix, (painter.fg(place.colour),) if place.colour else ())]
    if place.worktree:   # worktree and relpath repeat the cwd's own directory names
        parts.append(("@" + printable(place.worktree), (color.DIM,)))
    if place.relpath:
        parts.append(("/" + printable(place.relpath), ()))
    return parts


def format_rows(shown: list[Session], places: dict[str, projects.Place | None], user_home: Path,
                painter: color.Painter, *, width: int | None = 100, picker=False) -> list[str]:
    """One line per session. Cells are padded outside their colour codes, so a painted line
    with the codes stripped is the plain line."""
    for s in shown:
        if s.cwd is None:   # an adapter excludes these ("no workspace"); one listed is a bug
            raise UsageError(f"{s.home.harness} session {s.id} has no workspace and cannot be listed")
    now_ms = int(time.time() * 1000)
    parts = [place_parts(s.cwd, places[s.cwd], user_home, painter) for s in shown]
    missing = [not os.path.isdir(s.cwd) for s in shown]
    plain = ["".join(text for text, _ in row_parts) + (MISSING if gone else "")
             for row_parts, gone in zip(parts, missing)]
    place_width = max(map(color.display_width, plain), default=0)
    lines = []
    for s, row_parts, gone, place in zip(shown, parts, missing, plain):
        row = (color.DIM,) if s.archived else ()
        seconds = max(0, (now_ms - s.recency_ms) / 1000)
        when = age(s.recency_ms, now_ms)
        kind = (color.BOLD, painter.fg(color.WORK)) if s.home.kind == "work" else ()
        faded = (color.DIM,) if gone or s.archived else ()
        cwd = "".join(painter.paint(text, *dict.fromkeys(faded + params)) for text, params in row_parts)
        if gone:
            cwd += " " + painter.paint(MISSING.strip(), *row, *painter.role("alert"))
        adapter = harness_stores.by_alias(s.home.harness)
        harness = (painter.fg(adapter.colour),) if adapter.colour else ()
        cells = [
            painter.paint(s.home.harness, *row, *harness) + pad(s.home.harness, 6),
            painter.paint(s.home.kind, *row, *kind) + pad(s.home.kind, 8),
            painter.paint(printable(adapter.short_id(s.id)), *row, color.DIM),
            pad(when, 10) + painter.paint(when, *row, painter.age(seconds)),
            cwd + pad(place, place_width),
            painter.paint(label(s.label), *row),
        ]
        line = "  ".join(cells).rstrip()
        if width is None or color.display_width(line) <= width:
            lines.append(line)
            continue
        identity = color.pack_fields([cell.strip() for cell in cells[:3]], width)
        if not picker:
            details = color.pack_fields([cell.strip() for cell in cells[3:]], width, indent="  ")
            lines.append("\n".join([identity[0], *("  " + part for part in identity[1:]), *details]))
            continue
        details = [f"  age: {cells[3].strip()}", f"  cwd: {cwd}"]
        if label_text := label(s.label):
            detail = "  label:"
            for word in label_text.split():
                if color.display_width(f"{detail} {word}") > width:
                    details.append(painter.paint(detail, *row))
                    detail = f"    {word}"
                else:
                    detail = f"{detail} {word}"
            details.append(painter.paint(detail, *row))
        lines.append("\n".join([*identity, *details]))
    return lines


def pad(text: str, width: int) -> str:
    return " " * (width - color.display_width(text))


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


def sessions_command(args) -> int:
    user_home = Path.home()
    config = Path(os.environ.get("HQ_CONFIG", DEFAULT_CONFIG))
    flags = launch.load_flags(config) if args.interactive else None
    painter = color.painter(args.color, sys.stdout.isatty(), dict(os.environ))
    if args.task is not None:
        keep = here_filter(checkout_roots(os.getcwd())) if args.here else (lambda session: True)
        shown, footer = task_sessions.collect(args, user_home, keep)
    else:
        shown, footer = collect(args, user_home)
    places, unresolved = projects.resolve(sorted({s.cwd for s in shown}))
    if unresolved:
        footer += f" · unresolved cwds: {unresolved}"
    width = shutil.get_terminal_size((100, 0)).columns
    if args.interactive:
        width = max(1, width - 5)
    lines = format_rows(shown, places, user_home, painter, width=width, picker=args.interactive)
    if not args.interactive:
        for line in lines:
            print(line)
        print(painter.paint(footer, color.DIM))
        return 0
    if not shown:
        raise UsageError(f"no sessions to pick ({footer})")
    chosen = pick(lines, painter.paint(footer, color.DIM), painter.depth is not None)
    if broken(sys.stdout) or broken(sys.stderr):   # fzf writes neither: a dead one shows only here
        raise BrokenPipeError("output closed before the launch")
    launch.launch(shown[chosen], flags, config)
    return 0   # not reached: launch replaces this process


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    if args.command == "pause":
        return pause.run(args)
    if args.command == "usage":
        return usage.run(args, Path.home(), dict(os.environ))
    if args.command == "remap":
        return remap.run(args)
    if args.command == "quiesce":
        return quiesce.run(args, dict(os.environ))
    try:
        code = homes.run(Path.home()) if args.command == "homes" else sessions_command(args)
        sys.stdout.flush()   # inside the try: a short listing is otherwise written at exit
        return code
    except (UsageError, SourceError, projects.ProjectError, launch.LaunchError,
            homes.RegistryError, task_sessions.TaskSessionError) as error:
        silence_broken()   # rows already printed into a closed pipe would fail the exit flush
        print(f"hq: {error}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        if not silence_broken():
            raise   # neither output is a closed pipe: not the reader going away
        if args.command == "sessions" and args.interactive:
            print("hq: output closed before the launch; nothing launched", file=sys.stderr)
            return 1
        return 0   # the reader (`| head`) closed early: stop quietly, as other listing tools do
