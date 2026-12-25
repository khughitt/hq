"""Which open task a session worked on, from one `tasks list --all-projects` read.

Strongest evidence first: the session holds the task's live claim, it parked the task, its
worktree is named after the task, or its first prompt names exactly one task. The last two are
inferences, so a link says where it came from."""
from dataclasses import dataclass
import re

import harness_stores
from harness_stores import Session

from . import projects
from .task_sessions import parse_ref

__all__ = ["Index", "TaskLink", "fetch"]

TASK_ID = re.compile(r"(?<![\w-])[a-z][a-z0-9]*-[0-9a-f]{6}(?![\w-])")


@dataclass(frozen=True)
class TaskLink:
    id: str
    title: str
    tldr: str | None
    status: str
    via: str   # "claim", "park", "worktree" or "prompt"

    @property
    def prefix(self) -> str:
        return self.id.rsplit("-", 1)[0]

    @property
    def inferred(self) -> bool:
        return self.via in ("worktree", "prompt")


@dataclass(frozen=True)
class Index:
    tasks: dict[str, dict]
    held: dict[tuple[str | None, str], tuple[str, str]]   # (harness slug, session id) -> (via, task id)
    warnings: list   # what tasks could not read, as it reported it

    def link(self, session: Session, worktree: str | None) -> TaskLink | None:
        slug = harness_stores.by_alias(session.home.harness).slug
        found = self.held.get((slug, session.id)) or self.held.get((None, session.id))
        if found is None and worktree in self.tasks:
            found = ("worktree", worktree)
        if found is None:
            named = set(TASK_ID.findall(session.label))
            if len(named) == 1 and named <= self.tasks.keys():
                found = ("prompt", named.pop())
        if found is None:
            return None
        via, task_id = found
        task = self.tasks[task_id]
        return TaskLink(task_id, task["title"], task.get("tldr"), task["status"], via)


def fetch() -> Index:
    """Every open task in the registry, and the sessions that hold or parked one. A live claim
    outranks a park; among several of a kind the newest wins."""
    payload = projects.read_tasks(["list", "--all-projects", "--json"])
    try:
        tasks, warnings = {task["id"]: task for task in payload["tasks"]}, list(payload["warnings"])
        ranked: dict[tuple[str | None, str], tuple[int, str, str, str]] = {}
        for task in tasks.values():
            task["title"], task["status"]   # required by every link
            for rank, via, stamp in ((0, "park", "at"), (1, "claim", "seen")):
                holder = task.get(via)
                if holder is None or (via == "claim" and not holder["live"]):
                    continue
                slug, unknown, session_id = parse_ref(holder["session"])
                if unknown is not None:
                    continue   # a harness hq has no store for lists no session to link
                entry = (rank, holder[stamp], via, task["id"])
                ranked[slug, session_id] = max(entry, ranked.get((slug, session_id), entry))
    except (KeyError, TypeError, AttributeError) as error:
        raise projects.ProjectError(f"tasks list: unexpected output ({error!r})") from None
    return Index(tasks, {key: (via, task_id) for key, (_, _, via, task_id) in ranked.items()}, warnings)
