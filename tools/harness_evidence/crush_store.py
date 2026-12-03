"""Locate native Crush stores and broker write-protected reads."""
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

__all__ = [
    "CrushSession", "CrushStore", "CrushStoreError", "CrushTranscript", "Discovery",
    "Registration", "backup", "discover", "read_sessions", "registry_dir", "sessions",
]

WORKER_TIMEOUT = 20
SANDBOX_SCRATCH = Path("/dev/hq-crush")
JOURNALS = ("-wal", "-shm", "-journal")


class CrushStoreError(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True)
class Registration:
    workspace: Path
    data_dir: Path


@dataclass(frozen=True)
class CrushStore:
    database: Path
    registrations: tuple[Registration, ...]
    cwd: Path | None
    identity: tuple[int, int] | None


@dataclass(frozen=True)
class Discovery:
    present: bool
    stores: tuple[CrushStore, ...]


@dataclass(frozen=True)
class CrushSession:
    id: str
    parent_session_id: str | None
    title: str
    message_count: int
    created_at: int
    updated_at: int
    channel: str | None


@dataclass(frozen=True)
class CrushTranscript:
    session: CrushSession
    messages: tuple[dict, ...]


def registry_dir(user_home: Path, env: Mapping[str, str]) -> Path:
    if root := env.get("CRUSH_GLOBAL_DATA"):
        return Path(root).absolute()
    root = Path(env.get("XDG_DATA_HOME") or user_home / ".local/share")
    return (root / "crush").absolute()


def _path(value) -> Path:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("expected a nonempty path")
    return Path(value)


def _cwd(registrations: tuple[Registration, ...], database: Path) -> Path | None:
    homes = {r.workspace.resolve() for r in registrations}
    defaults = {home for home in homes if home / ".crush" == database.parent}
    choices = defaults or homes
    return next(iter(choices)) if len(choices) == 1 else None


def discover(registry: Path) -> Discovery:
    try:
        present, record = _read_registry(registry)
        if not present:
            return Discovery(False, ())
        groups: dict[Path, set[Registration]] = {}
        entries = record.get("projects") if isinstance(record, dict) else None
        if not isinstance(entries, list):
            raise ValueError("expected a projects array")
        for row in entries:
            if not isinstance(row, dict):
                raise ValueError("expected a project object")
            workspace = _path(row.get("path"))
            if not workspace.is_absolute():
                raise ValueError("project workspace must be absolute")
            data_dir = workspace / _path(row.get("data_dir"))
            database = (data_dir / "crush.db").resolve()
            groups.setdefault(database, set()).add(Registration(workspace, data_dir))
        stores = []
        for database, registrations in sorted(groups.items()):
            values = tuple(sorted(registrations, key=lambda r: (r.workspace, r.data_dir)))
            try:
                info = database.lstat()
            except FileNotFoundError:
                identity = None
            else:
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f"{database}: expected a regular database file")
                identity = (info.st_dev, info.st_ino)
            stores.append(CrushStore(database, values, _cwd(values, database), identity))
        return Discovery(True, tuple(stores))
    except (OSError, RuntimeError, ValueError) as error:
        raise CrushStoreError("registry", f"{registry}: {error}") from error


def _python_command() -> list[str]:
    tools = str(Path(__file__).resolve().parents[1])
    return [
        sys.executable, "-I", "-B", "-c",
        f"import sys; sys.path.insert(0, {tools!r}); "
        "from harness_evidence._crush_reader import entry\nentry()",
    ]


def _worker_command(scratch_fd: int, mounts: tuple[tuple[Path, Path], ...] = ()) -> list[str]:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise CrushStoreError("containment", "Crush SQLite worker requires Bubblewrap")
    bindings = [
        word for source, target in mounts
        for word in ("--ro-bind", str(source), str(SANDBOX_SCRATCH / target))
    ]
    scratch = str(SANDBOX_SCRATCH)
    return [
        str(Path(bwrap).resolve()), "--unshare-all", "--die-with-parent",
        "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev",
        "--bind-fd", str(scratch_fd), scratch, *bindings, "--chdir", scratch,
        "--setenv", "HOME", scratch, "--setenv", "TMPDIR", scratch,
        "--", *_python_command(),
    ]


