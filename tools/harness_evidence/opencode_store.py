"""OpenCode database discovery and protected session reads."""
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import re
import stat

from .sqlite_store import SQLiteStoreError, run

__all__ = ["Metadata", "discover", "read_sessions", "root", "sessions", "snapshot"]

NAMES = ("opencode.db", "opencode-local.db")


@dataclass(frozen=True)
class Metadata:
    id: str
    parent_id: str | None
    directory: str
    title: str | None
    time_created: int
    time_updated: int
    time_archived: int | None
    schema: str

    def __post_init__(self):
        if (not isinstance(self.id, str) or not re.fullmatch(r"ses_[A-Za-z0-9]+", self.id)
                or not isinstance(self.directory, str) or not Path(self.directory).is_absolute()
                or "\0" in self.directory or (self.title is not None and not isinstance(self.title, str))
                or (self.parent_id is not None and not isinstance(self.parent_id, str))
                or any(type(value) is not int or not 0 <= value <= 253402214399999
                       for value in (self.time_created, self.time_updated))
                or (self.time_archived is not None and type(self.time_archived) is not int)):
            raise SQLiteStoreError("format", "Invalid OpenCode session metadata")


def root(home: Path, env: Mapping[str, str]) -> Path:
    return Path(env.get("XDG_DATA_HOME") or home / ".local/share").absolute() / "opencode"


def discover(directory: Path) -> dict[Path, tuple[int, int] | None]:
    """Return both declared database paths, including any currently absent member."""
    try:
        directory = directory.resolve()
        stores = {}
        for name in NAMES:
            path = directory / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                stores[path] = None
                continue
            if not stat.S_ISREG(info.st_mode):
                raise SQLiteStoreError("path", f"OpenCode database is not a regular file: {path}")
            stores[path] = (info.st_dev, info.st_ino)
        return stores
    except (OSError, RuntimeError) as error:
        raise SQLiteStoreError("path", f"OpenCode database discovery: {error}") from error


def sessions(databases: Mapping[Path, tuple[int, int]], session_id: str | None = None):
    if not databases:
        return {}
    reply = run("opencode", "sessions", tuple(databases), session_id, identities=databases)
    return {path: tuple(Metadata(**row) for row in reply[str(path)]) for path in databases}


def read_sessions(path: Path, session_id: str | None = None, *, identity: tuple[int, int] | None = None):
    reply = run("opencode", "transcripts", (path,), session_id,
                identities={path: identity} if identity is not None else None)
    return tuple((Metadata(**row["session"]), row["messages"]) for row in reply[str(path)])


def snapshot(path: Path, destination: Path, identity: tuple[int, int]):
    run("opencode", "backup", (path,), destination=destination, identities={path: identity})
