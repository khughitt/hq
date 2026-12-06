"""The quiet-host guard: one native hook call in, at most one JSON object out.

Before each competing start it asks Relay afresh (`quiet-host.lookup`) and refuses only on
a positive answer; no positive answer is ever cached. Everything else, a crash included,
allows the call. It records the evidence the verifier reads (store.Binding) and never
writes Tasks or signals a process. docs/quiet-host.md; plan rulings 5, 9 and 10."""
import os
import sys
import time

from turn_pause import adapters
from turn_pause.prompt import is_genuine
from turn_pause.record import jdumps, jloads

from . import control, relay_socket, store, text

__all__ = ['handle', 'main', 'now_ms']

USAGE = 'quiet-host-guard --harness claude-code|codex EVENT < native hook payload'
EVENTS = frozenset({'PreToolUse', 'PostToolUse', 'PostToolUseFailure', 'Stop', 'SubagentStop', 'UserPromptSubmit',
                    'SessionStart'})
PAYLOAD_LIMIT = 1024 * 1024
TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
COVERAGE_PATH = os.path.join(os.path.dirname(TOOLS_DIR), 'local', 'harnesses', 'quiet-host-coverage.toml')
PROC = '/proc'


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _args(argv: list[str]) -> tuple[str, str]:
    if len(argv) != 3 or argv[0] != '--harness' or argv[1] not in adapters.HARNESSES:
        raise ValueError(f'{USAGE}; got {argv!r}')
    return argv[1], argv[2]


