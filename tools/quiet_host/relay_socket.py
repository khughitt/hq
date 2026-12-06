"""Relay's state paths, the bounded `quiet-host.lookup` socket client and the registry
row read. Every failure is an `unknown` lookup: the guard then allows the call."""
import os
import socket
import time

from turn_pause.record import Frozen, jdumps, jloads

__all__ = ['LOOKUP_TIMEOUT_S', 'Lookup', 'lookup', 'registry_process', 'state_dir']

LOOKUP_TIMEOUT_S = 0.25
REPLY_LIMIT = 64 * 1024


class Lookup(Frozen):
    """state 'known'|'unknown'; obligations ((id, expiresAt ms), ...); reason for unknown."""
    __slots__ = _fields = ('state', 'obligations', 'reason')


def state_dir(env) -> str:
    if env.get('RELAY_STATE_DIR'):
        return env['RELAY_STATE_DIR']
    base = env.get('XDG_STATE_HOME') or os.path.join(env['HOME'], '.local', 'state')
    return os.path.join(base, 'relay')


def _unknown(reason: str) -> Lookup:
    return Lookup(state='unknown', obligations=(), reason=reason)


def _obligations(value, now_ms: int):
    if not isinstance(value, list):
        return None
    out = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id']:
            return None
        expires = item.get('expiresAt')
        if not isinstance(expires, int) or isinstance(expires, bool) or expires < 0:
            return None
        if expires > now_ms:
            out.append((item['id'], expires))
    return tuple(out)


def lookup(agent_id: str, env, now_ms: int, timeout_s: float = LOOKUP_TIMEOUT_S) -> Lookup:
    deadline = time.monotonic() + timeout_s
    req_id = int.from_bytes(os.urandom(4), 'big') | 1
    path = os.path.join(state_dir(env), 'serve.sock')
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout_s)
            conn.connect(path)
            conn.sendall((jdumps({'reqId': req_id, 'op': 'quiet-host.lookup', 'agentId': agent_id}) + '\n').encode())
            buffer = b''
            while True:
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    message = jloads(line.decode())
                    if not isinstance(message, dict) or 'reqId' not in message:
                        continue   # a push, not our reply
                    if message.get('reqId') != req_id:
                        return _unknown('mismatched reply')
                    if message.get('ok') is not True:
                        error = message.get('error')
                        code = error.get('code') if isinstance(error, dict) else None
                        return _unknown(f'relay refused: {code or "error"}')
                    found = _obligations(message.get('obligations'), now_ms)
                    if found is None:
                        return _unknown('invalid obligations')
                    return Lookup(state='known', obligations=found, reason=None)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return _unknown('timeout')
                conn.settimeout(remaining)
                chunk = conn.recv(REPLY_LIMIT)
                if not chunk:
                    return _unknown('connection closed')
                buffer += chunk
                if len(buffer) > REPLY_LIMIT:
                    return _unknown('reply over 64 KiB')
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return _unknown(f'{type(error).__name__}: {error}')


def registry_process(agent_id: str, env) -> dict | None:
    """The registry row's `process` handle, verbatim; None when absent or unreadable."""
    try:
        with open(os.path.join(state_dir(env), 'agents.json'), encoding='utf-8') as handle:
            snapshot = jloads(handle.read())
    except (OSError, ValueError):
        return None
    if not isinstance(snapshot, dict) or snapshot.get('schema') != 2 or not isinstance(snapshot.get('agents'), dict):
        return None
    row = snapshot['agents'].get(agent_id)
    process = row.get('process') if isinstance(row, dict) else None
    return process if isinstance(process, dict) else None
