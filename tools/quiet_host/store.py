"""The private quiesce directory: request reasons (and, from Task 3, binding evidence)."""
import json
import os

__all__ = ['REASON_LIMIT', 'StoreFull', 'quiesce_dir', 'read_reason', 'save_reason']

REASON_LIMIT = 64


class StoreFull(Exception):
    """The bounded directory holds its maximum number of records."""


def quiesce_dir(env) -> str:
    """$XDG_STATE_HOME/hq/quiesce, else ~/.local/state/hq/quiesce; separate from hq/pause."""
    base = env.get('XDG_STATE_HOME') or os.path.join(env['HOME'], '.local', 'state')
    return os.path.join(base, 'hq', 'quiesce')


def _private_dir(path: str) -> str:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _write(path: str, data) -> None:
    tmp = f'{path}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(data, handle)
    os.replace(tmp, path)


def _reason_path(env, request_id: str) -> str:
    return os.path.join(quiesce_dir(env), 'requests', f'{request_id}.json')


def save_reason(env, request_id: str, reason: str) -> None:
    """Store the request's reason; StoreFull when REASON_LIMIT other requests hold one."""
    directory = _private_dir(os.path.join(_private_dir(quiesce_dir(env)), 'requests'))
    path = _reason_path(env, request_id)
    held = [name for name in os.listdir(directory) if name.endswith('.json')]
    if not os.path.exists(path) and len(held) >= REASON_LIMIT:
        raise StoreFull(f'{directory} holds {REASON_LIMIT} request reasons')
    _write(path, {'id': request_id, 'reason': reason})


def read_reason(env, request_id: str) -> str | None:
    try:
        with open(_reason_path(env, request_id), encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    reason = data.get('reason') if isinstance(data, dict) else None
    return reason if isinstance(reason, str) else None
