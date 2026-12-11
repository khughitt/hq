"""The guard's strong-hold side: which fences apply to a binding, the closeout judgement,
entrant registration, notices and the Stop backstop. The fences are local files, so a
covered write is refused without asking Relay (plan rulings 1, 2, 3, 12, 13 and 16);
`guard` combines this with its quiet-host path. docs/quiet-host.md."""
from turn_pause.record import Frozen

from .. import closeout, control, fence, relay_socket, store, text
from ..parks import CLOSEOUT_CLAIM_AGE_MS

__all__ = ['Strong', 'applicable', 'backstop', 'judge', 'notice', 'refusal', 'register', 'touch']


class Strong(Frozen):
    """The strong fences this binding is held under (exempt ones dropped), whether the fence
    state is unreadable, and the binding's registry process handle."""
    __slots__ = _fields = ('fences', 'unreadable', 'process')

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(f.id for f in self.fences)


def applicable(env, key: str, process: dict | None) -> Strong | None:
    """None when no pending or active fence applies to this binding: the quiet path runs alone."""
    if not fence.any_file(env):
        return None
    try:
        fences = fence.applicable(env)
    except fence.FenceUnreadable:
        return Strong(fences=(), unreadable=True, process=process)
    mine = tuple(sorted((f for f in fences if not fence.exempt(f, key, process)),
                        key=lambda f: (f.installedAt, f.id)))
    return Strong(fences=mine, unreadable=False, process=process) if mine else None


def touch(record: store.Binding, strong: Strong, now: int) -> None:
    """Count this guard event on every applicable fence (verify's seal compares the count)."""
    for item in strong.fences:
        record.strong_entry(item.id, now)['events'] += 1


def _writable(record: store.Binding | None, strong: Strong, now: int) -> tuple[frozenset | None, str | None]:
    """The task ids this binding may note, attach or park now (plan ruling 3), or None and
    the step that is missing."""
    held = []
    for item in strong.fences:
        entry = record.strong.get(item.id) if record is not None else None
        park = entry.get('park') if entry else None
        if not park:
            return None, f'run hq quiesce verify {item.id} first; it records the claims you may park'
        if not entry.get('accepted'):
            return None, (f'accept the hold first with relay broadcast accept {item.id} --revision '
                          f'{item.revision or 1} --receipt-id <receipt operation id>, then run hq quiesce verify '
                          f'{item.id} again')
        if now - park.get('collectedAt', 0) > CLOSEOUT_CLAIM_AGE_MS:
            return None, f'run hq quiesce verify {item.id} again; its claim record is over 120 s old'
        held.append(frozenset(entry.get('current') or ()))
    return frozenset.intersection(*held), None


def _sealed(record: store.Binding | None, strong: Strong) -> bool:
    if record is None:
        return False
    return any((record.strong.get(i) or {}).get('sealedAt') is not None for i in strong.ids)


def judge(harness: str, tool: str, tool_input: dict, record: store.Binding | None, strong: Strong,
          now: int) -> closeout.Verdict:
    if strong.unreadable:
        call = control.classify(harness, tool, tool_input if isinstance(tool_input, dict) else {})
        if call.kind in ('hold', 'control'):
            return closeout.Verdict(True, call.kind, None)
        return closeout.Verdict(False, 'covered', None)
    sealed = _sealed(record, strong)
    claims, missing = _writable(record, strong, now)
    verdict = closeout.judge(harness, tool, tool_input, claims, strong.ids, sealed)
    if not verdict.admit and claims is None and not sealed and verdict.kind in ('write', 'park'):
        verdict = verdict._replace(reason=missing)
    return verdict


def refusal(harness: str, record: store.Binding | None, strong: Strong, verdict: closeout.Verdict, env) -> str:
    if strong.unreadable:
        return text.FENCE_UNREADABLE
    reasons = {i: store.read_reason(env, i) for i in strong.ids}
    return text.strong_refusal(harness, strong.fences, reasons, _sealed(record, strong), verdict.reason)


def notice(harness: str, strong: Strong) -> str:
    return text.FENCE_UNREADABLE if strong.unreadable else text.strong_notice(harness, strong.fences)


def register(env, key: str, record: store.Binding | None, strong: Strong) -> dict[str, bool | None]:
    """Ask Relay to record this binding as an entrant of each active fence it has not yet
    entered (`broadcast.enter`, ENTER_TIMEOUT_S each); never on a pending fence."""
    if record is None or strong.process is None:
        return {}
    results = {}
    for item in strong.fences:
        if item.state == 'active' and (record.strong.get(item.id) or {}).get('entered') is not True:
            results[item.id] = relay_socket.enter(key, strong.process, item.id, item.revision, item.scope, env)
    return results


def backstop(harness: str, record: store.Binding, strong: Strong, coverage_path: str) -> dict | None:
    """Block one natural Stop of an unsealed binding refused under a strong fence, only where
    the quiet-host entry enables the backstop (plan ruling 16; off in the seed)."""
    if strong.unreadable:
        return None
    pending = [f for f in strong.fences if (record.strong.get(f.id) or {}).get('refused') is not None
               and record.strong[f.id].get('sealedAt') is None]
    if not pending:
        return None
    from .. import coverage   # tomllib only on this rare path: the guard's import set stays small
    entry = coverage.load(coverage_path).get(harness)
    if entry is None or not entry.stop_backstop:
        return None
    return {'decision': 'block', 'reason': text.strong_stop_reason(harness, pending[0])}
