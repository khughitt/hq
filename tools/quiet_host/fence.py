"""Strong-hold fences: the durable local record that refuses covered writes.

`hq quiesce request` installs a fence before Relay opens the hold, and the guard reads it
on every hook event without asking Relay, so a fence holds through loss of Relay
(plan ruling 1). Pending and active fences are `<id>.json` directly in
`<quiesce_dir>/fences` (mode 0700, files 0600); closed ones move to its `closed/`
subdirectory, where they stop triggering the guard (ruling 12) and are pruned after
seven days. Pending and active fences are never pruned. Every write is synced to disk
before it is relied on. docs/quiet-host.md."""
import contextlib
import fcntl
import os
import re

from turn_pause.record import Frozen, jdumps, jloads

from .store import quiesce_dir

__all__ = ['FENCE_LIMIT', 'PENDING_SETTLE_MS', 'STRONG_PURPOSES', 'Fence', 'FenceBusy', 'FenceConflict',
           'FenceFull', 'FenceUnreadable', 'activate', 'any_file', 'applicable', 'attempt', 'close', 'exempt',
           'fence_path', 'fences_dir', 'install', 'locked', 'read', 'remove_pending']

STRONG_PURPOSES = ('shared-subsystem', 'save-for-shutdown')
FENCE_LIMIT = 8
PENDING_SETTLE_MS = 30_000
CLOSED_PRUNE_MS = 7 * 86_400_000
FILE_LIMIT = 64 * 1024
STATES = ('pending', 'active', 'closed')
_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_PROPOSAL = ('purpose', 'scope', 'deadline', 'exemption', 'externalGaps')


class FenceFull(Exception):
    """FENCE_LIMIT pending or active fences already exist."""


class FenceConflict(Exception):
    """A fence with this id exists with different content or in another state."""


class FenceUnreadable(Exception):
    """A fence file or the fence directory exists and cannot be read or parsed."""


class FenceBusy(Exception):
    """Another process holds this id's lock."""


class Fence(Frozen):
    __slots__ = _fields = ('id', 'purpose', 'scope', 'deadline', 'exemption', 'externalGaps', 'configuration',
                           'state', 'revision', 'closeRevision', 'installedAt', 'attemptAt', 'closedAt')

    def to_json(self) -> dict:
        return self._asdict()

    def proposal(self) -> dict:
        return {name: getattr(self, name) for name in _PROPOSAL}


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _from_json(data, path: str) -> Fence:
    if not isinstance(data, dict) or set(data) != set(Fence._fields):
        raise FenceUnreadable(f'{path}: not a fence record')
    fence = Fence(**data)
    valid = (isinstance(fence.id, str) and _UUID.fullmatch(fence.id) and fence.purpose in STRONG_PURPOSES
             and isinstance(fence.scope, str) and _int(fence.deadline) and fence.state in STATES
             and (fence.exemption is None or isinstance(fence.exemption, dict))
             and isinstance(fence.externalGaps, list) and isinstance(fence.configuration, str)
             and (fence.revision is None or _int(fence.revision)) and _int(fence.installedAt)
             and (fence.attemptAt is None or _int(fence.attemptAt))
             and (fence.closeRevision is None or _int(fence.closeRevision))
             and (fence.closedAt is None or _int(fence.closedAt)))
    if not valid:
        raise FenceUnreadable(f'{path}: invalid fence record')
    return fence


def _checked(request_id: str) -> str:
    if not isinstance(request_id, str) or not _UUID.fullmatch(request_id):
        raise ValueError(f'{request_id!r} is not a request UUID')
    return request_id


def fences_dir(env) -> str:
    return os.path.join(quiesce_dir(env), 'fences')


def _closed_dir(env) -> str:
    return os.path.join(fences_dir(env), 'closed')


def fence_path(env, request_id: str) -> str:
    """Where a pending or active fence lives (the path to remove by hand, ruling 17)."""
    return os.path.join(fences_dir(env), f'{_checked(request_id)}.json')


def _closed_path(env, request_id: str) -> str:
    return os.path.join(_closed_dir(env), f'{_checked(request_id)}.json')


def _sync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _private_dir(path: str, target: bool = True) -> str:
    """Create a 0700 directory (and its missing parents, also 0700) durably: a new entry is
    synced in its parent. Only the target is chmodded; an ancestor that already existed keeps
    its mode."""
    if not os.path.isdir(path):
        parent = os.path.dirname(path)
        _private_dir(parent, target=False)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        _sync_dir(parent)
    if target:
        os.chmod(path, 0o700)
    return path


def _publish(path: str, record: Fence) -> None:
    """Write, fsync, rename into place, then fsync the directory."""
    directory = os.path.dirname(path)
    tmp = f'{path}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(jdumps(record.to_json()))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _sync_dir(directory)


def _unlink(path: str) -> None:
    os.unlink(path)
    _sync_dir(os.path.dirname(path))


