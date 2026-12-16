"""Relay's state paths, the bounded `quiet-host.lookup` and `broadcast.enter` socket
clients and the registry row read. Every lookup failure is an `unknown` lookup: the quiet
guard then allows the call."""
import os
import socket
import time

from turn_pause.record import Frozen, jdumps, jloads

__all__ = ['CheckResult', 'check', 'ENTER_TIMEOUT_S', 'LOOKUP_TIMEOUT_S', 'Lookup', 'enter', 'lookup', 'registry_process',
           'state_dir']

LOOKUP_TIMEOUT_S = 0.25
ENTER_TIMEOUT_S = 0.25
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


def _exchange(frame: dict, env, timeout_s: float) -> tuple[dict | None, str | None]:
    """Send one frame on Relay's socket and return (its reply, None), or (None, why not).
    Pushes (messages without reqId) are skipped."""
    deadline = time.monotonic() + timeout_s

    def remaining_time():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('Relay timeout')
        return left

    req_id = int.from_bytes(os.urandom(4), 'big') | 1
    path = os.path.join(state_dir(env), 'serve.sock')
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(remaining_time())
            conn.connect(path)
            conn.settimeout(remaining_time())
            conn.sendall((jdumps({'reqId': req_id, **frame}) + '\n').encode())
            buffer = b''
            while True:
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    message = jloads(line.decode())
                    if not isinstance(message, dict) or 'reqId' not in message:
                        continue   # a push, not our reply
                    if message.get('reqId') != req_id:
                        return None, 'mismatched reply'
                    return message, None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, 'timeout'
                conn.settimeout(remaining)
                chunk = conn.recv(REPLY_LIMIT)
                if not chunk:
                    return None, 'connection closed'
                buffer += chunk
                if len(buffer) > REPLY_LIMIT:
                    return None, 'reply over 64 KiB'
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return None, f'{type(error).__name__}: {error}'


def lookup(agent_id: str, env, now_ms: int, timeout_s: float = LOOKUP_TIMEOUT_S) -> Lookup:
    message, problem = _exchange({'op': 'quiet-host.lookup', 'agentId': agent_id}, env, timeout_s)
    if message is None:
        return _unknown(problem)
    if message.get('ok') is not True:
        error = message.get('error')
        code = error.get('code') if isinstance(error, dict) else None
        return _unknown(f'relay refused: {code or "error"}')
    found = _obligations(message.get('obligations'), now_ms)
    if found is None:
        return _unknown('invalid obligations')
    return Lookup(state='known', obligations=found, reason=None)


def enter(agent_id: str, process: dict, fence_id: str, revision: int, scope: str, env,
          timeout_s: float = ENTER_TIMEOUT_S) -> bool | None:
    """Register this binding as an entrant of a strong hold (`broadcast.enter`): True when
    Relay recorded it or found it exempt, False when Relay refused, None when it could not
    be asked. The answer never changes the guard's decision (plan ruling 13)."""
    frame = {'op': 'broadcast.enter', 'actor': {'agentId': agent_id, 'process': process}, 'id': fence_id,
             'revision': revision, 'scope': scope}
    message, _ = _exchange(frame, env, timeout_s)
    if message is None:
        return None
    if message.get('ok') is not True:
        return False
    return message.get('registered') is True or message.get('exempt') is True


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


class CheckResult(Frozen):
    """Outcome of one recipient refresh. Only observed carries row evidence."""
    __slots__ = _fields = ('state', 'reason', 'row')


def _failure(reply):
    error = reply.get('error')
    if reply.get('ok') is False and isinstance(error, dict):
        if error.get('code') == 'NOT_FOUND':
            return CheckResult('terminal', 'pruned', None)
        if (error.get('code') == 'FORBIDDEN'
                and error.get('message') == 'no quiet-host row for this incarnation'):
            return CheckResult('terminal', 'missing-row', None)
    return CheckResult('retry', 'unconfirmed binding or request', None)


def _valid_observation(obs):
    return (isinstance(obs, dict) and type(obs.get('revision')) is int and obs['revision'] > 0
            and all(type(obs.get(k)) is bool for k in ('stopped', 'ended', 'discharged'))
            and obs.get('continued', '') in (None, 'prior-work', 'after-prompt')
            and 'withheld' in obs and (obs['withheld'] is None or isinstance(obs['withheld'], str))
            and (not obs['continued'] or (obs['discharged'] and obs['withheld'] is None))
            and isinstance(obs.get('configuration'), str) and isinstance(obs.get('refs'), list)
            and obs.get('load', '') in ('busy', 'drained', None)
            and 'fenced' in obs and (obs['fenced'] is None or type(obs['fenced']) is bool))


def _valid_view(view, request_id, actor):
    row, revision = view.get('row'), view.get('revision')
    close = view.get('close')
    return (view.get('id') == request_id and type(revision) is int and revision > 0
            and 'close' in view and (close is None or
                (isinstance(close, dict) and revision > 1 and close.get('revision') == revision
                 and type(close.get('at')) is int and close.get('reason') in ('explicit', 'expiry')))
            and isinstance(row, dict) and row.get('live') == 'alive'
            and all(row.get(k) == value for k, value in actor.items())
            and type(row.get('unavailable')) is bool and type(row.get('waited')) is bool
            and isinstance(row.get('waits'), list) and 'observation' in row
            and (row['observation'] is None or _valid_observation(row['observation'])))


def check(agent_id: str, process: dict, request_id: str, env, timeout_s: float) -> CheckResult:
    """Measure an advance relative to plain status, including concurrent verification.
    A closed baseline without debt cannot acquire a stopped observation retroactively.
    """
    deadline = time.monotonic() + timeout_s
    actor = {'agentId': agent_id, 'process': process}
    frame = {'actor': actor, 'id': request_id}
    baseline = None
    reason = ''
    for op in ('quiet-host.status', 'quiet-host.check'):
        query = dict(frame, op=op)
        if baseline is None:
            query['verified'] = False
        reply, error = _exchange(query, env, deadline - time.monotonic())
        if reply is None:
            return CheckResult('retry', reason or (error or 'no reply')[:120], None)
        if reply.get('ok') is not True:
            failure = _failure(reply)
            return CheckResult('retry', reason, None) if reason else failure
        if not _valid_view(reply, request_id, actor):
            return CheckResult('retry', reason or 'invalid recipient view', None)
        row = reply['row']
        if baseline is None:
            baseline = reply
            prior = row['observation']
            if reply['close'] and not row['waited'] and not (prior and prior['stopped']):
                reason = 'no-debt'
            continue
        obs = row['observation']
        if (row['unavailable'] or obs is None or reply['revision'] != baseline['revision']
                or reply['close'] != baseline['close'] or obs['revision'] <= (prior['revision'] if prior else 0)):
            return CheckResult('retry', reason or 'no fresh observation', None)
        return CheckResult('observed', reason, dict(row, closed=reply['close'] is not None))
