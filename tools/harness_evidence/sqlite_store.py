"""Broker SQLite reads in a sandbox that cannot write to native stores."""
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

__all__ = ["SQLiteStoreError", "directory", "run"]

WORKER_TIMEOUT = 20
SANDBOX_SCRATCH = Path("/dev/hq-sqlite")
JOURNALS = ("-wal", "-shm", "-journal")


class SQLiteStoreError(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason


def _python_command() -> list[str]:
    tools = str(Path(__file__).resolve().parents[1])
    return [
        sys.executable, "-I", "-B", "-c",
        f"import sys; sys.path.insert(0, {tools!r}); "
        "from harness_evidence._sqlite_reader import entry\nentry()",
    ]


def _worker_command(scratch_fd: int, mounts: tuple[tuple[Path, Path], ...] = ()) -> list[str]:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise SQLiteStoreError("containment", "Protected SQLite worker requires Bubblewrap")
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
        raise SQLiteStoreError("changed", f"SQLite store redirected: {db}")
    files = {}
    for suffix in ("", *JOURNALS):
        path = db.with_name(db.name + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not suffix:
                raise SQLiteStoreError("changed", f"SQLite database disappeared: {db}") from None
            continue
        if not stat.S_ISREG(info.st_mode):
            raise SQLiteStoreError("changed", f"SQLite store member is not a regular file: {path}")
        files[suffix] = (info.st_dev, info.st_ino)
    return files


@contextmanager
def directory(path: Path):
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


def _worker_inputs(staged: Path, databases: tuple[Path, ...], identities: Mapping[Path, tuple[int, int]]):
    inputs = []
    mounts = []
    for index, db in enumerate(databases):
        members = _members(db)
        if db in identities and members[""] != identities[db]:
            raise SQLiteStoreError("changed", f"SQLite database identity differs from the admitted store: {db}")
        view = None
        if "-wal" in members and "-shm" in members:
            view = Path(str(index)) / "store.db"
            (staged / str(index)).mkdir()
            for suffix in members:
                mounts.append((db.with_name(db.name + suffix), view.with_name(view.name + suffix)))
        inputs.append({"path": str(db), "members": members, "view": str(view) if view else None})
    return inputs, tuple(mounts)


def run(harness: str, operation: str, databases: tuple[Path, ...], session_id: str | None = None,
         destination: Path | None = None, identities: Mapping[Path, tuple[int, int]] | None = None) -> dict:
    if not databases or any(not db.is_absolute() for db in databases):
        raise SQLiteStoreError("path", "SQLite worker requires absolute database paths")
    parent = destination.parent.resolve() if destination is not None else Path(os.environ.get("TMPDIR") or "/tmp").resolve()
    if any(parent.is_relative_to(db.parent.resolve()) for db in databases):
        raise SQLiteStoreError("containment", "SQLite scratch cannot be within a native store directory")
    try:
        with ExitStack() as stack:
            out_fd = stack.enter_context(directory(parent))
            temporary = stack.enter_context(TemporaryDirectory(
                prefix="hq-sqlite-", dir=f"/proc/self/fd/{out_fd}"
            ))
            scratch_fd = os.open(temporary, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, scratch_fd)
            staged = Path(f"/proc/self/fd/{scratch_fd}")
            info = os.fstat(scratch_fd)
            inputs, mounts = _worker_inputs(staged, databases, identities or {})
            request = {"harness": harness, "operation": operation, "databases": inputs, "session_id": session_id,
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
                raise SQLiteStoreError("containment", f"Protected SQLite worker failed: {detail}")
            reply = json.loads(result.stdout)
            if "error" in reply:
                raise SQLiteStoreError(reply["error"], reply["detail"])
            if destination is not None:
                current = destination.parent.stat()
                if not os.path.samestat(current, os.fstat(out_fd)):
                    raise SQLiteStoreError("changed", f"SQLite snapshot destination redirected: {destination}")
                os.link(staged / "snapshot.db", destination.name, dst_dir_fd=out_fd)
            return reply
    except subprocess.TimeoutExpired as error:
        raise SQLiteStoreError("busy", "Protected SQLite worker timed out") from error
    except (OSError, ValueError) as error:
        raise SQLiteStoreError("worker", f"Protected SQLite worker: {error}") from error
