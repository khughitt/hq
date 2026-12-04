"""Host gate, the fixed source table, and the archive lock.

See docs/session-archive.md, "Participants and configuration" and "Capture exchange".
"""
import fcntl
import os
import time
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .inputs import Unit
    from .prune import Context

MARKER = ".session-archive-root"
EX_HOST = 2
EX_TEMPFAIL = 75


class HostGateError(Exception):
    """This host has no usable archive; the command line exits 2 with the message."""


class LockHeld(Exception):
    """Another capture, prune, promote or probe holds the archive lock; exit 75."""


def ALL(relpath: str) -> bool:
    return True


@dataclass(frozen=True)
class PruneHooks:
    """What prune needs from a harness: unit discovery, the deletion protocol and the facts
    obs is compared against (docs/session-archive.md)."""
    harness: str     # the obs harness label
    units: Callable[["Source"], list["Unit"]]
    delete_unit: Callable[["Unit", "Context"], str]
    is_transcript: Callable[[str], bool]    # whether obs indexes this path
    thread_id: Callable[[Path], str | None]
    needs_probe: bool         # deletion waits for the harness's delete probe
    thread_identity: bool     # obs's thread identity must match the filename


@dataclass(frozen=True)
class Source:
    name: str
    harness: str     # the adapter's canonical slug
    home: Path       # the harness home: parent of the quarantine
    root: Path       # the live root the archive mirrors
    prune: PruneHooks | None    # None: prune does not cover it (docs/session-archive.md)
    required: bool = True
    append_only: bool = True
    descend: Callable[[str], bool] = ALL
    select: Callable[[str], bool] = ALL


@dataclass(frozen=True)
class SnapshotRegistration:
    workspace: Path
    data_dir: Path
    links: tuple[tuple[str, str], ...]
    missing: str | None


@dataclass(frozen=True)
class SnapshotInput:
    path: Path
    identity: tuple[int, int] | None
    registrations: tuple[SnapshotRegistration, ...]


@dataclass(frozen=True)
class SnapshotSource:
    name: str
    discover: Callable[[], tuple[SnapshotInput, ...] | None]
    stage: Callable[[SnapshotInput, Path], None]
    mapping_name: str = "projects.json"


@dataclass(frozen=True)
class Config:
    archive_root: Path
    obs_command: tuple[str, ...]
    uninspectable_ok: tuple[str, ...]   # comm names whose open files may go uninspected
    replica_root: Path | None = None


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise HostGateError(f"session-archive is not configured on this host ({path} is missing)")
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise HostGateError(f"{path}: cannot read configuration: {error}") from None
    for key in ("archive_root", "obs_command"):
        if key not in data:
            raise HostGateError(f"{path}: missing key {key!r}")
    command = data["obs_command"]
    if not (isinstance(command, list) and command and all(isinstance(part, str) for part in command)):
        raise HostGateError(f"{path}: obs_command must be a non-empty list of strings")
    if not isinstance(data["archive_root"], str):
        raise HostGateError(f"{path}: archive_root must be a string")
    root = Path(os.path.expanduser(data["archive_root"]))
    if not root.is_dir():
        raise HostGateError(f"archive_root {root} does not exist (is the backup disk mounted?)")
    if not (root / MARKER).is_file():
        raise HostGateError(f"archive_root {root} lacks the marker file {MARKER}")
    allowed = data.get("uninspectable_ok", [])
    if not (isinstance(allowed, list) and all(isinstance(name, str) for name in allowed)):
        raise HostGateError(f"{path}: uninspectable_ok must be a list of strings")
    replica = data.get("replica_root")
    if replica is not None and not isinstance(replica, str):
        raise HostGateError(f"{path}: replica_root must be a string")
    replica_root = Path(os.path.expanduser(replica)) if replica is not None else None
    return Config(root, tuple(os.path.expanduser(part) for part in command), tuple(allowed), replica_root)


def check_sources(table, captured: Callable[[str], bool]) -> dict[str, str]:
    """Refuse linked homes or roots and absent roots that must exist. Return the optional
    sources skipped because their root is absent and they were never captured."""
    linked = [str(path) for source in table for path in (source.home, source.root)
              if path.is_symlink()]
    if linked:
        raise HostGateError("source root is a symlink: " + ", ".join(linked))
    missing, skipped = [], {}
    for source in table:
        if os.path.lexists(source.root):
            continue
        if source.required or captured(source.name):
            missing.append(str(source.root))
        else:
            skipped[source.name] = "root absent, never captured"
    if missing:
        raise HostGateError("source root missing: " + ", ".join(missing))
    return skipped


@contextmanager
def archive_lock(root: Path, wait: float = 0.0):
    fd = os.open(root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LockHeld(f"another session-archive run holds {root / '.lock'}") from None
                time.sleep(min(0.02, remaining))
        yield
    finally:
        os.close(fd)
