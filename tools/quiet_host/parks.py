"""Request-linked Tasks parks: what `hq quiesce verify` reads from Tasks and the park
evidence it derives for one binding (plan rulings 4, 5, 6 and 8).

HQ only reads Tasks, through its public CLI: `tasks claims --json` (the claim store,
whatever each task's status) and `tasks list --parked --all-projects --json`. A read
that fails, times out, has the wrong shape or carries warnings is no read."""
import re

from turn_pause.record import Frozen

from .store import CLAIM_LIMIT

__all__ = ['CLOSEOUT_CLAIM_AGE_MS', 'HANDOFF_MIN_BYTES', 'PARK_EVIDENCE_AGE_MS', 'TASKS_TIMEOUT_S',
           'TasksUnavailable', 'TasksView', 'evidence', 'link_token', 'read_tasks', 'sessions', 'tasks_bin']

PARK_EVIDENCE_AGE_MS = 20_000
CLOSEOUT_CLAIM_AGE_MS = 120_000
TASKS_TIMEOUT_S = 15
HANDOFF_MIN_BYTES = 16
REASON_COUNT = 3
_TOKEN = re.compile(r'hold:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


class TasksUnavailable(Exception):
    """Tasks could not be read completely; nothing is stored from a partial read."""


class TasksView(Frozen):
    """claims: (task, session, host, pid, live); parks: (task, session, host, next_step, at)."""
    __slots__ = _fields = ('claims', 'parks')


def link_token(request_id: str) -> str:
    """The text a park's next step carries to link it to a strong hold."""
    return f'hold:{request_id}'


def tasks_bin(env) -> str:
    return env.get('HQ_TASKS') or 'tasks'


def _read(env, argv: list[str], key: str) -> list:
    import json   # the guard imports this module for link_token: keep its import set small
    import subprocess
    try:
        out = subprocess.run([tasks_bin(env), *argv], env=env, capture_output=True, text=True, check=False,
                             stdin=subprocess.DEVNULL, timeout=TASKS_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise TasksUnavailable(f'tasks {argv[0]} took over {TASKS_TIMEOUT_S} s') from None
    except OSError as error:
        raise TasksUnavailable(f'tasks {argv[0]}: {error}') from None
    if out.returncode != 0:
        raise TasksUnavailable(f'tasks {argv[0]} exited {out.returncode}: {out.stderr.strip()[:200]}')
    try:
        reply = json.loads(out.stdout)
    except ValueError:
        raise TasksUnavailable(f'tasks {argv[0]} printed no JSON') from None
    if not isinstance(reply, dict) or not isinstance(reply.get(key), list):
        raise TasksUnavailable(f'tasks {argv[0]} gave no {key} list')
    if reply.get('warnings'):
        raise TasksUnavailable(f'tasks {argv[0]} warned: {str(reply["warnings"])[:200]}')
    return reply[key]


def _text(value) -> str | None:
    return value if isinstance(value, str) else None


def read_tasks(env) -> TasksView:
    claims = []
    for item in _read(env, ['claims', '--json'], 'claims'):
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            raise TasksUnavailable('tasks claims gave a claim without an id')
        pid = item.get('pid')
        claims.append((item['id'], _text(item.get('session')), _text(item.get('host')),
                       pid if isinstance(pid, int) and not isinstance(pid, bool) else None, item.get('live')))
    parked = []
    for item in _read(env, ['list', '--parked', '--all-projects', '--json'], 'tasks'):
        park = item.get('park') if isinstance(item, dict) else None
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not isinstance(park, dict):
            continue
        parked.append((item['id'], _text(park.get('session')), _text(park.get('host')),
                       _text(park.get('next_step')) or '', park.get('at')))
    return TasksView(claims=tuple(claims), parks=tuple(parked))


def sessions(agent_id: str) -> tuple[frozenset[str], frozenset[str]] | None:
    """The Tasks claim-session and park-session forms of a binding, or None when its
    harness's sessions cannot be attributed."""
    harness, _, native = agent_id.partition(':')
    if not native:
        return None
    if harness == 'claude-code':
        return frozenset({native, agent_id}), frozenset({f'claude:{native}', agent_id, native})
    if harness == 'codex':
        return frozenset({native, agent_id}), frozenset({agent_id})
    return None


def _handoff(next_step: str) -> bool:
    return len(_TOKEN.sub('', next_step).strip().encode()) >= HANDOFF_MIN_BYTES


def evidence(view: TasksView, agent_id: str, host: str, owns, request_id: str, claims: list[str], now_ms: int,
             others: frozenset[str] = frozenset()) -> tuple[list[str], list[str], dict]:
    """(the grown claim list, the claims held now, the strong record's park dict).
    `owns(pid)` says whether a claim's recorded pid is this binding's process (True), provably
    another's (False) or cannot be placed (None); `others` are the claim-session forms of
    every other known binding and of the exempt member."""
    def park(disposition, handoff, missing, refs):
        return {'disposition': disposition, 'handoff': handoff, 'missing': missing, 'refs': refs,
                'collectedAt': now_ms}

    forms = sessions(agent_id)
    if forms is None:
        harness = agent_id.split(':', 1)[0]
        return list(claims), [], park(None, False, f'{harness} sessions cannot be attributed to Tasks claims', [])
    claim_forms, park_forms = forms

    def mine(session, pid) -> bool:
        return session in claim_forms or (pid is not None and owns(pid) is True)

    current = sorted({task for task, session, where, pid, _ in view.claims if where == host and mine(session, pid)})
    grown = sorted(set(claims) | set(current))
    if len(grown) > CLAIM_LIMIT:
        return list(claims), current[:CLAIM_LIMIT], park(None, False, f'more than {CLAIM_LIMIT} claims', [])
    for task, session, where, pid, live in view.claims:
        if where != host or live is False or session in claim_forms or session in others:
            continue
        if pid is None or owns(pid) is None:
            return grown, current, park(None, False, f'{task} is claimed on this host by a session HQ cannot '
                                                     'attribute', [])
    token = link_token(request_id)
    reasons, linked = [], []
    for task in grown:
        holders = [(session, where, pid) for t, session, where, pid, _ in view.claims if t == task]
        found = [next_step for t, session, where, next_step, _ in view.parks
                 if t == task and where == host and session in park_forms and token in next_step]
        if any(where == host and mine(session, pid) for session, where, pid in holders):
            reasons.append(f'{task} is still claimed')
        elif holders:
            reasons.append(f'{task} was started by another session')
        elif not found:
            reasons.append(f'{task} has no request-linked park')
        else:
            linked.append(found[0])
    if reasons:
        return grown, current, park(None, False, '; '.join(reasons[:REASON_COUNT]), [])
    if not grown:
        return grown, current, park('empty', True, None, ['tasks: no claim held'])
    return grown, current, park('all', all(_handoff(text) for text in linked), None,
                                [f'tasks: {len(linked)} request-linked park(s)'])
