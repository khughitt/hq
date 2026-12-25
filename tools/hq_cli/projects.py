"""Project names, colours and task totals, read through the tasks CLI, never from the registry."""
import json
import os
import shutil
import subprocess
from dataclasses import dataclass

from . import color

__all__ = ["Place", "ProjectError", "place", "read_tasks", "resolve", "totals"]


class ProjectError(Exception):
    """tasks is missing or answered something unexpected; listing stops."""


def read_tasks(argv: list[str], stdin: str | None = None) -> dict:
    """One `tasks` JSON answer. The caller's argv names `--json`, as TASKS_FORMAT may not."""
    name = f"tasks {argv[0]}"
    tasks = shutil.which("tasks")
    if tasks is None:
        raise ProjectError(f"tasks is not on PATH; hq sessions reads `{name}`")
    result = subprocess.run([tasks, *argv], input=stdin, capture_output=True, encoding="utf-8",
                            stdin=subprocess.DEVNULL if stdin is None else None)
    if result.returncode != 0:
        raise ProjectError(f"{name} exited {result.returncode}: {result.stderr.strip()}")
    try:
        answer = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ProjectError(f"{name}: unexpected output ({error!r})") from None
    if not isinstance(answer, dict):
        raise ProjectError(f"{name}: expected a JSON object")
    return answer


def totals() -> dict[str, int]:
    """Tasks per project, open and closed: what `tasks projects` scales names by."""
    try:
        return {row["prefix"]: row["total"] for row in read_tasks(["projects", "--json"])["projects"]
                if row["reachable"]}
    except (KeyError, TypeError) as error:
        raise ProjectError(f"tasks projects: unexpected output ({error!r})") from None


@dataclass(frozen=True)
class Place:
    prefix: str
    worktree: str | None   # the worktree's directory name, None in the main checkout
    relpath: str           # below the checkout or worktree; "" at its top
    colour: color.Colour | None   # the project's, None when it has none


def sendable(path: str) -> bool:
    """One UTF-8 line on tasks' stdin: no line break, no lone surrogate (from a \\udcXX
    escape in a history line)."""
    if "\n" in path or "\r" in path:
        return False
    try:
        path.encode()
    except UnicodeEncodeError:
        return False
    return True


def resolve(cwds: list[str], task_ids: list[str]) -> tuple[dict[str, Place | None], int, dict[str, color.Colour]]:
    """Each cwd's project, or None for its path to show instead; how many cwds tasks could
    not resolve; and the project colour of each task id that has one. One `tasks resolve
    --stdin` call answers for all of them.

    None covers a cwd outside every project, one that two projects' former locations
    claim (`ambiguous`), and one tasks cannot read (`invalid`: permission denied, a stale
    mount) or that cannot travel as one line; the last two are counted. A failed call or an
    answer outside the contract stops the listing."""
    places: dict[str, Place | None] = {cwd: None for cwd in cwds if not sendable(cwd)}
    unresolved = len(places)
    asked = [cwd for cwd in cwds if cwd not in places]
    colours: dict[str, color.Colour] = {}
    if not asked and not task_ids:
        return places, unresolved, colours
    rows = read_tasks(["resolve", "--stdin", "--json"], "".join(f"{line}\n" for line in [*asked, *task_ids]))
    try:
        results = rows["results"]
        if len(results) != len(asked) + len(task_ids):
            raise ProjectError(f"tasks resolve answered {len(results)} rows for {len(asked) + len(task_ids)} inputs")
        for cwd, row in zip(asked, results):
            if row["kind"] != "path":
                raise ProjectError(f"tasks resolve: {cwd}: read as {row['kind']!r}, not a path")
            if row["status"] == "resolved":
                places[cwd] = place(row)
            elif row["status"] in ("unregistered", "ambiguous", "invalid"):
                places[cwd] = None
                unresolved += row["status"] == "invalid"
            else:
                raise ProjectError(f"tasks resolve: {cwd}: unknown status {row['status']!r}")
        for task_id, row in zip(task_ids, results[len(asked):]):
            if row["kind"] != "id" or row["status"] != "resolved":
                raise ProjectError(f"tasks resolve: {task_id}: read as {row['kind']!r}, {row['status']!r}")
            if (found := colour(row)) is not None:
                colours[task_id] = found
    except (KeyError, TypeError) as error:
        raise ProjectError(f"tasks resolve: unexpected output ({error!r})") from None
    return places, unresolved, colours


def colour(row: dict) -> color.Colour | None:
    if "color" not in row:
        return None
    try:
        return color.project_colour(row["color"], row["color_256"])
    except ValueError as error:
        raise ProjectError(f"tasks resolve: {row['prefix']}: color {error}") from None


def place(row: dict) -> Place:
    """A storage match without a worktree is the storage directory itself (`.worktrees`)."""
    hue = colour(row)
    worktree = row.get("worktree")
    if worktree:
        return Place(row["prefix"], os.path.basename(worktree), row["relpath"], hue)
    if row["via"] in ("storage", "former_storage"):
        if row["relpath"]:
            raise ProjectError(f"tasks resolve: {row['location']}: a storage match with relpath "
                               f"{row['relpath']!r} but no worktree")
        return Place(row["prefix"], None, os.path.basename(row["location"]), hue)
    return Place(row["prefix"], None, row["relpath"], hue)
