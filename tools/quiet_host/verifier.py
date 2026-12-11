"""The read-only verifier Relay invokes (RELAY_HOLD_VERIFIER): one JSON request in, one
reply out, answering `authorize`, `coverage` and `observe` from HQ-held evidence only.
It makes no call back into Relay. Any failure exits 1 with no output (Relay reads unknown).
Strong-hold purposes go to strong_verifier; the strong qualification file is read only for
them. docs/quiet-host.md; plan rulings 2, 5, 6 and 9."""
import os
import re
import sys
import time

from turn_pause.record import jdumps, jloads

from . import coverage, fence, process, store
from .strong import verifier as strong_verifier
from .strong.coverage import Paths

__all__ = ['answer', 'main', 'turn_pause_withheld']

IO_LIMIT = 64 * 1024
REF_LIMIT = 4
TEXT_LIMIT = 256
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


def _text(value: str) -> str:
    clean = _CONTROL.sub(' ', value).strip() or '?'
    return clean.encode()[:TEXT_LIMIT].decode('utf-8', 'ignore')


def _is_time(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def authorize(request: dict, now_ms: int) -> bool:
    """Only the local user, for quiet-host, with a finite future expiry later than the deadline."""
    if request.get('issuer') != {'kind': 'local-user'} or request.get('purpose') != 'quiet-host':
        return False
    expires = request.get('expiresAt')
    if not _is_time(expires) or expires <= now_ms:
        return False
    if request.get('revision') == 0:
        deadline = request.get('deadline')
        if not _is_time(deadline) or not deadline < expires:
            return False
        exemption, releaser = request.get('exemption'), request.get('releaser')
        if releaser is not None and (not isinstance(exemption, dict) or releaser != exemption.get('member')):
            return False
    return True


def coverage_records(entries: dict) -> list[dict]:
    return [{'harness': e.harness, 'version': e.version, 'mode': e.mode, 'configuration': e.configuration,
             'covered': e.covered and not e.gaps, 'gaps': list(e.gaps)} for e in entries.values()]


def turn_pause_withheld(env, agent_id: str) -> str | None:
    """A turn-pause pause on the binding's root, as withheld text (ruling 6)."""
    from turn_pause.state import Store, state_path
    harness, _, native = agent_id.partition(':')
    if harness not in ('claude-code', 'codex') or not native:
        return None
    turn_store = Store(state_path(env))
    try:
        root = native if turn_store.read(harness, native) is not None else turn_store.root_for_agent(harness, native)
        state = turn_store.read(harness, root) if root else None
    except (OSError, ValueError):
        return None
    if state is None or not state.paused:
        return None
    return _text(f'turn-pause pause ({state.paused}) on the session root')


def observe(request: dict, entries: dict, env, now_ms: int, proc: str) -> dict:
    member = request['member']
    agent_id, handle = member['agentId'], member['process']
    request_id = request['id']
    closed = 'discharged' in request['slots']
    harness = agent_id.split(':', 1)[0]
    entry = entries.get(harness)
    refs: list[str] = []
    missing: list[str] = []
    obs = {'fenced': None, 'load': None, 'stopped': False, 'ended': False, 'discharged': False, 'continued': None,
           'withheld': None, 'root': None}
    record = store.read_binding(env, agent_id)
    counted = record is not None and record.process == handle and not record.overflow
    if not counted:
        missing.append('no guard evidence for this binding')
    live = process.alive(handle, proc)
    # fenced: a covered route and a guard whose lookups are answered for this incarnation
    if entry is None:
        missing.append(f'{harness} has no qualified quiet-host route')
    elif not entry.covered or entry.gaps:
        missing.append(f'{harness} uncovered: ' + ('; '.join(entry.gaps) or 'not qualified'))
    elif counted and record.lastLookup == 'known':
        obs['fenced'] = True
        refs.append('guard lookups answered for this incarnation')
    elif counted:
        missing.append('guard lookups failing open')
    # load: the guard's in-flight ledger and live competing descendants
    if counted and record.inFlight:
        obs['load'] = 'busy'
        calls = sorted(record.inFlight.values(), key=lambda v: v.get('at') or 0)
        refs.insert(0, _text(f'{len(calls)} call(s) in flight, first {calls[0].get("tool")}'))
    elif counted and live is True:
        found = process.competing(handle, [w.get('process') for w in request.get('waits') or []],
                                  entry.resident if entry else (), proc)
        if found is None:
            missing.append('process scan over its bound')
        elif found:
            obs['load'] = 'busy'
            refs[:0] = [_text(r) for r in found[:2]]
        else:
            obs['load'] = 'drained'
            refs.append('no call in flight and no competing child process')
    elif counted:
        missing.append('member process not alive' if live is False else 'member liveness unknown on this host')
    entry_record = record.requests.get(request_id) if counted else None
    refused = entry_record.get('refused') if entry_record else None
    if refused is not None:
        obs['stopped'] = True
        refs.append('guard refused a start under this request')
    if counted and record.lastStopAt is not None and not record.stopWithWait:
        waits_alive = any(process.alive(w.get('process') or {}, proc) is not False
                          for w in request.get('waits') or [])
        latest = max(record.lastActivityAt or 0, refused or 0, record.lastPromptAt or 0)
        if record.lastStopAt > latest and not waits_alive:
            obs['ended'] = True
            refs.append('turn ended after the last activity')
    if closed:
        obs['discharged'] = True
        refs.append('the guard keeps no cached fence')
        continued = entry_record.get('continued') if entry_record else None
        withheld = turn_pause_withheld(env, agent_id)
        if withheld:
            obs['withheld'] = withheld
            refs.append(withheld)
        elif continued in ('prior-work', 'after-prompt'):
            obs['continued'] = continued
            refs.append(f'first start after release: {continued}')
        elif continued == 'unknown':
            missing.append('continuation order unknown: a prompt came while lookups failed')
    revision = max(record.revision if record else 0, request.get('evidenceRevision') or 0) + 1
    configuration = entry.configuration if entry else 'unqualified'
    return {'revision': revision, 'configuration': configuration, 'refs': [_text(r) for r in refs[:REF_LIMIT]],
            **obs, 'missing': _text('; '.join(missing)) if missing else None}


def answer(request: dict, paths: Paths, env, now_ms: int, proc: str = '/proc',
           cgroup_root: str = '/sys/fs/cgroup') -> dict:
    if not isinstance(request, dict) or request.get('schema') != 1:
        raise ValueError('not a schema-1 request')
    if request.get('purpose') in fence.STRONG_PURPOSES:
        return strong_verifier.answer(request, paths, env, now_ms, proc, cgroup_root)
    call = request.get('call')
    if call == 'authorize':
        coverage.load(paths.quiet)   # an unreadable qualification file answers nothing
        return {'request': request, 'authorized': authorize(request, now_ms)}
    entries = coverage.load(paths.quiet)
    if call == 'coverage':
        return {'request': request, 'coverage': coverage_records(entries)}
    if call == 'observe':
        return {'request': request, 'observation': observe(request, entries, env, now_ms, proc)}
    raise ValueError(f'unknown call {call!r}')


def main(stdin, stdout, paths: Paths, env) -> int:
    try:
        raw = stdin.read(IO_LIMIT + 1)
        if len(raw) > IO_LIMIT:
            raise ValueError(f'request over {IO_LIMIT} bytes')
        reply = jdumps(answer(jloads(raw), paths, env, time.time_ns() // 1_000_000)) + '\n'
        if len(reply.encode()) > IO_LIMIT:
            raise ValueError(f'reply over {IO_LIMIT} bytes')
    except Exception as error:
        print(f'quiet-host-verifier: {type(error).__name__}: {error}'.replace('\n', ' '), file=sys.stderr)
        return 1
    stdout.write(reply)
    stdout.flush()
    return 0
