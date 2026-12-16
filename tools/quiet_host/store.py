"""The private quiesce directory: request reasons and per-binding guard evidence.

$XDG_STATE_HOME/hq/quiesce (else ~/.local/state/hq/quiesce), mode 0700, files 0600;
separate from turn-pause's hq/pause. Every bound is fixed here."""
import fcntl
import os
import re
import time

from turn_pause.record import jdumps, jloads

__all__ = ['BINDING_LIMIT', 'Binding', 'CLAIM_LIMIT', 'IN_FLIGHT_LIMIT', 'REASON_LIMIT', 'REQUEST_LIMIT',
           'STRONG_LIMIT', 'StoreFull',
           'agent_ids', 'binding_key', 'binding_path', 'quiesce_dir', 'read_binding', 'read_reason', 'save_reason',
           'update']

REASON_LIMIT = 64
BINDING_LIMIT = 256
IN_FLIGHT_LIMIT = 64
REQUEST_LIMIT = 8
STRONG_LIMIT = 16
CLAIM_LIMIT = 32
IDLE_PRUNE_S = 7 * 86400
SCHEMA = 1
_UNSAFE = re.compile(r'[^A-Za-z0-9._-]')


class StoreFull(Exception):
    """The bounded directory holds its maximum number of records."""


def quiesce_dir(env) -> str:
    base = env.get('XDG_STATE_HOME') or os.path.join(env['HOME'], '.local', 'state')
    return os.path.join(base, 'hq', 'quiesce')


def _private_dir(path: str) -> str:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _write(path: str, text: str) -> None:
    tmp = f'{path}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(text)
    os.replace(tmp, path)


# Request reasons (ruling 4)

def _reason_path(env, request_id: str) -> str:
    return os.path.join(quiesce_dir(env), 'requests', f'{request_id}.json')


def save_reason(env, request_id: str, reason: str) -> None:
    """Store the request's reason, dropping the oldest stored reasons so that at most
    REASON_LIMIT remain (a dropped reason only leaves `status` without it)."""
    directory = _private_dir(os.path.join(_private_dir(quiesce_dir(env)), 'requests'))
    path = _reason_path(env, request_id)
    others = []
    for name in os.listdir(directory):
        other = os.path.join(directory, name)
        if name.endswith('.json') and other != path:
            try:
                others.append((os.stat(other).st_mtime, other))
            except OSError:
                pass
    for _, other in sorted(others)[:max(0, len(others) - REASON_LIMIT + 1)]:
        try:
            os.unlink(other)
        except OSError:
            pass
    _write(path, jdumps({'id': request_id, 'reason': reason}))


def read_reason(env, request_id: str) -> str | None:
    try:
        with open(_reason_path(env, request_id), encoding='utf-8') as handle:
            data = jloads(handle.read())
    except (OSError, ValueError):
        return None
    reason = data.get('reason') if isinstance(data, dict) else None
    return reason if isinstance(reason, str) else None


# Binding evidence (Task 3)

def binding_key(harness: str, payload: dict) -> str:
    """The Relay registry agent id the guard looks up for this hook call."""
    session, agent = payload.get('session_id'), payload.get('agent_id')
    if not isinstance(session, str) or not session:
        raise ValueError('hook payload has no session_id string')
    if harness == 'claude-code':
        return f'claude-code:{session}'
    if harness == 'codex':
        return f'codex:{agent}' if isinstance(agent, str) and agent else f'codex:{session}'
    raise ValueError(f'no quiet-host binding for harness {harness!r}')


_FIELDS = {
    'agentId': None, 'process': None, 'revision': 1, 'inFlight': dict, 'overflow': False, 'lastLookup': None,
    'requests': dict, 'lastPromptAt': None, 'lastActivityAt': None, 'waitInTurn': False, 'lastStopAt': None,
    'stopWithWait': False, 'strong': dict,
}


_SYNC = dict(pendingRevision=None, syncedRevision=0, observationRevision=0, terminalReason=None, closedSeen=False)