def main(argv: list[str], stdin=None, stdout=None, stderr=None, env=os.environ) -> int:
    """Always exits 0. Prints a refusal or a notice, or nothing (the call proceeds)."""
    stdin = stdin or sys.stdin.buffer
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    event = argv[-1] if argv else '?'
    try:
        harness, event = _args(argv)
        raw = stdin.read(PAYLOAD_LIMIT + 1)
        if len(raw) > PAYLOAD_LIMIT:
            raise ValueError(f'hook payload over {PAYLOAD_LIMIT} bytes')
        payload = jloads(raw.decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('hook payload is not a JSON object')
        output = handle(harness, event, payload, env, now_ms())
        if output is not None:
            stdout.write(jdumps(output) + '\n')
            stdout.flush()
    except BaseException as error:  # fail open: the call proceeds
        message = f'{type(error).__name__}: {error}'.replace('\n', ' ')
        print(f'quiet-host-guard: {event}: {message}', file=stderr)
    return 0


def _context(event: str, body: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': body}}


def _deny(reason: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


def _bind(record: store.Binding, key: str, env, force: bool) -> None:
    """Ruling 9: the incarnation is the registry row's process handle."""
    if record.process is None or force:
        process = relay_socket.registry_process(key, env)
        if process is not None and process != record.process:
            record.reset(process)


def _note_lookup(record: store.Binding, result, now: int) -> None:
    """Record the lookup's state and obligations; discharge refused requests it no longer names."""
    record.lastLookup = result.state
    if result.state != 'known':
        return
    named = {request_id for request_id, _ in result.obligations}
    for request_id in sorted(named):
        record.request(request_id, now)
    for request_id, entry in record.requests.items():
        if entry['refused'] is not None and entry['discharged'] is None and request_id not in named:
            entry['discharged'] = now


def _latch(record: store.Binding, now: int) -> None:
    """Ruling 5: the first admitted competing start after discharge fixes `continued`."""
    for entry in record.requests.values():
        if entry['discharged'] is not None and entry['continued'] is None and now >= entry['discharged']:
            entry['continued'] = ('unknown' if entry['unknownPrompt'] else
                                  'after-prompt' if entry['promptAfter'] else 'prior-work')


def _earliest(obligations) -> tuple[str, int]:
    return min(obligations, key=lambda pair: (pair[1], pair[0]))


def _notice(harness: str, event: str, obligations) -> dict:
    ordered = sorted(obligations, key=lambda pair: (pair[1], pair[0]))
    return _context(event, text.notice(harness, [request_id for request_id, _ in ordered], ordered[0][1]))


def handle(harness: str, event: str, payload: dict, env, now: int) -> dict | None:
    if event not in EVENTS or adapters.is_summarizer(harness, event, payload):
        return None
    key = store.binding_key(harness, payload)
    agent = adapters.agent_of(payload)
    if event == 'PreToolUse':
        return _pre_tool_use(harness, payload, env, now, key, agent)
    if event in ('PostToolUse', 'PostToolUseFailure'):
        call_id = payload.get('tool_use_id')

        def finished(record):
            _bind(record, key, env, False)
            record.drop_in_flight(lambda k, v: k != call_id)
        store.update(env, key, finished, now)
        return None
    if event in ('Stop', 'SubagentStop'):
        if event == 'SubagentStop' and agent is None:
            return None   # no agent id closes nothing (turn-pause's fallback)

        def stopped(record):
            _bind(record, key, env, False)
            record.drop_in_flight(lambda k, v: v.get('agent') != agent)
            if event == 'Stop':
                record.lastStopAt = now
                record.stopWithWait = record.waitInTurn
                record.waitInTurn = False
        record = store.update(env, key, stopped, now)
        if event != 'Stop' or record is None or payload.get('stop_hook_active') is not False:
            return None
        return _backstop(harness, key, record, env, now)
    result = relay_socket.lookup(key, env, now)
    if event == 'UserPromptSubmit':
        prompt = payload.get('prompt')
        genuine = isinstance(prompt, str) and is_genuine(prompt, harness)

        def prompted(record):
            _bind(record, key, env, False)
            record.drop_in_flight(lambda k, v: v.get('agent') is not None)
            _note_lookup(record, result, now)
            if genuine:
                record.lastPromptAt = now
                for entry in record.requests.values():
                    if entry['refused'] is None or entry['continued'] is not None:
                        continue
                    if result.state != 'known':
                        entry['unknownPrompt'] = True
                    if entry['discharged'] is not None and now >= entry['discharged']:
                        entry['promptAfter'] = True
        store.update(env, key, prompted, now)
    else:   # SessionStart

        def started(record):
            _bind(record, key, env, True)
            _note_lookup(record, result, now)
        store.update(env, key, started, now)
    return _notice(harness, event, result.obligations) if result.obligations else None


def _pre_tool_use(harness: str, payload: dict, env, now: int, key: str, agent) -> dict | None:
    tool = payload.get('tool_name')
    tool_input = payload.get('tool_input')
    call = control.classify(harness, tool if isinstance(tool, str) else '',
                            tool_input if isinstance(tool_input, dict) else {})
    call_id = payload.get('tool_use_id')
    if not isinstance(call_id, str) or not call_id:
        call_id = f'anonymous-{now}'

    def attempt(record):   # written before the lookup, so a drain read in between sees it
        _bind(record, key, env, False)
        record.lastActivityAt = now
        if call.kind == 'hold' and call.verb == 'wait':
            record.waitInTurn = True
        if call.kind == 'competing':
            record.add_in_flight(call_id, tool if isinstance(tool, str) else '?', agent, now)
    store.update(env, key, attempt, now)
    result = relay_socket.lookup(key, env, now)
    named = frozenset(request_id for request_id, _ in result.obligations)
    if result.obligations and not control.admitted_under_hold(call, named):
        def refuse(record):
            _note_lookup(record, result, now)
            record.drop_in_flight(lambda k, v: k != call_id)
            for request_id in sorted(named):
                entry = record.request(request_id, now)
                if entry['refused'] is None:
                    entry['refused'] = now
        store.update(env, key, refuse, now)
        request_id, expires_at = _earliest(result.obligations)
        return _deny(text.refusal(harness, request_id, expires_at))

    def admitted(record):
        _note_lookup(record, result, now)
        if call.kind == 'competing' and not result.obligations:
            _latch(record, now)
    store.update(env, key, admitted, now)
    return None


def _backstop(harness: str, key: str, record: store.Binding, env, now: int) -> dict | None:
    """Ruling 7: block one natural Stop of a session refused under a still-active hold that
    is not waiting for it, only where qualification enables it (off in the seed)."""
    pending = {rid for rid, entry in record.requests.items()
               if entry['refused'] is not None and entry['discharged'] is None}
    if not pending or record.process is None:
        return None
    from . import coverage, process
    entry = coverage.load(COVERAGE_PATH).get(harness)
    if entry is None or not entry.stop_backstop:
        return None
    held = sorted((pair for pair in relay_socket.lookup(key, env, now).obligations if pair[0] in pending),
                  key=lambda pair: (pair[1], pair[0]))
    if not held or any(process.has_wait(record.process, rid, PROC) for rid, _ in held):
        return None
    return {'decision': 'block', 'reason': text.stop_reason(harness, held[0][0], held[0][1])}
