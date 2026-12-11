"""The verifier's strong-hold answers (shared-subsystem, save-for-shutdown): `authorize`
against the installed fence. Read-only; any unreadable fence or qualification file
raises, so the launcher exits 1 and Relay reads unknown. docs/quiet-host.md; plan
rulings 1, 10 and 21."""
from . import coverage, fence, strong_coverage

__all__ = ['answer', 'authorize']

_PROPOSAL = ('purpose', 'scope', 'deadline', 'exemption', 'externalGaps')


def _is_time(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def authorize(request: dict, paths: strong_coverage.Paths, env, now_ms: int) -> dict:
    """Only the local user at revision zero, before the deadline, for a matching pending or
    active fence whose pinned configuration is still current."""
    current = strong_coverage.configuration(paths)
    coverage.load(paths.quiet)
    strong_coverage.load_strong(paths.strong)
    try:
        installed = fence.read(env, request.get('id'))
    except ValueError:   # not a request UUID: no fence can match
        installed = None
    deadline = request.get('deadline')
    authorized = (request.get('issuer') == {'kind': 'local-user'} and request.get('revision') == 0
                  and _is_time(deadline) and deadline > now_ms and installed is not None
                  and installed.state in ('pending', 'active')
                  and all(request.get(name) == getattr(installed, name) for name in _PROPOSAL)
                  and installed.configuration == current
                  and not (installed.purpose == 'save-for-shutdown' and installed.exemption is not None))
    return {'request': request, 'authorized': authorized,
            'configuration': installed.configuration if installed is not None else current}


def answer(request: dict, paths: strong_coverage.Paths, env, now_ms: int, proc: str = '/proc',
           cgroup_root: str = '/sys/fs/cgroup') -> dict:
    call = request.get('call')
    if call == 'authorize':
        return authorize(request, paths, env, now_ms)
    raise ValueError(f'strong-hold call {call!r} is not answered yet')
