"""Locate native Crush stores and broker write-protected reads."""
from collections.abc import Mapping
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
        with registry.open(encoding="utf-8") as handle:
            record = json.load(handle)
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
    except FileNotFoundError as error:
        if error.filename == str(registry):
            return Discovery(False, ())
        raise CrushStoreError("registry", f"{registry}: {error}") from error
    except (OSError, RuntimeError, ValueError) as error:
        raise CrushStoreError("registry", f"{registry}: {error}") from error


def _python_command() -> list[str]:
    tools = str(Path(__file__).resolve().parents[1])
    return [
        sys.executable, "-I", "-B", "-c",
        f"import sys; sys.path.insert(0, {tools!r}); "
        "from harness_evidence._crush_reader import entry\nentry()",
    ]


def _worker_command(scratch: Path) -> list[str]:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise CrushStoreError("containment", "Crush SQLite worker requires Bubblewrap")
    return [
        str(Path(bwrap).resolve()), "--unshare-all", "--die-with-parent",
        "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev",
        "--bind", str(scratch), str(scratch), "--chdir", str(scratch),
        "--", *_python_command(),
    ]


def _run(operation: str, databases: tuple[Path, ...], session_id: str | None = None,
         destination: Path | None = None) -> dict:
    if not databases or any(not db.is_absolute() for db in databases):
        raise CrushStoreError("path", "Crush worker requires absolute database paths")
    parent = destination.parent.resolve() if destination is not None else Path("/tmp").resolve()
    if any(parent.is_relative_to(db.parent.resolve()) for db in databases):
        raise CrushStoreError("containment", "Crush scratch cannot be within a native store directory")
    request = {"operation": operation, "databases": [str(path) for path in databases],
               "session_id": session_id}
    try:
        with TemporaryDirectory(prefix="hq-crush-", dir=parent) as directory:
            scratch = Path(directory)
            result = subprocess.run(
                _worker_command(scratch), input=json.dumps(request), text=True, encoding="utf-8",
                cwd=scratch, env={"PATH": os.defpath, "HOME": str(scratch), "TMPDIR": str(scratch)},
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
                os.link(scratch / "snapshot.db", destination)
            return reply
    except subprocess.TimeoutExpired as error:
        raise CrushStoreError("busy", "Crush SQLite worker timed out") from error
    except (OSError, ValueError) as error:
        raise CrushStoreError("worker", f"Crush SQLite worker: {error}") from error


def sessions(databases: tuple[Path, ...], *, session_id: str | None = None) -> dict[Path, tuple[CrushSession, ...]]:
    if not databases:
        return {}
    if session_id is not None and len(databases) != 1:
        raise ValueError("session lookup requires one Crush database")
    reply = _run("sessions", databases, session_id)
    return {db: tuple(CrushSession(**row) for row in reply[str(db)]) for db in databases}


def read_sessions(database: Path, session_id: str | None = None) -> tuple[CrushTranscript, ...]:
    rows = _run("transcripts", (database,), session_id)[str(database)]
    return tuple(CrushTranscript(CrushSession(**row["session"]), tuple(row["messages"])) for row in rows)


def backup(database: Path, destination: Path) -> None:
    if os.path.lexists(destination):
        raise CrushStoreError("destination", f"Crush snapshot destination already exists: {destination}")
    _run("backup", (database,), destination=destination)
