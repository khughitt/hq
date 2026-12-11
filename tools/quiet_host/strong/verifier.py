"""The verifier's strong-hold answers (shared-subsystem, save-for-shutdown): `authorize`
against the installed fence, `observe` of one recipient's guard, park and process
evidence, and `coverage` of the declared harnesses. Read-only; any unreadable fence or
qualification file raises, so the launcher exits 1 and Relay reads unknown.
docs/quiet-host.md; plan rulings 1, 8, 9, 10 and 21."""
import time

from .. import coverage as quiet_coverage
from .. import fence, parks, process, store
from . import coverage as strong_coverage

__all__ = ['answer', 'authorize', 'coverage', 'observe', 'revision_clock']

TEXT_LIMIT = 256
REF_LIMIT = 4
GAP_LIMIT = 4


def revision_clock() -> int:
    """The observation revision (ruling 9): microseconds, so each verifier process answers
    with a revision later than the last. Tests replace this attribute."""
    return time.time_ns() // 1000

_PROPOSAL = ('purpose', 'scope', 'deadline', 'exemption', 'externalGaps')


def _is_time(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def authorize(request: dict, paths: strong_coverage.Paths, env, now_ms: int) -> dict:
    """Only the local user at revision zero, before the deadline, for a matching pending or
    active fence whose pinned configuration is still current."""
    current = strong_coverage.configuration(paths)
    quiet_coverage.load(paths.quiet)
    strong_coverage.load_strong(paths.strong)
    installed = _installed(env, request)
    deadline = request.get('deadline')
    authorized = (request.get('issuer') == {'kind': 'local-user'} and request.get('revision') == 0
                  and _is_time(deadline) and deadline > now_ms and installed is not None
                  and installed.state in ('pending', 'active')
                  and all(request.get(name) == getattr(installed, name) for name in _PROPOSAL)
                  and installed.configuration == current
                  and not (installed.purpose == 'save-for-shutdown' and installed.exemption is not None))
    return {'request': request, 'authorized': authorized,
            'configuration': installed.configuration if installed is not None else current}


def _installed(env, request: dict) -> fence.Fence | None:
    try:
        return fence.read(env, request.get('id'))
    except ValueError:   # not a request UUID: no fence can match (FenceUnreadable still raises)
        return None


def _text(value: str) -> str:
    """One Relay text value: no control characters, at most 256 bytes."""
    clean = ''.join(' ' if ord(c) < 32 or 127 <= ord(c) < 160 else c for c in value)
    return clean.encode()[:TEXT_LIMIT].decode('utf-8', 'ignore') or '-'


def _observation(configuration: str, observed_at: int, refs=(), missing=None, park=None, resources=False,
                 handoff=False, state=None, discharged=False) -> dict:
    return {'revision': revision_clock(), 'configuration': configuration, 'observedAt': observed_at,
            'refs': [_text(ref) for ref in refs][:REF_LIMIT], 'park': park, 'resources': resources,
            'handoff': handoff, 'fence': state, 'discharged': discharged,
            'missing': None if missing is None else _text(missing)}


def _evidence(env, request: dict, request_id: str):
    """(binding, its strong entry, the recipient handle) when the guard recorded this
    incarnation under this fence; None otherwise."""
    recipient = request.get('recipient')
    if not isinstance(recipient, dict) or not isinstance(recipient.get('agentId'), str):
        return None
    binding = store.read_binding(env, recipient['agentId'])
    handle = recipient.get('process')
    if (binding is None or not isinstance(handle, dict) or binding.process != handle or binding.overflow
            or not isinstance(binding.strong.get(request_id), dict)):
        return None
    return binding, binding.strong[request_id], handle


def observe(request: dict, paths: strong_coverage.Paths, env, now_ms: int, proc: str = '/proc',
            cgroup_root: str = '/sys/fs/cgroup') -> dict:
    """One recipient's strong-hold evidence, in the order the plan decides (Task 5)."""
    current = strong_coverage.configuration(paths)
    entries = quiet_coverage.load(paths.quiet)
    strong = strong_coverage.load_strong(paths.strong)
    installed = _installed(env, request)
    if installed is None:
        return _observation(current, now_ms, missing='no HQ fence for this hold')
    pinned = installed.configuration
    revision = request.get('revision')
    if request.get('permitted') == 'discharge':
        if installed.state == 'closed' and installed.closeRevision == revision:
            return _observation(pinned, now_ms, refs=[f'fence closed at revision {revision}'], discharged=True)
        return _observation(pinned, now_ms, missing=f'fence not closed at revision {revision}')
    if installed.state == 'closed':
        return _observation(pinned, now_ms, missing=f'hold closed at revision {installed.closeRevision}')
    if request.get('purpose') != installed.purpose or request.get('scope') != installed.scope:
        return _observation(pinned, now_ms, missing='frame does not match the installed fence')
    found = _evidence(env, request, installed.id)
    if found is None:
        return _observation(pinned, now_ms, missing='no guard evidence for this binding')
    if pinned != current:
        return _observation(pinned, now_ms, refs=['qualification changed since the hold opened'],
                            missing='guard coverage lost', state='lost')
    binding, entry, handle = found
    harness = binding.agentId.split(':', 1)[0]
    qualified = strong.get(harness)
    shutdown = installed.purpose == 'save-for-shutdown'
    route = qualified is not None and qualified.sustained and not qualified.gaps
    sealed = entry.get('sealedAt') is not None
    sustained = sealed and route
    stored = entry.get('park') if isinstance(entry.get('park'), dict) else None
    collected = stored.get('collectedAt') if stored is not None else None
    fresh = isinstance(collected, int) and collected <= now_ms and now_ms - collected <= parks.PARK_EVIDENCE_AGE_MS
    park = stored.get('disposition') if fresh else None
    handoff = bool(stored.get('handoff')) if fresh else False
    if shutdown and not (qualified is not None and qualified.shutdown):
        handoff = False
    busy = None
    resources = False
    if sealed:
        if binding.inFlight:
            busy = 'a tool call is still running'
        else:
            resident = entries[harness].resident if harness in entries else ()
            accounted = process.accounted(handle, resident, proc, cgroup_root)
            if accounted is None:
                busy = 'the session\'s processes cannot be accounted'
            elif accounted:
                busy = accounted[0]
            else:
                resources = True
    reasons = []
    if not route:
        reasons.append(f'{harness} has no qualified strong-hold route')
    if not sealed:
        reasons.append('closeout not sealed')
    if not fresh:
        reasons.append(f'park not verified in the last {parks.PARK_EVIDENCE_AGE_MS // 1000} s')
    elif park is None and stored.get('missing'):
        reasons.append(stored['missing'])
    if busy is not None:
        reasons.append(busy)
    if shutdown and not (qualified is not None and qualified.shutdown):
        reasons.append(f'{harness} has no qualified resource evidence for shutdown')
    elif shutdown and fresh and not handoff:
        reasons.append('handoff next step missing')
    held = sustained and park is not None and resources and (not shutdown or handoff)
    refs = ['guard evidence for this incarnation', *((stored.get('refs') or []) if fresh else [])]
    if resources:
        refs.append('no competing process in the session\'s cgroup')
    missing = None if held else '; '.join(reasons) or 'hold evidence incomplete'
    return _observation(pinned, collected if park is not None else now_ms, refs=refs, missing=missing, park=park,
                        resources=resources, handoff=handoff, state='sustained' if sustained else 'entry')


def coverage(request: dict, paths: strong_coverage.Paths, env, now_ms: int) -> dict:
    """Whether every declared harness is qualified for this hold under the fence it opened
    with: complete with refs, or the first four gaps."""
    current = strong_coverage.configuration(paths)
    quiet_coverage.load(paths.quiet)
    strong = strong_coverage.load_strong(paths.strong)
    declared = strong_coverage.declared(paths.harnesses)
    installed = _installed(env, request)
    gaps = []
    if (installed is None or installed.state != 'active' or request.get('purpose') != installed.purpose
            or request.get('scope') != installed.scope):
        gaps.append('no active HQ fence for this hold')
    if installed is not None and not (request.get('configuration') == installed.configuration == current):
        gaps.append('configuration changed since issuance')
    for harness in declared:
        entry = strong.get(harness)
        if entry is None:
            gaps.append(f'{harness} has no strong-hold entry')
        elif not entry.sustained or entry.gaps:
            gaps.append(f'{harness}: {entry.gaps[0] if entry.gaps else "no sustained strong-hold route"}')
        elif request.get('purpose') == 'save-for-shutdown' and not entry.shutdown:
            gaps.append(f'{harness} has no qualified resource evidence for shutdown')
    complete = not gaps
    refs = [f'fence {installed.id} active', f'{len(declared)} harnesses qualified'] if complete else []
    return {'revision': revision_clock(), 'observedAt': now_ms, 'complete': complete,
            'refs': [_text(ref) for ref in refs], 'gaps': [_text(gap) for gap in gaps[:GAP_LIMIT]]}


def answer(request: dict, paths: strong_coverage.Paths, env, now_ms: int, proc: str = '/proc',
           cgroup_root: str = '/sys/fs/cgroup') -> dict:
    call = request.get('call')
    if call == 'authorize':
        return authorize(request, paths, env, now_ms)
    if call == 'observe':
        return {'request': request, 'observation': observe(request, paths, env, now_ms, proc, cgroup_root)}
    if call == 'coverage':
        return {'request': request, 'coverage': coverage(request, paths, env, now_ms)}
    raise ValueError(f'unknown strong-hold call {call!r}')
