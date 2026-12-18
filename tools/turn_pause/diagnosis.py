"""Why a protected-path call was refused, in words its caller can act on.

Loaded only once a call has been refused, so the hot path pays nothing for it. The text
names the protected category, the tool input keys that matched, the line of a multi-line
command and the validator rule that refused it, with advice for that kind of call. It
never repeats a value from the call or the environment: only fixed wording, numbers, and
names that look like a plain identifier reach the message, so no path, home directory or
host name does.

A hook that outlives the harness's timeout lets the refused call run, and by now a huge
input has already cost the hook most of its time. So a call past MAX_CHARS or MAX_NODES
gets fixed wording, found out in one walk that stops at the bound.

This module decides nothing: hook.py has already refused the call.
"""
from __future__ import annotations

import re

from . import allowlist
from .protect import TooManyNodes, needles, strings
from .record import Frozen

__all__ = ('explain',)

MAX_CHARS = 2 ** 20
MAX_NODES = 20_000
# Tool input keys that name the file a tool acts on; every other key of a tool that is
# not a reader is text the guard merely scans.
TARGET_KEYS = frozenset({'file_path', 'notebook_path', 'path'})
PATCH_HEADER = re.compile(r'\*\*\* (?:(?:Add|Update|Delete) File|Move to): ')
# Top-level keys examined for a match; real tool schemas have far fewer.
MAX_KEYS = 64
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_.+-]{0,63}')

SEARCHERS = frozenset({'grep', 'egrep', 'fgrep', 'rg'})
DIGESTERS = frozenset({'sha256sum', 'sha512sum', 'sha1sum', 'md5sum', 'b2sum', 'b3sum', 'shasum', 'cksum', 'relay'})
# The tasks subcommands whose arguments are text; attach and the like name files.
TASKS_TEXT = frozenset({'add', 'edit', 'note', 'park', 'done', 'drop', 'feedback', 'search', 'decision', 'start', 'release'})
DURATION = r'[0-9.]+[smhd]?'
TIMEOUT_WORD = re.compile(rf'-\S*|{DURATION}')
DIRECTORY = r"""(?:[^\s;&|()<>`'"$=]*/)?"""
# A program this module has advice for, where a compound command may start one, behind
# assignments, a timeout or its directory. Only the advice depends on it, so a miss inside
# quotes costs wording, not safety.
STARTED = re.compile(
    rf'(?:^|[;&|(`\n])[ \t]*(?:\w+=[^\s;&|]*[ \t]+)*(?:timeout(?:[ \t]+(?:-\S*|{DURATION}))+[ \t]+)?{DIRECTORY}('
    + '|'.join(sorted({*allowlist.READERS, *SEARCHERS, *DIGESTERS, 'ssh', 'tasks'}))
    + r')(?=\s)')
HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*['"]?(\w+)""")

PROHIBITED = 'Mutations remain prohibited.'
READ_RULES = ('using concrete expanded absolute or checkout-relative paths, without tilde, globs, composition or '
              'extra execution fields. Paused reads spend read grace; hq pause status and hq pause limits remain '
              'available.')
READ_ROUTE = {
    'claude-code': ('Inspect with native Read/Grep/Glob, or give the protected read its own Bash call: a single '
                    'cat/head/tail/wc/ls or readlink -f command (several paths are fine) ' + READ_RULES),
    'codex': ('Give the protected read its own exec_command call (parallel calls are fine): a single '
              'cat/head/tail/wc/ls or readlink -f command (several paths are fine) ' + READ_RULES),
}
SEARCH_ROUTE = {
    'claude-code': 'To search a protected file use native Grep, and keep shell searches to unprotected paths.',
    'codex': 'To search, run rg over unprotected paths only, and read the protected file with its own cat.',
}
PROSE = ('Every string in a tool input is scanned, paused or not, so text that only mentions a protected path is '
         'refused too. Reword it without the literal path, for example by naming the category, and retry. Mutations '
         'remain prohibited for the protected files themselves; that is not a ban on this call\'s own write or message.')
MAYBE_PROSE = 'If the path is only text in this command (a heredoc, a message), reword it without the literal path.'
HANDOFF = ('A message sent through a tool is scanned too and cannot carry the exact path: describe the file there, or '
           'put the command in your reply text.')
REMOTE = ('Validated protected reads are local-only: no read over ssh is supported. Hand the check to the operator of '
          'that host, or report the host as unresolved. ' + HANDOFF)
LOCAL_APART = 'A read of a file on this host goes in a call of its own, without the ssh.'
DIGEST = ('No supported read gives a digest or pin of a protected file: cite the source revision it comes from, or '
          'hand the command to the operator. ' + HANDOFF)
TOO_LARGE = ('turn-pause: this call names a protected path (the pause state, the turn limits, the facts snapshot, the '
             'hook wiring or the spend state) without a validated read, so it is refused. It is too large to say which '
             'path or where. ' + PROHIBITED + ' Split it into smaller calls; a refusal of one of those names what '
             'matched.')


class Match(Frozen):
    """Where a call names protected paths: the categories, the top-level input keys
    (None when no examined key holds the match), and the offset of the first match in a
    Bash command string, None elsewhere."""
    __slots__ = _fields = ('categories', 'keys', 'offset')


def explain(harness: str, tool: str, tool_input, paths: Mapping[str, str]) -> str:
    """The refusal text for a call that names one of `paths` (path to category) and is
    not a validated read."""
    if _too_large(tool_input):
        return TOO_LARGE
    match = _match(tool, tool_input, paths)
    tool_name = _identifier(tool) or 'this tool'
    where = ', '.join(f'{tool_name}.{key}' for key in match.keys) or f'an input key of {tool_name}'
    if match.offset is not None and '\n' in tool_input['command']:
        command = tool_input['command']
        line, lines = command.count('\n', 0, match.offset) + 1, command.count('\n') + 1
        where += f' (first at line {line} of {lines})'
    rejections, advice = _judge(harness, tool, tool_input, match, paths)
    return (f'turn-pause: this call names a protected path without a validated read, so it is refused. '
            f'Matched {", ".join(match.categories)} in {where}. Not a validated read: '
            f'{", ".join(map(_describe, rejections))}. {advice}')


def _too_large(tool_input) -> bool:
    chars = 0
    try:
        for text in strings(tool_input, MAX_NODES):
            chars += len(text)
            if chars > MAX_CHARS:
                return True
    except TooManyNodes:
        return True
    return False


def _match(tool: str, tool_input, paths: Mapping[str, str]) -> Match:
    by_category: dict[str, set[str]] = {}
    for path, category in paths.items():
        by_category.setdefault(category, set()).update(needles([path]))
    text = '\0'.join(strings(tool_input))
    found = {category: [n for n in forms if n in text] for category, forms in by_category.items()}
    categories = [category for category, forms in found.items() if forms]
    matched = [n for forms in found.values() for n in forms]
    if not isinstance(tool_input, dict):
        return Match(categories, [], None)
    keys = []
    for _, (key, value) in zip(range(MAX_KEYS), tool_input.items()):
        held = '\0'.join(strings(value))
        if _identifier(key) and any(n in held for n in matched):
            keys.append(key)
    offset = None
    if tool == 'Bash' and 'command' in keys and isinstance(tool_input['command'], str):
        offset = min(at for at in map(tool_input['command'].find, matched) if at >= 0)
    return Match(categories, keys, offset)


def _identifier(value) -> str | None:
    """The value when it looks like a plain name, the only text of the call repeated."""
    return value if isinstance(value, str) and IDENTIFIER.fullmatch(value) else None


def _describe(rejection: allowlist.Rejection) -> str:
    if rejection.rule == allowlist.PROGRAM and rejection.subject == 'ssh':
        return 'remote ssh'
    subject = _identifier(rejection.subject)
    return rejection.rule if subject is None else f"{rejection.rule} '{subject}'"


def _judge(harness: str, tool: str, tool_input, match: Match, paths) -> tuple[list[allowlist.Rejection], str]:
    """The rules that refused the call and the advice for it."""
    first = allowlist.rejection(harness, tool, tool_input)
    if first is None:
        raise ValueError('a validated protected read has no refusal to explain')
    if match.offset is not None:
        return _judge_command(harness, tool_input['command'], match.offset, first)
    if TARGET_KEYS & set(match.keys) or tool == 'apply_patch' and _patches(tool_input, paths):
        return [first], f'The file this tool acts on is protected. {PROHIBITED} {READ_ROUTE[harness]}'
    return [first], PROSE


def _patches(tool_input, paths) -> bool:
    """Whether a file header of an apply_patch text names a protected path."""
    text = tool_input.get('command') if isinstance(tool_input, dict) else None
    if not isinstance(text, str):
        return False
    headers = '\n'.join(line for line in text.split('\n') if PATCH_HEADER.match(line))
    return any(needle in headers for needle in needles(paths))


def _judge_command(harness: str, command: str, offset: int, first: allowlist.Rejection):
    rejections = [first]
    words = [] if len(command) > allowlist.MAX_TEXT else _words(command, offset)
    program = words[0] if words else None
    # One refusal names every obstacle: behind an operator or a tilde, the program too.
    if program in SEARCHERS | DIGESTERS | {'ssh'} and program != first.subject:
        rejections.append(allowlist.Rejection(allowlist.PROGRAM, program))
    if program == 'ssh':
        compound = f' {LOCAL_APART}' if first.rule == allowlist.COMPOUND else ''
        return rejections, f'{REMOTE}{compound} {PROHIBITED}'
    if program == 'tasks' and _records_text(words[1:]):
        return rejections, PROSE
    if program in DIGESTERS:
        return rejections, f'{DIGEST} {PROHIBITED}'
    route = f'{PROHIBITED} {READ_ROUTE[harness]}'
    if program in SEARCHERS:
        route += f' {SEARCH_ROUTE[harness]}'
    return rejections, f'{route} {MAYBE_PROSE}'


def _words(command: str, offset: int) -> list[str]:
    """The words, from its program on, of the simple command that names the path: the
    parsed command when it is one (a ~ aside), else the text from the last program
    STARTED finds before the match, or from an ssh before it, since what follows an ssh
    may run on the other host."""
    argv = allowlist.parse_argv(command.replace('~', '.'))
    if isinstance(argv, list):
        if argv[0] == 'timeout':
            rest = [w for w in argv[1:] if not TIMEOUT_WORD.fullmatch(w)]
            return rest or argv
        return argv
    code = _outside_heredocs(command[:offset])
    started = list(STARTED.finditer(code))
    if not started:
        return []
    chosen = next((m for m in started if m[1] == 'ssh'), started[-1])
    return code[chosen.start(1):].split()


def _outside_heredocs(text: str) -> str:
    """The text without heredoc bodies, whose lines start no program here."""
    kept, end = [], None
    for line in text.split('\n'):
        if end is None:
            kept.append(line)
            opened = HEREDOC.search(line)
            end = opened[1] if opened else None
        elif line.strip('\t') == end:
            end = None
    return '\n'.join(kept)


def _records_text(words: list[str]) -> bool:
    """Whether a tasks command's arguments are text for a record or a query."""
    if words[:1] == ['-C']:
        words = words[2:]
    return bool(words) and words[0] in TASKS_TEXT