@contextlib.contextmanager
def _store_lock(env):
    directory = _private_dir(fences_dir(env))
    fd = os.open(os.path.join(directory, '.lock'), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield directory
    finally:
        os.close(fd)


@contextlib.contextmanager
def locked(env, request_id: str):
    """Hold this id's lock for a whole `request` or `release` (non-blocking)."""
    directory = _private_dir(os.path.join(fences_dir(env), 'locks'))
    fd = os.open(os.path.join(directory, f'{_checked(request_id)}.lock'), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FenceBusy(f'another hq quiesce command is working on {request_id}') from None
        yield
    finally:
        os.close(fd)


def _load(path: str) -> Fence | None:
    try:
        with open(path, encoding='utf-8') as handle:
            raw = handle.read(FILE_LIMIT + 1)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise FenceUnreadable(f'{path}: {error}') from None
    if len(raw) > FILE_LIMIT:
        raise FenceUnreadable(f'{path}: over {FILE_LIMIT} bytes')
    try:
        data = jloads(raw)
    except ValueError as error:
        raise FenceUnreadable(f'{path}: {error}') from None
    return _from_json(data, path)


def read(env, request_id: str) -> Fence | None:
    """The fence for this id, pending, active or closed; None when there is none."""
    found = _load(fence_path(env, request_id))
    return found if found is not None else _load(_closed_path(env, request_id))


def _names(directory: str) -> list[str]:
    return sorted(name for name in os.listdir(directory) if name.endswith('.json'))


def applicable(env) -> list[Fence]:
    """Every pending and active fence; FenceUnreadable when any cannot be read."""
    directory = fences_dir(env)
    try:
        names = _names(directory)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise FenceUnreadable(f'{directory}: {error}') from None
    fences = []
    for name in names:
        found = _load(os.path.join(directory, name))
        if found is None:
            continue   # closed or removed between the listing and the read
        if found.state == 'closed' or f'{found.id}.json' != name:
            raise FenceUnreadable(f'{directory}/{name}: misplaced fence record')
        fences.append(found)
    return fences


def any_file(env) -> bool:
    """Whether the guard must fail closed: a pending or active fence file exists, or the
    directory cannot be listed for a reason other than not existing."""
    try:
        return bool(_names(fences_dir(env)))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _prune_closed(env, now_ms: int) -> None:
    directory = _closed_dir(env)
    try:
        names = _names(directory)
    except OSError:
        return
    for name in names:
        path = os.path.join(directory, name)
        try:
            found = _load(path)
        except FenceUnreadable:
            continue
        if found is not None and found.closedAt is not None and now_ms - found.closedAt > CLOSED_PRUNE_MS:
            with contextlib.suppress(OSError):
                _unlink(path)


def install(env, request_id: str, proposal: dict, configuration: str, now_ms: int) -> Fence:
    """Write a pending fence; return an identical pending or active one unchanged."""
    record = Fence(id=_checked(request_id), **{name: proposal[name] for name in _PROPOSAL},
                   configuration=configuration, state='pending', revision=None, closeRevision=None,
                   installedAt=now_ms, attemptAt=None, closedAt=None)
    if record.purpose not in STRONG_PURPOSES:
        raise ValueError(f'purpose {record.purpose!r} is not a strong hold')
    with _store_lock(env) as directory:
        _prune_closed(env, now_ms)
        existing = read(env, request_id)
        if existing is not None:
            if existing.state != 'closed' and existing.proposal() == record.proposal() \
                    and existing.configuration == configuration:
                return existing
            raise FenceConflict(f'request {request_id} already has a different or closed fence')
        if len(_names(directory)) >= FENCE_LIMIT:
            raise FenceFull(f'{FENCE_LIMIT} strong-hold fences are already pending or active')
        _publish(fence_path(env, request_id), record)
        return record


def _replace(record: Fence, **changes) -> Fence:
    return Fence(**{**record.to_json(), **changes})


def _current(env, request_id: str) -> Fence:
    found = _load(fence_path(env, request_id))
    if found is None:
        raise ValueError(f'no pending or active fence for {request_id}')
    return found


def attempt(env, request_id: str, now_ms: int) -> Fence:
    """Record that an open is being started now (the pending settle time counts from it)."""
    with _store_lock(env):
        record = _replace(_current(env, request_id), attemptAt=now_ms)
        _publish(fence_path(env, request_id), record)
        return record


def activate(env, request_id: str, revision: int) -> Fence:
    with _store_lock(env):
        record = _current(env, request_id)
        if record.state == 'active':
            return record
        record = _replace(record, state='active', revision=revision)
        _publish(fence_path(env, request_id), record)
        return record


def close(env, request_id: str, close_revision: int, now_ms: int) -> Fence:
    """Mark the fence closed at Relay's close revision and move it aside; idempotent for
    that revision."""
    with _store_lock(env):
        done = _load(_closed_path(env, request_id))
        if done is not None:
            if done.closeRevision != close_revision:
                raise ValueError(f'fence {request_id} is closed at revision {done.closeRevision}')
            if os.path.exists(fence_path(env, request_id)):   # a close interrupted before its unlink
                _unlink(fence_path(env, request_id))
            return done
        record = _replace(_current(env, request_id), state='closed', closeRevision=close_revision,
                          closedAt=now_ms)
        _private_dir(_closed_dir(env))
        _publish(_closed_path(env, request_id), record)
        _unlink(fence_path(env, request_id))
        _prune_closed(env, now_ms)
        return record


def remove_pending(env, request_id: str) -> None:
    """Remove a fence Relay never opened; ValueError for any other state."""
    with _store_lock(env):
        record = _current(env, request_id)
        if record.state != 'pending':
            raise ValueError(f'fence {request_id} is {record.state}, not pending')
        _unlink(fence_path(env, request_id))


def exempt(fence: Fence, agent_id: str, process: dict | None) -> bool:
    """Only the exemption's exact member with a known process handle."""
    if fence.exemption is None or process is None:
        return False
    return fence.exemption.get('member') == {'agentId': agent_id, 'process': process}
