"""The quiet-host guard: one native hook call in, at most one JSON object out.

Before each competing start it asks Relay afresh (`quiet-host.lookup`) and refuses only on
a positive answer; no positive answer is ever cached. Under a strong-hold fence (a local
file, strong_guard) every covered write is refused without asking Relay, and while a
pending or active fence file exists a crash on PreToolUse refuses the call. Otherwise
anything it cannot judge, a crash included, allows the call. It records the evidence the
verifier reads (store.Binding) and never writes Tasks or signals a process.
docs/quiet-host.md; plan rulings 5, 9 and 10."""
import os
import sys
import time

from turn_pause import adapters
from turn_pause.prompt import is_genuine
from turn_pause.record import jdumps, jloads

from . import control, fence, relay_socket, store, text
from .strong import guard as strong_guard

__all__ = ['handle', 'main', 'now_ms']

USAGE = 'quiet-host-guard --harness claude-code|codex EVENT < native hook payload'
EVENTS = frozenset({'PreToolUse', 'PostToolUse', 'PostToolUseFailure', 'Stop', 'SubagentStop', 'UserPromptSubmit',
                    'SessionStart'})
PAYLOAD_LIMIT = 1024 * 1024
TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
COVERAGE_PATH = os.path.join(os.path.dirname(TOOLS_DIR), 'local', 'harnesses', 'quiet-host-coverage.toml')
PROC = '/proc'
# `hq quiesce` verbs that serve a strong hold (status, receipt and verification).
STRONG_HQ_VERBS = frozenset({'verify', 'status', 'release'})


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _args(argv: list[str]) -> tuple[str, str]:
    if len(argv) != 3 or argv[0] != '--harness' or argv[1] not in adapters.HARNESSES:
        raise ValueError(f'{USAGE}; got {argv!r}')
    return argv[1], argv[2]


def _large_start(raw: bytes) -> dict:
    """Recover complete top-level identity fields before a large tool_input.

    Never search inside the tool input for a session id or classify a truncated
    command as a control operation. Missing identity takes the usual error path.
    """
    import json  # Keep the ordinary hook path free of the standard decoder.

    prefix = raw.decode('utf-8', errors='surrogateescape')
    decoder = json.JSONDecoder()
    fields = {}
    pos = 0

    def consume(token):
        nonlocal pos
        while pos < len(prefix) and prefix[pos] in ' \r\t\n':
            pos += 1
        if not prefix.startswith(token, pos):
            raise ValueError('invalid oversized hook header')
        pos += len(token)

    consume('{')
    while True:
        consume('')
        name, pos = decoder.raw_decode(prefix, pos)
        if not isinstance(name, str):
            raise ValueError('invalid oversized hook header')
        consume(':')
        if name == 'tool_input':
            fields['_oversized'] = True
            return fields
        consume('')
        value, pos = decoder.raw_decode(prefix, pos)
        if name in ('session_id', 'agent_id', 'tool_use_id', 'tool_name'):
            fields[name] = value
        consume(',')


