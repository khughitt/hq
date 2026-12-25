"""How `hq sessions` shows its rows: JSON records, and the pretty listing led by project."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import textwrap

import harness_stores
from harness_stores import Session

from . import color
from .links import TaskLink
from .projects import Place
from .table import GAP, Cell, clip, clip_parts, column_widths, line

__all__ = ["Entry", "age", "footer", "record", "render"]

PATH_WIDTH = 24        # a cwd outside every project keeps this many cells of its tail
ONE_LINE_ROOM = 60     # cells a title and a prompt need to share the row; fewer gives the prompt its own line
SIZED_ROOM = 16        # cells left for a title beside a scaled name; fewer keeps names at normal size
INDENT = "  "


@dataclass(frozen=True)
class Entry:
    session: Session
    place: Place | None
    task: TaskLink | None
    task_colour: color.Colour | None
    cwd_missing: bool


def _stamp(recency_ms: int) -> str | None:
    try:
        moment = datetime.fromtimestamp(recency_ms / 1000, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def record(entry: Entry) -> dict:
    """One session for `--json`; `updated` is null for a recency outside the calendar."""
    session, place, task = entry.session, entry.place, entry.task
    return {
        "project": place.prefix if place else None,
        "worktree": place.worktree if place else None,
        "relpath": place.relpath if place else None,
        "harness": harness_stores.by_alias(session.home.harness).slug,
        "home": session.home.name,
        "profile": session.home.kind,
        "id": session.id,
        "updated": _stamp(session.recency_ms),
        "archived": session.archived,
        "cwd": session.cwd,
        "cwd_missing": entry.cwd_missing,
        "transcript": str(session.transcript),
        "task": {"id": task.id, "title": task.title, "tldr": task.tldr, "status": task.status,
                 "via": task.via} if task else None,
        "prompt": session.label,
    }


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


def printable(text: str) -> str:
    """C0 and C1 controls and lone surrogates (from \\udcXX escapes in a source's JSON) as
    `?`: a control could break the row or drive the terminal, and no UTF-8 stream takes a
    lone surrogate. One character for one, so widths hold."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", text).encode("utf-8", "replace").decode()


def _flat(text: str) -> str:
    return printable(re.sub(r"\s+", " ", text).strip())


def _short_path(cwd: str, user_home: Path) -> str:
    """A cwd outside every project: `~` for the home, and the tail of a long path."""
    home = str(user_home)
    path = printable("~" + cwd[len(home):] if cwd == home or cwd.startswith(home + "/") else cwd)
    if color.display_width(path) <= PATH_WIDTH:
        return path
    parts = path.split("/")
    while len(parts) > 1 and color.display_width("…/" + "/".join(parts)) > PATH_WIDTH:
        parts.pop(0)
    return clip("…/" + "/".join(parts), PATH_WIDTH)


def _cells(entry: Entry, user_home: Path, painter: color.Painter, now_ms: int, *, homes: bool,
           tasks: bool) -> list[Cell]:
    """The aligned columns, up to and including the task id."""
    session, place, task = entry.session, entry.place, entry.task
    row = (color.DIM,) if session.archived else ()
    hue = place.colour if place else None
    faded = (color.DIM,) if entry.cwd_missing or session.archived else ()
    adapter = harness_stores.by_alias(session.home.harness)
    seconds = max(0, (now_ms - session.recency_ms) / 1000)
    cells = [
        Cell(place.prefix if place else _short_path(session.cwd, user_home),
             faded + ((painter.fg(hue),) if hue else ())),
        Cell(session.home.harness, row + ((painter.fg(adapter.colour),) if adapter.colour else ())),
    ]
    if homes:
        work = (color.BOLD, painter.fg(color.WORK)) if session.home.kind == "work" else ()
        cells.append(Cell(session.home.kind, row + work))
    cells += [
        Cell(printable(adapter.short_id(session.id)), (color.DIM,)),
        Cell(age(session.recency_ms, now_ms), row + (painter.age(seconds, hue),), right=True),
    ]
    if tasks:
        shade = (painter.fg(entry.task_colour),) if entry.task_colour else ()
        cells.append(Cell(task.id, row + shade) if task else Cell(""))
    return cells


def _prompt(entry: Entry, painter: color.Painter) -> list[Cell]:
    """The prompt, after what the project column leaves out: a missing cwd, and where in the
    project the session ran."""
    row = (color.DIM,) if entry.session.archived else ()
    parts = []
    if entry.cwd_missing:
        parts.append(Cell("(cwd missing)", row + painter.role("alert")))
    if place := entry.place:
        where = (f"@{place.worktree}" if place.worktree else "") + (f"/{place.relpath}" if place.relpath else "")
        if where:
            parts.append(Cell(printable(where), (color.DIM,)))
    if text := _flat(entry.session.label):
        parts.append(Cell(text, row))
    return parts


