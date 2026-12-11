"""Classify a tool call, or a process argv, as a hold command, another control call, or
competing work. Only an exact hold-command form counts; anything compound is competing."""
import re
import shlex
from collections import namedtuple

__all__ = ['Call', 'admitted_under_hold', 'classify', 'hold_command']

_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_SHELL_META = frozenset(';|&$`()<>\n')
# Per verb: flags that take a value, and flags that stand alone (Task 1 and relay quiet-host).
_FORMS = {
    ('hq', 'quiesce'): {
        'wait': ({'--slice', '--attachment-id'}, {'--json'}),
        'status': (set(), {'--json'}),
        'verify': ({'--operation-id'}, {'--json'}),
        'release': ({'--operation-id'}, {'--json'}),
        'extend': ({'--revision', '--expires', '--operation-id'}, {'--json'}),
    },
    ('relay', 'quiet-host'): {
        'wait': ({'--slice-ms', '--attachment-id'}, set()),
        'status': (set(), {'--verified'}),
        'received': (set(), set()),
        'check': (set(), set()),
        'close': ({'--operation-id'}, set()),
        'extend': ({'--revision', '--expires-at', '--operation-id'}, set()),
        'watch': (set(), set()),
    },
    # Relay's own recipient and issuer commands for strong holds (plan ruling 18).
    ('relay', 'broadcast'): {
        'lookup': (set(), set()),
        'read': (set(), set()),
        'status': (set(), set()),
        'received': ({'--revision', '--operation-id'}, set()),
        'accept': ({'--revision', '--operation-id', '--receipt-id'}, set()),
        'decline': ({'--revision', '--operation-id', '--receipt-id', '--reason'}, set()),
        'check': ({'--revision', '--operation-id'}, set()),
        'close': ({'--revision', '--operation-id'}, set()),
    },
}
# Verbs that name no request id.
_ID_LESS = frozenset({('relay', 'broadcast', 'lookup')})
# Verbs admitted under a hold only for a request the binding is held under.
_OWN_REQUEST = frozenset({'wait', 'received', 'check'})
# Waits on the harness's own children: probed hook names (hook-tool-names, codex 0.166.0);
# Claude Code's TaskOutput is unprobed and listed for qualification (hq-50b5f3).
_CONTROL_TOOLS = {'codex': frozenset({'collaborationwait_agent', 'clocksleep'}),
                  'claude-code': frozenset({'TaskOutput'})}
_SHELL_TOOLS = {'claude-code': frozenset({'Bash'}), 'codex': frozenset({'Bash'})}


# kind 'hold' | 'control' | 'competing'; for a hold command its verb, request id and family
# ('hq quiesce', 'relay quiet-host' or 'relay broadcast').
Call = namedtuple('Call', 'kind verb request_id family', defaults=(None, None, None))


COMPETING = Call('competing')


def hold_command(argv: list[str]) -> tuple[str, str | None] | None:
    """(verb, request UUID) when argv is exactly a hold-command form, else None; the
    id-less `relay broadcast lookup` gives (verb, None)."""
    if tuple(argv[:3]) in _ID_LESS:
        return (argv[2], None) if len(argv) == 3 else None
    if len(argv) < 4:
        return None
    verbs = _FORMS.get((argv[0], argv[1]))
    if verbs is None or argv[2] not in verbs or not _UUID.fullmatch(argv[3]):
        return None
    valued, single = verbs[argv[2]]
    rest = argv[4:]
    i = 0
    while i < len(rest):
        flag = rest[i]
        if flag in single:
            i += 1
        elif flag in valued and i + 1 < len(rest) and not rest[i + 1].startswith('--'):
            i += 2
        else:
            return None
    return argv[2], argv[3]


def _command_argv(tool_input: dict) -> list[str] | None:
    command = tool_input.get('command')
    if not isinstance(command, str) or any(ch in _SHELL_META for ch in command):
        return None
    try:
        return shlex.split(command)
    except ValueError:
        return None


def classify(harness: str, tool: str, tool_input: dict) -> Call:
    if tool in _CONTROL_TOOLS.get(harness, ()):
        return Call('control')
    if tool in _SHELL_TOOLS.get(harness, ()) and isinstance(tool_input, dict):
        argv = _command_argv(tool_input)
        form = hold_command(argv) if argv else None
        if form:
            return Call('hold', form[0], form[1], f'{argv[0]} {argv[1]}')
    return COMPETING


def admitted_under_hold(call: Call, obligations: frozenset[str]) -> bool:
    """Whether a call may run while the binding is held under `obligations`."""
    if call.kind == 'control':
        return True
    if call.kind == 'hold':
        return call.verb not in _OWN_REQUEST or call.request_id in obligations
    return False