def _members(db: Path) -> dict[str, tuple[int, int]]:
    if db.resolve() != db:
        raise CrushStoreError("changed", f"Crush store redirected: {db}")
    files = {}
    for suffix in ("", *JOURNALS):
        path = db.with_name(db.name + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not suffix:
                raise CrushStoreError("changed", f"Crush database disappeared: {db}") from None
            continue
        if not stat.S_ISREG(info.st_mode):
            raise CrushStoreError("changed", f"Crush store member is not a regular file: {path}")
        files[suffix] = (info.st_dev, info.st_ino)
    return files


@contextmanager
def _directory(path: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read_registry(registry: Path) -> tuple[bool, object]:
    canonical = registry.resolve()
    try:
        with _directory(canonical.parent) as parent:
            fd = os.open(canonical.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        return False, None
    with os.fdopen(fd, encoding="utf-8") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("expected a regular registry file")
        record = json.load(handle)
        after = registry.stat()
        if (not os.path.samestat(before, after)
                or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise ValueError("registry changed while reading")
    return True, record


def _worker_inputs(staged: Path, databases: tuple[Path, ...], identities: Mapping[Path, tuple[int, int]]):
    inputs = []
    mounts = []
    for index, db in enumerate(databases):
        members = _members(db)
        if db in identities and members[""] != identities[db]:
            raise CrushStoreError("changed", f"Crush database identity differs from the admitted store: {db}")
        view = None
        if "-wal" in members and "-shm" in members:
            view = Path(str(index)) / "crush.db"
            (staged / str(index)).mkdir()
            for suffix in members:
                mounts.append((db.with_name(db.name + suffix), view.with_name(view.name + suffix)))
        inputs.append({"path": str(db), "members": members, "view": str(view) if view else None})
    return inputs, tuple(mounts)


def _run(operation: str, databases: tuple[Path, ...], session_id: str | None = None,
         destination: Path | None = None, identities: Mapping[Path, tuple[int, int]] | None = None) -> dict:
    if not databases or any(not db.is_absolute() for db in databases):
        raise CrushStoreError("path", "Crush worker requires absolute database paths")
    parent = destination.parent.resolve() if destination is not None else Path(os.environ.get("TMPDIR") or "/tmp").resolve()
    if any(parent.is_relative_to(db.parent.resolve()) for db in databases):
        raise CrushStoreError("containment", "Crush scratch cannot be within a native store directory")
    try:
        with ExitStack() as stack:
            out_fd = stack.enter_context(_directory(parent))
            directory = stack.enter_context(TemporaryDirectory(
                prefix="hq-crush-", dir=f"/proc/self/fd/{out_fd}"
            ))
            scratch_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, scratch_fd)
            staged = Path(f"/proc/self/fd/{scratch_fd}")
            info = os.fstat(scratch_fd)
            inputs, mounts = _worker_inputs(staged, databases, identities or {})
            request = {"operation": operation, "databases": inputs, "session_id": session_id,
                       "scratch_identity": (info.st_dev, info.st_ino)}
            result = subprocess.run(
                _worker_command(scratch_fd, mounts), input=json.dumps(request), text=True, encoding="utf-8",
                cwd=staged, pass_fds=(scratch_fd,),
                env={"PATH": os.defpath, "HOME": str(staged), "TMPDIR": str(staged)},
                capture_output=True, timeout=WORKER_TIMEOUT,
            )
            if result.returncode:
                message = result.stderr.strip().splitlines()
                detail = message[-1] if message else f"exit {result.returncode}"
                raise CrushStoreError("containment", f"Crush SQLite worker failed: {detail}")
            reply = json.loads(result.stdout)
            if "error" in reply:
                raise CrushStoreError(reply["error"], reply["detail"])
            if destination is not None:
                current = destination.parent.stat()
                if not os.path.samestat(current, os.fstat(out_fd)):
                    raise CrushStoreError("changed", f"Crush snapshot destination redirected: {destination}")
                os.link(staged / "snapshot.db", destination.name, dst_dir_fd=out_fd)
            return reply
    except subprocess.TimeoutExpired as error:
        raise CrushStoreError("busy", "Crush SQLite worker timed out") from error
    except (OSError, ValueError) as error:
        raise CrushStoreError("worker", f"Crush SQLite worker: {error}") from error


def sessions(databases: tuple[Path, ...], *, session_id: str | None = None,
             identities: Mapping[Path, tuple[int, int]] | None = None) -> dict[Path, tuple[CrushSession, ...]]:
    if not databases:
        return {}
    if session_id is not None and len(databases) != 1:
        raise ValueError("session lookup requires one Crush database")
    reply = _run("sessions", databases, session_id, identities=identities)
    return {db: tuple(CrushSession(**row) for row in reply[str(db)]) for db in databases}


def read_sessions(database: Path, session_id: str | None = None, *,
                  identity: tuple[int, int] | None = None) -> tuple[CrushTranscript, ...]:
    admitted = {database: identity} if identity is not None else None
    rows = _run("transcripts", (database,), session_id, identities=admitted)[str(database)]
    return tuple(CrushTranscript(CrushSession(**row["session"]), tuple(row["messages"])) for row in rows)


def backup(database: Path, destination: Path, *, identity: tuple[int, int] | None = None) -> None:
    if os.path.lexists(destination):
        raise CrushStoreError("destination", f"Crush snapshot destination already exists: {destination}")
    _run("backup", (database,), destination=destination, identities={database: identity} if identity else None)