def _paint(parts: list[Cell], painter: color.Painter) -> str:
    return " ".join(painter.paint(part.text, *part.params) for part in parts)


def render(entries: list[Entry], painter: color.Painter, *, user_home: Path, now_ms: int, width: int,
           homes: bool = False, totals: dict[str, int] | None = None) -> tuple[list[str], list[str]]:
    """The heading lines, and one string per session. Every session in a listing has the same
    layout: one line where a task title and a prompt fit beside the columns, else the prompt on
    a second line. `totals` (tasks per project) scales project names over both lines."""
    if not entries:
        return [], []
    tasks = any(entry.task for entry in entries)
    names = ["project", "harness", *(["home"] if homes else []), "session", "time", *(["task"] if tasks else [])]
    head = [Cell(name, (color.DIM,)) for name in names]
    rows = [_cells(entry, user_home, painter, now_ms, homes=homes, tasks=tasks) for entry in entries]
    widths = column_widths([head, *rows])
    titles = [Cell(_flat(entry.task.title), (color.DIM,) if entry.task.inferred or entry.session.archived else ())
              if entry.task else Cell("") for entry in entries]
    prompts = [_prompt(entry, painter) for entry in entries]

    def room(columns: list[int]) -> int:
        """Cells right of the aligned columns."""
        return width - sum(columns) - len(GAP) * len(columns)

    if totals is not None:
        largest = max(totals.values(), default=0)
        scaled = [color.scaled_name(row[0].text, totals[entry.place.prefix], largest)
                  if entry.place and entry.place.prefix in totals
                  else (row[0].text, color.display_width(row[0].text)) for entry, row in zip(entries, rows)]
        name_width = max(len(names[0]), *(cells for _, cells in scaled))
        sized = [name_width, *widths[1:]]
        if room(sized) >= SIZED_ROOM:
            return _scaled(rows, scaled, titles, prompts, head, sized, room(sized), width, painter)

    prompt_head = painter.paint("prompt", color.DIM)
    if room(widths) >= ONE_LINE_ROOM:
        if tasks:
            title_width = min(max(color.display_width(title.text) for title in titles), room(widths) * 2 // 5)
            rows = [[*row, _clipped(title, title_width)] for row, title in zip(rows, titles)]
            head, widths = [*head, Cell("")], [*widths, title_width]
        left = room(widths)
        return ([_beside(line(head, widths, painter), prompt_head, width - left)],
                [_beside(line(row, widths, painter), _paint(clip_parts(prompt, left), painter), width - left)
                 for row, prompt in zip(rows, prompts)])

    def stacked(row: list[Cell], title: Cell, below: str) -> str:
        left = room(widths)
        if left < -len(GAP):   # even the aligned columns are too wide
            lines = color.pack_fields([painter.paint(cell.text, *cell.params) for cell in row], width)
        else:
            shown = _clipped(title, left)
            lines = [_beside(line(row, widths, painter), painter.paint(shown.text, *shown.params), width - left)]
        return "\n".join([*lines, *([INDENT + below] if below else [])])

    return (stacked(head, Cell(""), prompt_head).split("\n"),
            [stacked(row, title, _paint(clip_parts(prompt, width - len(INDENT)), painter))
             for row, title, prompt in zip(rows, titles, prompts)])


def _clipped(cell: Cell, width: int) -> Cell:
    return Cell(clip(cell.text, width), cell.params, cell.right)


def _beside(left: str, right: str, start: int) -> str:
    """`right` at display column `start`, after `left`."""
    return left + " " * (start - color.display_width(left)) + right if right else left


def _scaled(rows, scaled, titles, prompts, head, widths, title_room, width, painter) -> tuple[list[str], list[str]]:
    """Two terminal rows per session, with the name drawn over both by kitty text sizing. A
    block two rows tall needs the second row to exist first, and text on that row must move
    past the name rather than print spaces over it."""
    column = widths[0] + len(GAP)
    items = []
    for row, (name, cells), title, prompt in zip(rows, scaled, titles, prompts):
        shown = _clipped(title, title_room)
        first = _beside(line(row[1:], widths[1:], painter), painter.paint(shown.text, *shown.params),
                        width - title_room - column)
        second = _paint(clip_parts(prompt, width - column), painter)
        items.append(f"\n\x1b[1A{painter.paint(name, *row[0].params)}{' ' * (column - cells)}{first}"
                     f"\n\x1b[{column}C{second}")
    return [line(head, widths, painter), " " * column + painter.paint("prompt", color.DIM)], items


def footer(notes: list[str], width: int, painter: color.Painter) -> list[str]:
    """The count and coverage notes, wrapped and muted."""
    return [painter.paint(part, color.DIM) for part in
            textwrap.wrap(" · ".join(notes), max(1, width), break_long_words=False, break_on_hyphens=False)]
