"""`hq quiesce` for strong holds (shared-subsystem, save-for-shutdown): the fence HQ
installs before Relay opens the hold, and the verbs that drive `relay broadcast`.

Only the local user outside every agent session changes a fence (plan ruling 1). HQ
reads Tasks and never writes it. Every Relay call is `relay broadcast VERB ...`; the
caller (hq_cli.quiesce) passes the relay binary and the values it already checked.
docs/quiet-host.md."""
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone

from quiet_host import coverage, fence, parks, process, store
from quiet_host.strong import coverage as strong_coverage

__all__ = ['CHECK_HELD', 'OPEN_REFUSALS', 'VERDICT_HELD', 'Failure', 'Usage', 'outside_agent', 'relay_code',
           'release', 'render', 'request', 'status', 'verify']

OPEN_REFUSALS = frozenset({'ADMISSION_DISABLED', 'BINDING_UNCONFIRMED', 'INVALID_INPUT', 'VERIFIER_UNAVAILABLE',
                           'FORBIDDEN', 'HOLD_CAPACITY', 'ACQUISITION_EXPIRED', 'ID_CONFLICT'})
CHECK_HELD = frozenset({'quiescent', 'released'})
VERDICT_HELD = frozenset({'all-held', 'ready-for-shutdown', 'released'})
MILESTONES = ('received', 'decision', 'parked', 'quiescent', 'released', 'observation', 'invalidation')
GAP_LIMIT = 4
TEXT_LIMIT = 256
WHOAMI_TIMEOUT_S = 10
RELAY_TIMEOUT_S = 60
_CODE = re.compile(r'relay: ([A-Z][A-Z0-9_]*): ')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


class Usage(Exception):
    """Bad input, refused before any Relay call or write (exit 2)."""


class Failure(Exception):
    """Refused or failed after the usage checks (exit 1); the message says what was kept."""


def relay_code(stderr: str) -> str | None:
    """CODE from Relay's error output: the JSON envelope `{"error": {"detail": "CODE: message"}}`
    that `relay broadcast` prints by default, or the pretty `relay: CODE: message` line."""
    for line in stderr.splitlines():
        detail = (_json(line) or {}).get('error')
        if isinstance(detail, dict) and isinstance(detail.get('detail'), str):
            line = f"relay: {detail['detail']}"
        match = _CODE.match(line)
        if match:
            return match.group(1)
    return None


