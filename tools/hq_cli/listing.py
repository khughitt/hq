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
from .table import GAP, Cell, clip, clip_parts, column_widths

__all__ = ["Entry", "age", "footer", "record", "render"]

PATH_WIDTH = 24        # a cwd outside every project keeps this many cells of its tail
BOTH_ROOM = 60         # cells a title and a prompt need side by side; fewer shows one of them
TEXT_ROOM = 16         # cells one of them needs beside the columns; fewer puts it below them
INDENT = "  "
MISSING = "(cwd missing)"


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


def _where(entry: Entry, painter: color.Painter) -> list[Cell]:
    """What the project and task columns leave out: a missing cwd, and where in the project the
    session ran, unless that is the worktree of the task shown beside it."""
    row = (color.DIM,) if entry.session.archived else ()
    parts = [Cell(MISSING, row + painter.role("alert"))] if entry.cwd_missing else []
    if place := entry.place:
        shown = entry.task is not None and place.worktree == entry.task.id
        where = (f"@{place.worktree}" if place.worktree and not shown else "") + (
            f"/{place.relpath}" if place.relpath else "")
        if where:
            parts.append(Cell(printable(where), (color.DIM,)))
    return parts


def _title(entry: Entry) -> list[Cell]:
    if entry.task is None:
        return []
    return [Cell(_flat(entry.task.title), (color.DIM,) if entry.task.inferred or entry.session.archived else ())]


def _prompt(entry: Entry) -> list[Cell]:
    text = _flat(entry.session.label)
    return [Cell(text, (color.DIM,) if entry.session.archived else ())] if text else []


