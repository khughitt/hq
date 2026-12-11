"""Classify a tool call under a strong fence (plan rulings 2, 3 and 4).

Every call is a covered write unless it is a hold or control call, a closeout read, or
an exact owner-bound `tasks note|attach|park` form on a task this binding may write. A
shell command counts only when it is one plain `tasks` command: no `$`, backtick, newline
or unquoted shell metacharacter anywhere. docs/quiet-host.md."""
import shlex
from collections import namedtuple

from . import control
from .parks import link_token

__all__ = ['Verdict', 'judge']

# kind: 'hold' | 'control' | 'read' | 'write' | 'park' | 'covered'
Verdict = namedtuple('Verdict', 'admit kind reason')

# Claude Code tools that only read (unprobed hook names, listed for qualification).
READ_TOOLS = {'claude-code': frozenset({'Read', 'Grep', 'Glob', 'TaskStop'})}
SHELL_TOOLS = {'claude-code': frozenset({'Bash'}), 'codex': frozenset({'Bash'})}
TASKS_READS = frozenset({'show', 'list', 'prime'})
TASKS_WRITES = {'note': 'write', 'attach': 'write', 'park': 'park'}
# Per closeout form: (options that take a value, positional count as (min, max)).
FORMS = {'note': (frozenset(), (1, 1)),
         'attach': (frozenset({'--name', '--caption'}), (1, None)),
         'park': (frozenset({'--waiting-on', '--reason'}), (1, 1))}
_ANYWHERE = frozenset('$`\n\r\\')
_UNQUOTED = frozenset('();<>|&*?[]{}~!#')
COVERED = ('this call is a covered write under a strong hold: only hold and control calls, closeout reads and '
           'request-linked parks of your own claims may run')
SEALED = 'your work under this hold is parked; end the turn'
REWRITE = 'rewrite the command without $ or backticks, on one line'
PLAIN = 'run one plain tasks command, with no unquoted shell punctuation'


def _scan(command: str) -> str | None:
    """Why the command is not one plain word list, or None."""
    if any(ch in _ANYWHERE for ch in command):
        return REWRITE
    quote = None
    for ch in command:
        if quote:
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif ch in _UNQUOTED:
            return PLAIN
    return PLAIN if quote else None


def _positionals(verb: str, rest: list[str]) -> list[str] | None:
    """The positional arguments of a closeout form, or None when it carries an option the
    form does not need (`-C`, `--stdin`, `--expect-*`, a decision flag, a bare `--`), a valued
    option without its value, or the wrong number of positionals."""
    valued, (low, high) = FORMS[verb]
    found = []
    items = iter(rest)
    for token in items:
        name, joined, _ = token.partition('=')
        if name in valued and name.startswith('--'):
            if not joined and next(items, None) is None:
                return None
        elif token.startswith('-') and token != '-':
            return None
        else:
            found.append(token)
    return found if len(found) >= low and (high is None or len(found) <= high) else None


def _verify_first(request_ids: tuple[str, ...]) -> str:
    return f'run hq quiesce verify {" ".join(request_ids)} first; it records the claims you may park'


def _tasks(argv: list[str], claims, request_ids, sealed: bool) -> Verdict:
    verb = argv[1] if len(argv) > 1 else None
    if verb in TASKS_READS or argv[1:3] == ['retained', 'state']:
        return Verdict(not sealed, 'read', SEALED if sealed else None)
    kind = TASKS_WRITES.get(verb)
    positional = _positionals(verb, argv[3:]) if kind and len(argv) > 2 else None
    if positional is None:
        return Verdict(False, 'covered', COVERED)
    if sealed:
        return Verdict(False, kind, SEALED)
    if claims is None or argv[2] not in claims:
        return Verdict(False, kind, _verify_first(request_ids))
    if kind == 'park':
        missing = [link_token(r) for r in request_ids if link_token(r) not in positional[0]]
        if missing:
            return Verdict(False, kind, 'put ' + ' '.join(missing) + ' in the next step of the park')
    return Verdict(True, kind, None)


def judge(harness: str, tool: str, tool_input: dict, claims: frozenset[str] | None,
          request_ids: tuple[str, ...], sealed: bool) -> Verdict:
    """`claims`: the task ids this binding may write now, or None when no write is open."""
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    call = control.classify(harness, tool, tool_input)
    if call.kind in ('hold', 'control'):
        return Verdict(True, call.kind, None)
    if tool in READ_TOOLS.get(harness, ()):
        return Verdict(not sealed, 'read', SEALED if sealed else None)
    command = tool_input.get('command')
    if tool not in SHELL_TOOLS.get(harness, ()) or not isinstance(command, str):
        return Verdict(False, 'covered', COVERED)
    problem = _scan(command)
    if problem:
        return Verdict(False, 'covered', problem)
    try:
        argv = shlex.split(command)
    except ValueError:
        return Verdict(False, 'covered', PLAIN)
    if not argv or argv[0] != 'tasks':
        return Verdict(False, 'covered', COVERED)
    return _tasks(argv, claims, request_ids, sealed)