def _call(relay: str, env, argv: list[str], timeout: float = RELAY_TIMEOUT_S) -> tuple[int, str, str]:
    try:
        out = subprocess.run([relay, *argv], env=env, capture_output=True, text=True, check=False,
                             stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, '', f'relay {" ".join(argv[:2])} timed out after {timeout} s\n'
    except OSError as error:
        return 127, '', f'{relay}: {error}\n'
    return out.returncode, out.stdout, out.stderr


def _json(text: str) -> dict | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def outside_agent(env, relay: str) -> bool | None:
    """True outside every agent binding, False inside one, None when whoami cannot answer."""
    code, out, _ = _call(relay, env, ['whoami', '--json'], WHOAMI_TIMEOUT_S)
    reply = _json(out) if code == 0 else None
    if reply is None or not isinstance(reply.get('status'), str):
        return None
    return reply['status'] == 'outside'


def _text(value: str, flag: str) -> str:
    if not isinstance(value, str) or not value or _CONTROL.search(value) or len(value.encode()) > TEXT_LIMIT:
        raise Usage(f'{flag} must be 1-{TEXT_LIMIT} bytes with no control characters')
    return value


def _usage(args) -> tuple[str, list[str]]:
    if args.expires is not None:
        raise Usage('a strong hold has no expiry: it holds until released; drop --expires')
    if args.exempt_releaser:
        raise Usage('a strong hold is closed by its issuer or the local user; Relay admits no delegated releaser')
    if args.exempt is not None and args.purpose == 'save-for-shutdown':
        raise Usage('save-for-shutdown exempts no session; drop --exempt')
    if (args.exempt is None) != (args.exempt_reason is None):
        raise Usage('--exempt and --exempt-reason go together')
    if args.exempt_reason is not None:
        _text(args.exempt_reason, '--exempt-reason')
    gaps = list(args.external_gap or [])
    if len(gaps) > GAP_LIMIT:
        raise Usage(f'at most {GAP_LIMIT} --external-gap')
    return _text(args.scope, '--scope'), [_text(gap, '--external-gap') for gap in gaps]


def _exemption(args, env, relay: str) -> dict | None:
    if args.exempt is None:
        return None
    code, out, err = _call(relay, env, ['list', '--json'])
    listing = _json(out) if code == 0 else None
    agents = ((listing or {}).get('snapshot') or {}).get('agents') or {}
    row = agents.get(args.exempt) if isinstance(agents, dict) else None
    if not isinstance(row, dict) or not isinstance(row.get('process'), dict):
        raise Failure(f'{args.exempt} has no live registry row with a process handle (relay list --json); '
                      f'nothing written. {err.strip()}'.strip())
    return {'member': {'agentId': args.exempt, 'process': row['process']}, 'reason': args.exempt_reason,
            'releaser': False}


def _pending_message(env, request_id: str) -> str:
    return (f'fence for {request_id} is pending and refuses agent work: rerun this command; if Relay stays '
            f'unavailable, run hq quiesce release {request_id}, or remove {fence.fence_path(env, request_id)} '
            'by hand')


def _same_hold(existing: fence.Fence, proposal: dict) -> bool:
    """A retry: everything but the deadline, which a relative --deadline recomputes."""
    return all(getattr(existing, k) == proposal[k] for k in ('purpose', 'scope', 'exemption', 'externalGaps'))


def _opened(args, env, request_id: str, revision, emit) -> int:
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise Failure(f'Relay gave no revision for {request_id}; {_pending_message(env, request_id)}')
    record = fence.activate(env, request_id, revision)
    emit({'id': request_id, 'revision': revision, 'fence': record.state},
         [f'request {request_id} open (revision {revision}); fence installed; not yet held'])
    return 0


def request(args, env, paths: strong_coverage.Paths, relay: str, now: int, reason: str, deadline: int,
            emit) -> int:
    """Install a pending fence, open the hold, then activate the fence (plan Task 1)."""
    scope, gaps = _usage(args)
    allowed = outside_agent(env, relay)
    if allowed is None:
        raise Failure('relay whoami did not answer; cannot tell whether this is an agent session')
    if not allowed:
        raise Failure('strong holds are issued by the local user outside an agent session')
    exemption = _exemption(args, env, relay)
    proposal = {'purpose': args.purpose, 'deadline': deadline, 'scope': scope, 'exemption': exemption,
                'externalGaps': gaps}
    try:
        with fence.locked(env, args.id):
            return _request(args, env, paths, relay, now, reason, proposal, emit)
    except fence.FenceBusy:
        raise Failure(f'another hq quiesce command is working on {args.id}; retry') from None


def _request(args, env, paths, relay, now, reason, proposal, emit) -> int:
    request_id = args.id
    existing = fence.read(env, request_id)
    retry = existing is not None and existing.state == 'pending' and _same_hold(existing, proposal)
    code, out, err = _call(relay, env, ['broadcast', 'status', request_id])
    if code == 0:
        view = _json(out)
        if retry and view is not None and view.get('id') == request_id:
            return _opened(args, env, request_id, view.get('revision'), emit)
        raise Failure(f'Relay did not confirm the id is unused: {request_id} already names a broadcast; '
                      'nothing written')
    if relay_code(err) != 'NOT_FOUND':
        raise Failure(f'Relay did not confirm the id is unused ({err.strip() or f"exit {code}"}); nothing written')
    if retry:
        if existing.deadline <= now:
            raise Failure(f'the pending fence\'s deadline has passed; run hq quiesce release {request_id}')
        proposal = existing.proposal()
    fence.install(env, request_id, proposal, strong_coverage.configuration(paths), now)
    store.save_reason(env, request_id, reason)
    fence.attempt(env, request_id, now)
    with tempfile.TemporaryDirectory(dir=store.quiesce_dir(env)) as scratch:
        path = os.path.join(scratch, 'proposal.json')
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(proposal, handle)
        code, out, err = _call(relay, env, ['broadcast', 'open', request_id, '--file', path])
    if code != 0:
        refused = relay_code(err)
        if refused in OPEN_REFUSALS:
            fence.remove_pending(env, request_id)
            raise Failure(f'Relay refused the hold ({err.strip()}); fence removed')
        raise Failure(f'{err.strip() or f"relay broadcast open exited {code}"}; {_pending_message(env, request_id)}')
    reply = _json(out)
    return _opened(args, env, request_id, (reply or {}).get('revision'), emit)


# verify (plan Task 4)

class _Target:
    """One row verify collects for and checks: the binding, its process handle, whether
    Relay recorded it as accepted, and whether it is the calling agent's own row."""
    __slots__ = ('agent', 'handle', 'accepted', 'own')

    def __init__(self, agent: str, handle, accepted: bool, own: bool):
        self.agent, self.handle, self.accepted, self.own = agent, handle, accepted, own


def _iso(ms) -> str:
    if not isinstance(ms, int) or isinstance(ms, bool):
        return 'unknown'
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _status(env, relay: str, request_id: str) -> dict:
    code, out, err = _call(relay, env, ['broadcast', 'status', request_id])
    view = _json(out) if code == 0 else None
    if view is None:
        raise Failure(f'relay broadcast status failed ({err.strip() or f"exit {code}"}); nothing verified')
    return view


def _caller(env, relay: str) -> dict:
    code, out, _ = _call(relay, env, ['whoami', '--json'], WHOAMI_TIMEOUT_S)
    reply = _json(out) if code == 0 else None
    if reply is None or not isinstance(reply.get('status'), str):
        raise Failure('relay whoami did not answer; nothing verified')
    if reply['status'] == 'resolved' and isinstance((reply.get('agent') or {}).get('id'), str):
        return reply
    if reply['status'] == 'outside':
        return reply
    raise Failure(f"relay whoami: {reply.get('code') or reply['status']}: {reply.get('message') or ''}; "
                  'nothing verified')


def _accepted(row: dict) -> bool:
    return (((row.get('decision') or {}).get('result') or {}).get('accepted')) is True


def _targets(caller: dict, view: dict) -> list[_Target]:
    if caller['status'] == 'resolved':
        row = view.get('row')
        if not isinstance(row, dict):
            raise Failure(f"{caller['agent']['id']} has no row in this hold; nothing verified")
        return [_Target(caller['agent']['id'], row.get('process'), _accepted(row), True)]
    return [_Target(row.get('agentId'), row.get('process'), _accepted(row), False)
            for row in view.get('rows') or [] if isinstance(row, dict) and isinstance(row.get('agentId'), str)]


def _resident(paths: strong_coverage.Paths, agent: str) -> tuple[str, ...]:
    try:
        entry = coverage.load(paths.quiet).get(agent.split(':', 1)[0])
    except coverage.CoverageError:
        return ()
    return entry.resident if entry is not None else ()


def _drained(record: store.Binding, handle, resident, proc: str, cgroup_root: str) -> bool:
    return not record.inFlight and process.accounted(handle, resident, proc, cgroup_root) == []


def _others(env, agent: str, record: fence.Fence) -> frozenset[str]:
    """The claim-session forms of every other binding and of the exempt member."""
    ids = set(store.agent_ids(env))
    member = (record.exemption or {}).get('member') or {}
    if isinstance(member.get('agentId'), str):
        ids.add(member['agentId'])
    ids.discard(agent)
    forms = set()
    for other in ids:
        found = parks.sessions(other)
        if found is not None:
            forms |= found[0]
    return frozenset(forms)


def _collect(env, request_id: str, record: fence.Fence, targets: list[_Target], paths, now: int, proc: str,
             cgroup_root: str) -> dict[str, list[str]]:
    """Step 3: a drain reading per bound target, one Tasks read, then the stored evidence and
    a seal where every condition holds. Returns each stored target's current claims."""
    readings = {}
    for target in targets:
        binding = store.read_binding(env, target.agent)
        if binding is None or binding.process != target.handle or not isinstance(target.handle, dict):
            continue
        resident = _resident(paths, target.agent)
        entry = binding.strong.get(request_id) or {}
        readings[target.agent] = (entry.get('events', 0), _drained(binding, target.handle, resident, proc,
                                                                    cgroup_root), resident)
    try:
        view = parks.read_tasks(env)
    except parks.TasksUnavailable as error:
        raise Failure(f'{error}; nothing stored') from None
    current = {}
    for target in targets:
        if target.agent not in readings:
            continue
        events, clean, resident = readings[target.agent]
        handle = target.handle

        def owns(pid, handle=handle):
            return process.within(pid, handle, proc, cgroup_root)

        others = _others(env, target.agent, record)

        def apply(binding, target=target, handle=handle, events=events, clean=clean, resident=resident,
                  owns=owns, others=others):
            if binding.process != handle:
                return
            entry = binding.strong_entry(request_id, now)
            grown, held, park = parks.evidence(view, target.agent, handle.get('host'), owns, request_id,
                                               entry['claims'], now, others)
            entry.update(claims=grown, current=held, accepted=target.accepted, park=park)
            current[target.agent] = held
            if (entry['verifyAt'] is not None and entry['sealedAt'] is None and target.accepted
                    and park['disposition'] is not None and clean and entry['events'] == events
                    and _drained(binding, handle, resident, proc, cgroup_root)):
                entry['sealedAt'] = now
        store.update(env, target.agent, apply, now)
    return current


def _check(env, relay: str, request_id: str, revision, target: _Target, operation: str, out) -> str:
    print(f'operation id {operation}', file=out, flush=True)
    argv = ['broadcast', 'check', request_id, '--revision', str(revision), '--operation-id', operation]
    with tempfile.TemporaryDirectory(dir=store.quiesce_dir(env)) as scratch:
        if not target.own:
            path = os.path.join(scratch, 'recipient.json')
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump({'agentId': target.agent, 'process': target.handle}, handle)
            argv += ['--recipient', path]
        code, text, err = _call(relay, env, argv)
    reply = _json(text) if code == 0 else None
    if reply is None or not isinstance(reply.get('outcome'), str):
        raise Failure(f'relay broadcast check for {target.agent} failed ({err.strip() or f"exit {code}"})')
    return reply['outcome']


UNBOUND = 'no process binding; not checked'


def _checks(env, relay: str, request_id: str, revision, targets: list[_Target], operation: str | None,
            out) -> tuple[dict[str, str], bool]:
    """Each row's check outcome. Another agent's row without a process handle is reported,
    not checked, and one row's failed check does not stop the others; the flag says whether
    any check failed."""
    outcomes, failed = {}, False
    for target in targets:
        if not target.own and not isinstance(target.handle, dict):
            outcomes[target.agent] = UNBOUND
            continue
        try:
            outcomes[target.agent] = _check(env, relay, request_id, revision, target,
                                            operation or str(uuid.uuid4()), out)
        except Failure as error:
            print(f'hq quiesce: {error}', file=sys.stderr, flush=True)
            outcomes[target.agent], failed = 'check failed', True
    return outcomes, failed


def _row(row: dict) -> str:
    """The row's open reason (Relay's), else held or released, then the milestones present."""
    label = row.get('reason') or ('released' if row.get('released') else 'held')
    present = ', '.join(name for name in MILESTONES if row.get(name)) or 'no milestones'
    return f'{label}; {present}'


def render(view: dict, record: fence.Fence | None, reason: str | None) -> list[str]:
    """The hold as Relay reports it, with this host's fence, the stored reason, the rows and
    every gap."""
    state = 'closed' if view.get('close') else 'open'
    lines = [f"request {view.get('id')}: {view.get('purpose')} ({view.get('scope')}), {state}, "
             f"revision {view.get('revision')}",
             f"reason: {reason if reason is not None else 'not recorded by this host'}",
             f"deadline: {_iso(view.get('deadline'))}",
             f"fence on this host: {record.state if record is not None else 'none'}"]
    if 'rows' not in view:
        lines.append(f"your row: {_row(view.get('row') or {})}")
        return lines
    lines.append(f"verdict: {view.get('verdict')}")
    lines.append('rows:')
    lines += [f"  {row.get('agentId')}: {_row(row)}" for row in view.get('rows') or []] or ['  (none)']
    lines += [f"missing: {item.get('agentId')}: {item.get('reason')}" for item in view.get('missing') or []
              if isinstance(item, dict)]
    lines += [f"late joiner: {item.get('agentId')}" for item in view.get('lateJoiners') or [] if isinstance(item, dict)]
    external = view['gaps'] if isinstance(view.get('gaps'), list) else (
        record.externalGaps if record is not None else [])
    lines += [f'external gap: {gap}' for gap in external]
    evidence = view.get('coverage')
    if not isinstance(evidence, dict):
        lines.append('coverage: unknown')
        return lines
    lines += [f'coverage gap: {gap}' for gap in evidence.get('gaps') or []]
    if view.get('coverageCurrent') is False:
        lines.append('coverage: not current')
    return lines


def status(args, env, relay: str, emit) -> int:
    """`hq quiesce status ID` for a strong hold: Relay's view and this host's fence; without
    Relay, the fence alone (exit 1)."""
    record = fence.read(env, args.id)
    reason = store.read_reason(env, args.id)
    pending = [_pending_message(env, args.id)] if record is not None and record.state == 'pending' else []
    code, out, err = _call(relay, env, ['broadcast', 'status', args.id])
    view = _json(out) if code == 0 else None
    if view is None:
        if relay_code(err) == 'NOT_FOUND':
            tail = f'Relay has no hold {args.id}: the fence still refuses covered writes'
        else:
            tail = f'Relay unavailable: the fence still refuses covered writes ({err.strip() or f"exit {code}"})'
        lines = [f'request {args.id}: fence on this host: {record.state if record is not None else "none"}',
                 f"reason: {reason if reason is not None else 'not recorded by this host'}", *pending, tail]
        emit({'id': args.id, 'fence': record.state if record is not None else None, 'relay': None}, lines)
        return 1
    emit(view, render(view, record, reason) + pending)
    return 0


def _rows(view: dict) -> list[_Target]:
    return [_Target(row.get('agentId'), row.get('process'), _accepted(row), False)
            for row in view.get('rows') or [] if isinstance(row, dict) and isinstance(row.get('agentId'), str)]


def release(args, env, relay: str, clock, emit) -> int:
    """`hq quiesce release ID` for a strong hold (plan Task 6): close it at Relay, close the
    fence, then check every row's discharge. Task parks stay; no task is resumed."""
    try:
        with fence.locked(env, args.id):
            return _release(args, env, relay, clock, emit)
    except fence.FenceBusy:
        raise Failure(f'another hq quiesce command is working on {args.id}; nothing changed') from None


def _pending(env, relay: str, request_id: str, record: fence.Fence, view, err: str, code: int, clock):
    """A pending fence: only the local user completes or removes it. Returns the activated
    fence, or None when the fence was removed."""
    path = fence.fence_path(env, request_id)
    outside = outside_agent(env, relay)
    if outside is None:
        raise Failure(f'relay whoami did not answer; fence kept. If Relay never opened {request_id}, '
                      f'remove {path} by hand')
    if not outside:
        raise Failure('only the local user outside every agent session releases a pending fence; fence kept')
    if view is not None:
        return fence.activate(env, request_id, view.get('revision'))
    if relay_code(err) == 'NOT_FOUND':
        since = record.attemptAt if record.attemptAt is not None else record.installedAt
        if clock() - since >= fence.PENDING_SETTLE_MS:
            fence.remove_pending(env, request_id)
            return None
        raise Failure('an open may still be in flight; retry in 30 s')
    raise Failure(f'{err.strip() or f"relay broadcast status exited {code}"}; fence kept. If Relay never '
                  f'opened {request_id}, remove {path} by hand')


def _release(args, env, relay, clock, emit) -> int:
    request_id = args.id
    record = fence.read(env, request_id)
    code, text, err = _call(relay, env, ['broadcast', 'status', request_id])
    view = _json(text) if code == 0 else None
    if view is not None and isinstance(view.get('close'), dict) and record.state != 'closed':
        record = fence.close(env, request_id, view['close'].get('revision'), clock())
    if record.state == 'pending':
        record = _pending(env, relay, request_id, record, view, err, code, clock)
        if record is None:
            emit({'id': request_id, 'fence': None}, ['request never opened; fence removed'])
            return 0
    if view is None:
        raise Failure(f'relay broadcast status failed ({err.strip() or f"exit {code}"}); fence kept')
    out = sys.stderr if getattr(args, 'json', False) else sys.stdout
    if record.state == 'active':
        operation = args.operation_id or str(uuid.uuid4())
        print(f'operation id {operation}', file=out, flush=True)
        code, text, err = _call(relay, env, ['broadcast', 'close', request_id, '--revision',
                                             str(view.get('revision')), '--operation-id', operation])
        close = (_json(text) or {}).get('close') if code == 0 else None
        if not isinstance(close, dict):
            raise Failure(f'relay broadcast close failed ({err.strip() or f"exit {code}"}); fence kept')
        record = fence.close(env, request_id, close.get('revision'), clock())
    outcomes, failed = _checks(env, relay, request_id, record.closeRevision, _rows(_status(env, relay, request_id)),
                               None, out)
    final = _status(env, relay, request_id)
    lines = render(final, record, store.read_reason(env, request_id))
    lines += [f'{agent}: {outcome}' for agent, outcome in outcomes.items()]
    lines.append('task parks remain; no task was resumed')
    emit(final, lines)
    if failed:
        return 1
    return 0 if all(outcome == 'released' for outcome in outcomes.values()) else 3


def verify(args, env, relay: str, clock, emit, paths: strong_coverage.Paths, proc: str = '/proc',
           cgroup_root: str = '/sys/fs/cgroup') -> int:
    """`hq quiesce verify ID` for a strong hold (plan Task 4, steps 1-5). Exit 0 when held,
    3 while incomplete, 1 on an error; errors print here and store nothing."""
    try:
        return _verify(args, env, relay, clock, emit, paths, proc, cgroup_root)
    except Failure as error:
        print(f'hq quiesce: {error}', file=sys.stderr, flush=True)
        return 1


def _verify(args, env, relay, clock, emit, paths, proc, cgroup_root) -> int:
    request_id = args.id
    view = _status(env, relay, request_id)
    record = fence.read(env, request_id)
    close = view.get('close')
    if isinstance(close, dict) and record is not None and record.state != 'closed':
        record = fence.close(env, request_id, close.get('revision'), clock())
    caller = _caller(env, relay)
    targets = _targets(caller, view)
    if args.operation_id is not None and len(targets) != 1:
        raise Failure(f'--operation-id replays one row\'s check; this hold has {len(targets)} rows to check')
    current = {}
    if record is not None and record.state == 'active':
        current = _collect(env, request_id, record, targets, paths, clock(), proc, cgroup_root)
    out = sys.stderr if getattr(args, 'json', False) else sys.stdout
    outcomes, failed = _checks(env, relay, request_id, view.get('revision'), targets, args.operation_id, out)
    fresh = _status(env, relay, request_id)
    lines = render(fresh, fence.read(env, request_id), store.read_reason(env, request_id))
    if caller['status'] == 'resolved':
        own = targets[0].agent
        if own in current:
            lines.append(f"claims to park: {', '.join(current[own]) or 'none'}")
        lines.append(f'check: {outcomes[own]}')
        emit(fresh, lines)
        if failed:
            return 1
        return 0 if outcomes[own] in CHECK_HELD else 3
    lines += [f'{agent}: {outcome}' for agent, outcome in outcomes.items()]
    emit(fresh, lines)
    if failed:
        return 1
    if UNBOUND in outcomes.values():
        return 3
    return 0 if fresh.get('verdict') in VERDICT_HELD else 3