def _placed(where: list[Cell], text: list[Cell], room: int) -> list[Cell]:
    """The text after where the session ran, whose location is cut to leave the text half of
    what a missing cwd leaves of `room`."""
    if text and where and where[-1].text != MISSING:
        left = room - sum(color.display_width(part.text) + 1 for part in where[:-1])
        location = clip(where[-1].text, max(0, left // 2))
        where = [*where[:-1], *([Cell(location, where[-1].params)] if location else [])]
    return where + text


def _texts(entries: list[Entry], room: int, painter: color.Painter, draw, *,
           both: bool) -> tuple[list[str], list[int], list[list[list[Cell]]]]:
    """What follows the aligned columns in `room` cells: headings, widths, and each session's
    text. Title and prompt take a column each for `both`; else they share one, and a session
    shows its title, or its prompt when no task is linked."""
    titles, prompts = [_title(entry) for entry in entries], [_prompt(entry) for entry in entries]
    where = [_where(entry, painter) for entry in entries]
    if not any(titles):
        return ["prompt"], [room], [[_placed(place, prompt, room)] for place, prompt in zip(where, prompts)]
    if not both:
        return (["title or prompt"], [room],
                [[_placed(place, title or prompt, room)] for place, title, prompt in zip(where, titles, prompts)])
    longest = max(draw(title[0].text)[1] for title in titles if title)
    title_width = _even(min(longest, room * 2 // 5))
    left = room - title_width - len(GAP)
    return (["", "prompt"], [title_width, left],
            [[title, _placed(place, prompt, left)] for place, title, prompt in zip(where, titles, prompts)])


def _even(cells: int) -> int:
    return cells + cells % 2


def _plain(text: str, *, right: bool = False) -> tuple[str, int]:
    return text, color.display_width(text)


def _line(columns: list[list[Cell]], widths: list[int], painter: color.Painter, draw=_plain) -> str:
    """One row of columns, each holding space-separated parts cut to its width. `draw` gives a
    text's terminal form and the cells it takes there."""
    row = ""
    for parts, width in zip(columns, widths, strict=True):
        right = any(part.right for part in parts)
        # A drawn text can take a cell or more beyond its characters, so cut until it fits.
        for limit in range(width, -1, -1):
            text, cells = "", 0
            for part in clip_parts(parts, limit):
                drawn, taken = draw(part.text, right=right)
                # A blank cell at the end of a drawn part already separates it from the next.
                gap = " " if text and not blank else ""
                text += gap + painter.paint(drawn, *part.params)
                cells += len(gap) + taken
                blank = drawn.endswith(" \x07")
            if cells <= width:
                break
        pad = " " * (width - cells)
        row += (pad + text if right else text + pad) + GAP
    return row.rstrip()


def render(entries: list[Entry], painter: color.Painter, *, user_home: Path, now_ms: int, width: int,
           homes: bool = False, totals: dict[str, int] | None = None) -> tuple[list[str], list[str]]:
    """The heading lines, and one string per session. A session is one line, its text cut at
    the terminal's edge, unless the aligned columns leave no room for text beside them.
    `totals` (tasks per project) scales project names, two terminal rows to a session."""
    if not entries:
        return [], []
    tasks = any(entry.task for entry in entries)
    names = ["project", "harness", *(["home"] if homes else []), "session", "time", *(["task"] if tasks else [])]
    head = [Cell(name, (color.DIM,)) for name in names]
    rows = [_cells(entry, user_home, painter, now_ms, homes=homes, tasks=tasks) for entry in entries]
    widths = column_widths([head, *rows])

    def heading(texts: list[str]) -> list[list[Cell]]:
        return [[Cell(text, (color.DIM,))] for text in texts]

    if totals is not None:
        largest = max(totals.values(), default=0)
        scaled = [color.scaled_name(row[0].text, totals[entry.place.prefix], largest)
                  if entry.place and entry.place.prefix in totals
                  else color.beside_scaled(row[0].text) for entry, row in zip(entries, rows)]
        # Text beside a scaled name takes an even number of cells, so every column does.
        sized = [_even(cells) for cells in (max(len(names[0]), *(cells for _, cells in scaled)), *widths[1:])]
        if (room := _room(sized, width)) >= TEXT_ROOM:
            titles, text_widths, texts = _texts(entries, room, painter, color.beside_scaled, both=room >= BOTH_ROOM)
            return ([_line([*([cell] for cell in head), *heading(titles)], [*sized, *text_widths], painter)],
                    [_beside_name(name, row, text, [*sized, *text_widths], painter)
                     for name, row, text in zip(scaled, rows, texts)])

    if (room := _room(widths, width)) >= TEXT_ROOM:
        titles, text_widths, texts = _texts(entries, room, painter, _plain, both=room >= BOTH_ROOM)
        return ([_line([*([cell] for cell in head), *heading(titles)], [*widths, *text_widths], painter)],
                [_line([*([cell] for cell in row), *text], [*widths, *text_widths], painter)
                 for row, text in zip(rows, texts)])

    titles, text_widths, texts = _texts(entries, max(0, width - len(INDENT)), painter, _plain, both=False)

    def stacked(row: list[Cell], text: list[list[Cell]]) -> list[str]:
        if room < -len(GAP):   # even the aligned columns are too wide
            lines = color.pack_fields([painter.paint(cell.text, *cell.params) for cell in row], width)
        else:
            lines = [_line([[cell] for cell in row], widths, painter)]
        shown = _line(text, text_widths, painter)
        return [*lines, *([INDENT + shown] if shown else [])]

    return stacked(head, heading(titles)), ["\n".join(stacked(row, text)) for row, text in zip(rows, texts)]


def _room(widths: list[int], width: int) -> int:
    """Cells right of the aligned columns."""
    return width - sum(widths) - len(GAP) * len(widths)


def _beside_name(scaled: tuple[str, int], row: list[Cell], text: list[list[Cell]], widths: list[int],
                 painter: color.Painter) -> str:
    """A scaled name and the session's text, each centred over the same two terminal rows, so
    both sit on one line. A block two rows tall needs its second row to exist first."""
    name, cells = scaled
    rest = _line([*([cell] for cell in row[1:]), *text], widths[1:], painter, color.beside_scaled)
    return f"\n\x1b[1A{painter.paint(name, *row[0].params)}{' ' * (widths[0] - cells)}{GAP}{rest}\n"


def footer(notes: list[str], width: int, painter: color.Painter) -> list[str]:
    """The count and coverage notes, wrapped and muted."""
    return [painter.paint(part, color.DIM) for part in
            textwrap.wrap(" · ".join(notes), max(1, width), break_long_words=False, break_on_hyphens=False)]