class Binding:
    """One binding incarnation's guard evidence (schema 1). `requests` maps a quiet-host
    request id to {seen, refused, discharged, promptAfter, unknownPrompt, continued};
    `strong` maps a strong-hold request id to {seen, events, entered, refused, verifyAt,
    claims, current, accepted, park, sealedAt} (docs/quiet-host.md)."""
    __slots__ = tuple(_FIELDS)

    def __init__(self, **values):
        for name, default in _FIELDS.items():
            value = values.get(name, default() if callable(default) else default)
            object.__setattr__(self, name, value)

    def to_json(self) -> dict:
        return {'schema': SCHEMA, **{name: getattr(self, name) for name in _FIELDS}}

    @classmethod
    def from_json(cls, data) -> 'Binding':
        if not isinstance(data, dict) or data.get('schema') != SCHEMA:
            raise ValueError('not a schema-1 binding record')
        record = cls(**{name: data[name] for name in _FIELDS if name in data})
        for entry in record.requests.values():
            if 'closedSeen' not in entry and entry.get('continued') is not None:
                entry['closedSeen'] = True
            for key, value in _SYNC.items():
                entry.setdefault(key, value)
        for call in record.inFlight.values():
            call.setdefault('resumeFor', {})
        return record

    def reset(self, process) -> None:
        """A new incarnation: keep the agent id, drop every other field."""
        fresh = Binding(agentId=self.agentId, process=process, revision=self.revision)
        for name in _FIELDS:
            setattr(self, name, getattr(fresh, name))

    def rebind(self, process) -> None:
        """A registry handle that differs from the recorded one starts a new incarnation."""
        if process is not None and process != self.process:
            self.reset(process)

    def note_lookup(self, result, now_ms: int) -> None:
        """Record a quiet-host lookup's state and obligations; discharge refused requests it
        no longer names."""
        self.lastLookup = result.state
        if result.state != 'known':
            return
        named = {request_id for request_id, _ in result.obligations}
        for request_id in sorted(named):
            entry = self.request(request_id, now_ms)
            if entry['closedSeen']:
                entry.update(closedSeen=False, terminalReason=None, discharged=None)
                for call in self.inFlight.values():
                    call['resumeFor'].pop(request_id, None)
            self.due(entry)
        for request_id, entry in self.requests.items():
            if request_id in named:
                continue
            if not entry['closedSeen']:
                entry['closedSeen'] = True
                self.due(entry)
            if entry['refused'] is not None and entry['discharged'] is None:
                entry['discharged'] = now_ms

    def turn_ended(self, refused):
        latest = max(self.lastActivityAt or 0, refused or 0, self.lastPromptAt or 0)
        return self.lastStopAt is not None and not self.stopWithWait and self.lastStopAt > latest

    def due(self, entry):
        if not entry['terminalReason']:
            entry['pendingRevision'] = self.revision + 1

    def strong_entry(self, request_id: str, now_ms: int) -> dict:
        """This incarnation's evidence under one strong hold, created as seen now; the
        oldest-seen drops at STRONG_LIMIT."""
        entry = self.strong.get(request_id)
        if entry is None:
            if len(self.strong) >= STRONG_LIMIT:
                del self.strong[min(self.strong, key=lambda k: self.strong[k]['seen'])]
            entry = {'seen': now_ms, 'events': 0, 'entered': None, 'refused': None, 'verifyAt': None,
                     'claims': [], 'current': [], 'accepted': False, 'park': None, 'sealedAt': None}
            self.strong[request_id] = entry
        return entry

    def request(self, request_id: str, now_ms: int) -> dict:
        """The record of one request, created as seen now; the oldest-seen drops at the bound."""
        entry = self.requests.get(request_id)
        if entry is None:
            if len(self.requests) >= REQUEST_LIMIT:
                del self.requests[min(self.requests, key=lambda k: self.requests[k]['seen'])]
            entry = {'seen': now_ms, 'refused': None, 'discharged': None, 'promptAfter': False,
                     'unknownPrompt': False, 'continued': None, **_SYNC}
            self.requests[request_id] = entry
        return entry

    def add_in_flight(self, call_id: str, tool: str, agent, now_ms: int) -> None:
        if call_id not in self.inFlight and len(self.inFlight) >= IN_FLIGHT_LIMIT:
            del self.inFlight[min(self.inFlight, key=lambda k: self.inFlight[k]['at'])]
            self.overflow = True
        if call_id in self.inFlight:
            self.inFlight[call_id].update(ambiguous=True, resumeFor={})
            return
        self.inFlight[call_id] = {'tool': tool, 'agent': agent, 'at': now_ms, 'resumeFor': {}}

    def drop_in_flight(self, keep) -> None:
        self.inFlight = {k: v for k, v in self.inFlight.items() if keep(k, v)}
        if not self.inFlight:
            self.overflow = False


def _bindings_dir(env) -> str:
    return os.path.join(quiesce_dir(env), 'bindings')


def binding_path(env, key: str) -> str:
    return os.path.join(_bindings_dir(env), _UNSAFE.sub(lambda m: f'%{ord(m.group()):02x}', key) + '.json')


def read_binding(env, key: str) -> Binding | None:
    try:
        with open(binding_path(env, key), encoding='utf-8') as handle:
            return Binding.from_json(jloads(handle.read()))
    except (OSError, ValueError, TypeError):
        return None


def agent_ids(env) -> tuple[str, ...]:
    """The agentId of every readable binding record, sorted."""
    try:
        names = os.listdir(_bindings_dir(env))
    except OSError:
        return ()
    found = set()
    for name in names:
        if not name.endswith('.json'):
            continue
        try:
            with open(os.path.join(_bindings_dir(env), name), encoding='utf-8') as handle:
                agent = Binding.from_json(jloads(handle.read())).agentId
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(agent, str):
            found.add(agent)
    return tuple(sorted(found))


def update(env, key: str, fn, now_ms: int, *, existing_only=False) -> Binding | None:
    """Apply fn to the key's record under the directory lock and save it when it changed
    (bumping `revision`). None when BINDING_LIMIT other records exist (store full)."""
    directory = _private_dir(os.path.join(_private_dir(quiesce_dir(env)), 'bindings'))
    fd = os.open(os.path.join(directory, '.lock'), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + 0.1
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('binding lock busy') from None
                time.sleep(min(remaining, 0.005))
        path = binding_path(env, key)
        names = [n for n in os.listdir(directory) if n.endswith('.json')]
        _prune(directory, names, path)
        record = read_binding(env, key)
        if record is None:
            if existing_only:
                return None
            if len([n for n in os.listdir(directory) if n.endswith('.json')]) >= BINDING_LIMIT:
                return None
            record = Binding(agentId=key, revision=0)
            before = None
        else:
            before = jdumps(record.to_json())
        fn(record)
        if jdumps(record.to_json()) != before:
            record.revision += 1
            _write(path, jdumps(record.to_json()))
        return record
    finally:
        os.close(fd)


def _prune(directory: str, names: list[str], keep: str) -> None:
    cutoff = time.time() - IDLE_PRUNE_S
    for name in names:
        path = os.path.join(directory, name)
        if path == keep:
            continue
        try:
            if os.stat(path).st_mtime < cutoff:
                os.unlink(path)
        except OSError:
            pass