def main(argv: list[str], stdin=None, stdout=None, stderr=None, env=os.environ) -> int:
    """Always exits 0. Prints a refusal or a notice, or nothing (the call proceeds)."""
    stdin = stdin or sys.stdin.buffer
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    event = argv[-1] if argv else '?'
    try:
        harness, event = _args(argv)
        raw = stdin.read(PAYLOAD_LIMIT + 1)
        if len(raw) > PAYLOAD_LIMIT:
            if event != 'PreToolUse' or _fence_present(env):
                raise ValueError(f'hook payload over {PAYLOAD_LIMIT} bytes')
            payload = _large_start(raw)
        else:
            payload = jloads(raw.decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('hook payload is not a JSON object')
        output = handle(harness, event, payload, env, now_ms())
        if output is not None:
            stdout.write(jdumps(output) + '\n')
            stdout.flush()
    except BaseException as error:  # fail open, unless a strong fence file exists
        message = f'{type(error).__name__}: {error}'.replace('\n', ' ')
        print(f'quiet-host-guard: {event}: {message}', file=stderr)
        if event == 'PreToolUse' and _fence_present(env):
            stdout.write(jdumps(_deny(text.FENCE_UNREADABLE)) + '\n')
            stdout.flush()
    return 0


def _fence_present(env) -> bool:
    """Whether a pending or active fence file exists (fail closed). A session environment
    that names no state directory has no fence location (plan ruling 20)."""
    try:
        return fence.any_file(env)
    except KeyError:
        return False
    except BaseException:
        return True


def _context(event: str, body: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': body}}


def _deny(reason: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


REFRESH_TIMEOUT_S = 1.25


def _response_shape(harness, tool, response):
    if tool != 'Bash':
        return None
    if harness == 'codex' and isinstance(response, str):
        return 'codex-string'
    if (harness == 'claude-code' and isinstance(response, dict)
            and response.keys() == {'stdout', 'stderr', 'interrupted', 'isImage', 'noOutputExpected'}
            and isinstance(response['stdout'], str) and isinstance(response['stderr'], str)
            and response['interrupted'] is False and type(response['isImage']) is bool
            and type(response['noOutputExpected']) is bool):
        return 'claude-foreground'
    return None


def _completed(record, harness, event, payload, agent, process):
    uid = payload.get('tool_use_id')
    flight = record.inFlight.get(uid) if isinstance(uid, str) else None
    if (not flight or flight['agent'] != agent or flight['tool'] != payload.get('tool_name')
            or payload.get('hook_event_name') != event or not process or record.process != process):
        return
    record.drop_in_flight(lambda k, v: k != uid)
    if event != 'PostToolUse' or not flight['resumeFor']:
        return
    if any(k in payload for k in ('error', 'denial_reason', 'permission_denial', 'permissionDecision')):
        return
    if any(payload.get(k, False) is not False for k in
           ('is_error', 'isError', 'denied', 'synthetic', 'interrupted', 'cancelled', 'canceled')):
        return
    # The exact foreground shape also excludes error and denial fields on the result.
    if _response_shape(harness, flight['tool'], payload.get('tool_response')) != 'claude-foreground':
        return
    for rid, seen in flight['resumeFor'].items():
        entry = record.requests.get(rid)
        if entry and entry['seen'] == seen and entry['discharged'] is not None and entry['continued'] is None:
            entry['continued'] = ('unknown' if entry['unknownPrompt'] else
                                  'after-prompt' if entry['promptAfter'] else 'prior-work')
            record.due(entry)


def _invalidate_end(record):
    for entry in record.requests.values():
        if entry['refused'] and not entry['continued'] and record.turn_ended(entry['refused']):
            record.due(entry)


def _confirmed(record, entry, row):
    obs = row['observation']
    if row['closed'] != entry['closedSeen'] or obs['revision'] <= entry['observationRevision']:
        return False
    if not row['closed'] and entry['refused'] is not None and not obs['stopped']:
        return False
    if row['closed']:
        if not obs['discharged']:
            return False
        if (entry['continued'] in ('prior-work', 'after-prompt')
                and obs['withheld'] is None and obs['continued'] != entry['continued']):
            return False
    ended = record.turn_ended(entry['refused'])
    if ended and row['waits']:
        from . import process
        ended = all(process.alive(wait['process'], PROC) is False for wait in row['waits'])
    return obs['ended'] == ended


def _refresh(env, key, process, now):
    record = store.read_binding(env, key)
    if not record or record.overflow or record.process != process or record.lastLookup != 'known':
        return
    deadline = time.monotonic() + REFRESH_TIMEOUT_S
    due = [(rid, e) for rid, e in record.requests.items() if e['pendingRevision'] is not None]
    due.sort(key=lambda pair: (pair[1]['refused'] != now, pair[1]['pendingRevision'], pair[1]['syncedRevision'], pair[1]['seen']))
    for rid, entry in due:
        if relay_socket.registry_process(key, env) != process:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print('quiet-host-guard: refresh budget exhausted', file=sys.stderr)
            return
        reply = relay_socket.check(key, process, rid, env, remaining)
        terminal = reply.reason if reply.state == 'terminal' else None
        if reply.reason == 'no-debt' and entry['refused'] is not None:
            terminal = 'missed-refusal'
            if not reply.row or not reply.row['observation']['discharged']:
                terminal += ': discharge unconfirmed'
        if terminal:
            print(f'quiet-host-guard: {terminal}', file=sys.stderr)
        elif reply.state != 'observed' or not _confirmed(record, entry, reply.row):
            print(f'quiet-host-guard: refresh pending: {reply.reason or "facts not confirmed"}', file=sys.stderr)
            continue

        def settle(current):
            target = current.requests.get(rid)
            if (current.process != process or not target or target['seen'] != entry['seen']
                    or target['pendingRevision'] != entry['pendingRevision']):
                return
            if terminal:
                target['terminalReason'] = terminal
            else:
                target['syncedRevision'] = entry['pendingRevision']
                target['observationRevision'] = reply.row['observation']['revision']
            target['pendingRevision'] = None
        store.update(env, key, settle, now, existing_only=True)


def _earliest(obligations) -> tuple[str, int]:
    return min(obligations, key=lambda pair: (pair[1], pair[0]))


def _notice(harness: str, event: str, obligations, strong) -> dict | None:
    parts = []
    if obligations:
        ordered = sorted(obligations, key=lambda pair: (pair[1], pair[0]))
        parts.append(text.notice(harness, [request_id for request_id, _ in ordered], ordered[0][1]))
    if strong is not None:
        parts.append(strong_guard.notice(harness, strong))
    return _context(event, '\n\n'.join(parts)) if parts else None


def handle(harness: str, event: str, payload: dict, env, now: int) -> dict | None:
    if event not in EVENTS or adapters.is_summarizer(harness, event, payload):
        return None
    key = store.binding_key(harness, payload)
    agent = adapters.agent_of(payload)
    # Ruling 9: the incarnation is the registry row's process handle, re-read on every event:
    # a SessionStart can run before Relay's own hook rewrites the row.
    process = relay_socket.registry_process(key, env)
    strong = strong_guard.applicable(env, key, process)
    result = None

    def lookup():
        nonlocal result
        result = relay_socket.lookup(key, env, now)
        return result

    output = _event(harness, event, payload, env, now, key, agent, process, strong, lookup)
    if strong is not None:
        _register(env, key, strong, now)
    if process and result and result.state == 'known':
        try:
            _refresh(env, key, process, now)
        except Exception as error:
            # An advisory refresh must never undo a native refusal.
            print(f'quiet-host-guard: refresh failed: {type(error).__name__}', file=sys.stderr)
    return output


def _bound(process, strong, now: int, fn=None):
    """An update that rebinds the incarnation, counts the event under each strong fence, then
    applies fn."""
    def apply(record):
        record.rebind(process)
        if strong is not None:
            strong_guard.touch(record, strong, now)
        if fn is not None:
            fn(record)
    return apply


def _register(env, key: str, strong, now: int) -> None:
    """Plan ruling 13: register entrants after the decision; the reply never changes it."""
    results = strong_guard.register(env, key, store.read_binding(env, key), strong)
    if results:
        def entered(record):
            for request_id, result in results.items():
                record.strong_entry(request_id, now)['entered'] = result
        store.update(env, key, entered, now)


def _event(harness: str, event: str, payload: dict, env, now: int, key: str, agent, process,
           strong, lookup) -> dict | None:
    if event == 'PreToolUse':
        return _pre_tool_use(harness, payload, env, now, key, agent, process, strong, lookup)
    result = None
    if event in ('PostToolUse', 'PostToolUseFailure', 'Stop', 'SubagentStop'):
        old = store.read_binding(env, key)
        if old and old.process == process and any(
                e['pendingRevision'] or not e['closedSeen'] or (e['refused'] and not e['continued'])
                for e in old.requests.values() if not e['terminalReason'] or not e['closedSeen']):
            result = lookup()
    if event in ('PostToolUse', 'PostToolUseFailure'):
        def complete(record):
            if result:
                record.note_lookup(result, now)
            _completed(record, harness, event, payload, agent, process)
        store.update(env, key, _bound(process, strong, now, complete), now)
        return None
    if event in ('Stop', 'SubagentStop'):
        if event == 'SubagentStop' and agent is None:
            if strong is not None:
                store.update(env, key, _bound(process, strong, now), now)
            return None   # no agent id closes nothing (turn-pause's fallback)

        def stopped(record):
            if result:
                record.note_lookup(result, now)
            record.drop_in_flight(lambda k, v: v.get('agent') != agent)
            if event == 'Stop':
                record.lastStopAt = now
                record.stopWithWait = record.waitInTurn
                record.waitInTurn = False
                for entry in record.requests.values():
                    if entry['refused'] and not entry['continued']:
                        record.due(entry)
        record = store.update(env, key, _bound(process, strong, now, stopped), now)
        if event != 'Stop' or record is None or payload.get('stop_hook_active') is not False:
            return None
        if strong is not None:
            blocked = strong_guard.backstop(harness, record, strong, COVERAGE_PATH)
            if blocked is not None:
                return blocked
        return _backstop(harness, record, result)
    result = lookup()
    if event == 'UserPromptSubmit':
        prompt = payload.get('prompt')
        genuine = isinstance(prompt, str) and is_genuine(prompt, harness)

        def prompted(record):
            record.drop_in_flight(lambda k, v: v.get('agent') is not None)
            record.note_lookup(result, now)
            if genuine:
                _invalidate_end(record)
                record.lastPromptAt = now
                for entry in record.requests.values():
                    if entry['refused'] is None or entry['continued'] is not None:
                        continue
                    if result.state != 'known':
                        entry['unknownPrompt'] = True
                    if entry['discharged'] is not None and now >= entry['discharged']:
                        entry['promptAfter'] = True
        store.update(env, key, _bound(process, strong, now, prompted), now)
    else:   # SessionStart
        store.update(env, key, _bound(process, strong, now, lambda record: record.note_lookup(result, now)), now)
    return _notice(harness, event, result.obligations, strong)


def _pre_tool_use(harness: str, payload: dict, env, now: int, key: str, agent, process, strong, lookup) -> dict | None:
    tool = payload.get('tool_name')
    tool = tool if isinstance(tool, str) else ''
    tool_input = payload.get('tool_input')
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    call = control.classify(harness, tool, tool_input)
    oversized = bool(payload.get('_oversized'))
    call_id = payload.get('tool_use_id')
    if not isinstance(call_id, str) or not call_id:
        call_id = f'anonymous-{now}'

    def attempt(record):   # written before the lookup, so a drain read in between sees it
        _invalidate_end(record)
        record.lastActivityAt = now
        if call.kind == 'hold' and call.verb == 'wait':
            record.waitInTurn = True
        if call.kind == 'competing':
            record.add_in_flight(call_id, tool or '?', agent, now)
    record = store.update(env, key, _bound(process, strong, now, attempt), now)
    result = lookup()
    named = frozenset(request_id for request_id, _ in result.obligations)
    quiet_admits = not result.obligations or control.admitted_under_hold(call, named)

    def refuse(strong_refused: bool):
        def apply(record):
            record.note_lookup(result, now)
            record.drop_in_flight(lambda k, v: k != call_id)
            if not quiet_admits:
                for request_id in sorted(named):
                    entry = record.request(request_id, now)
                    if entry['refused'] is None:
                        entry['refused'] = now
            if strong_refused:
                for request_id in strong.ids:
                    entry = record.strong_entry(request_id, now)
                    if entry['refused'] is None:
                        entry['refused'] = now
        store.update(env, key, apply, now)

    def quiet_refusal() -> str:
        request_id, expires_at = _earliest(result.obligations)
        return text.refusal(harness, request_id, expires_at)

    if strong is None:
        if not quiet_admits:
            refuse(False)
            return _deny(quiet_refusal())

        def admitted(record):
            record.note_lookup(result, now)
            if oversized:
                record.drop_in_flight(lambda k, v: k != call_id)
                return
            flight = record.inFlight.get(call_id)
            if (call.kind == 'competing' and result.state == 'known' and not result.obligations
                    and flight and not flight.get('ambiguous') and payload.get('tool_use_id') == call_id
                    and process and record.process == process and flight['at'] == now):
                flight['resumeFor'] = {rid: e['seen'] for rid, e in record.requests.items()
                                       if e['discharged'] is not None and e['discharged'] <= now
                                       and e['continued'] is None}
        store.update(env, key, admitted, now)
        return None
    verdict = strong_guard.judge(harness, tool, tool_input, record, strong, now)
    if not verdict.admit:
        refuse(True)
        return _deny(strong_guard.refusal(harness, record, strong, verdict, env))
    # Plan ruling 19: a request-linked park, and a hold call for an applicable strong id, pass
    # a quiet-host hold; every other admitted call needs the quiet path's admission too.
    strong_own = (verdict.kind == 'hold' and call.request_id in strong.ids
                  and (call.family == 'relay broadcast' or call.verb in STRONG_HQ_VERBS))
    if verdict.kind != 'park' and not strong_own and not quiet_admits:
        refuse(False)
        return _deny(text.quiet_under_strong(quiet_refusal(), strong.fences))

    def admitted_strong(record):   # no quiet continuation is latched while a strong fence applies
        record.note_lookup(result, now)
        if oversized:
            record.drop_in_flight(lambda k, v: k != call_id)
        if strong_own and call.verb == 'verify':
            record.strong_entry(call.request_id, now)['verifyAt'] = now
    store.update(env, key, admitted_strong, now)
    return None


def _backstop(harness: str, record: store.Binding, result) -> dict | None:
    """Ruling 7: block one natural Stop of a session refused under a still-active hold that
    is not waiting for it, only where qualification enables it (off in the seed)."""
    pending = {rid for rid, entry in record.requests.items()
               if entry['refused'] is not None and entry['discharged'] is None}
    if not pending or not result or record.process is None:
        return None
    from . import coverage, process
    entry = coverage.load(COVERAGE_PATH).get(harness)
    if entry is None or not entry.stop_backstop:
        return None
    held = sorted((pair for pair in result.obligations if pair[0] in pending),
                  key=lambda pair: (pair[1], pair[0]))
    if not held or any(process.has_wait(record.process, rid, PROC) for rid, _ in held):
        return None
    return {'decision': 'block', 'reason': text.stop_reason(harness, held[0][0], held[0][1])}
