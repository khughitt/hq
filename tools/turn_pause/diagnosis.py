"""Why a protected-path call was refused, in words its caller can act on.

Loaded only once a call has been refused, so the hot path pays nothing for it. The text
names the protected category, the tool input keys that matched, the line of a multi-line
command and the validator rule that refused it, with advice for that kind of call. It
never repeats a value from the call or the environment: only fixed wording, numbers and
names this module lists itself (TOOLS, KEYS, PROGRAMS) reach the message, so no path, home
directory or host name does. A name it does not list goes unnamed, since a tool, key or
program can be spelled like a private host.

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
# The names a refusal may repeat: hook tool names (fact hook-tool-names, and the rest of
# each harness's own tools), their input keys, and public command names.
TOOLS = frozenset("""
    Agent AskUserQuestion Bash CronCreate CronDelete CronList Edit EnterPlanMode EnterWorktree ExitPlanMode
    ExitWorktree Glob Grep LSP Monitor NotebookEdit Read RemoteTrigger ScheduleWakeup SendMessage Skill Task
    TaskOutput TaskStop ToolSearch WebFetch WebSearch Workflow Write
    apply_patch clockcurr_time clocksleep collaborationfollowup_task collaborationinterrupt_agent
    collaborationlist_agents collaborationsend_message collaborationspawn_agent collaborationwait_agent
    create_goal get_goal list_mcp_resource_templates list_mcp_resources read_mcp_resource request_user_input
    request_user_input_async send_message_to_user_async update_goal view_image webrun
""".split())
KEYS = frozenset("""
    command content cwd dangerouslyDisableSandbox description edits file_path glob justification login message
    model name new_source new_string notebook_path old_string path pattern plan prompt query questions reason
    run_in_background script shell subagent_type summary task_name text timeout title tty url workdir
""".split())
PROGRAMS = frozenset("""
    awk bash bat chmod cmp cp curl cut dd diff du echo env fd find git hq jq just ln mkdir mv node perl printf
    python python3 rm rsync scp sed sh sort stat tee test timeout touch tr uniq uv vim xargs zsh
""".split()) | frozenset(allowlist.READERS)

SEARCHERS = frozenset({'grep', 'egrep', 'fgrep', 'rg'})
DIGESTERS = frozenset({'sha256sum', 'sha512sum', 'sha1sum', 'md5sum', 'b2sum', 'b3sum', 'shasum', 'cksum', 'relay'})
PUBLIC_NAMES = TOOLS | KEYS | PROGRAMS | SEARCHERS | DIGESTERS | {'ssh', 'tasks'}
# Programs a lone, parsed command of which reads or writes on this host.
LOCAL = SEARCHERS | DIGESTERS | frozenset(allowlist.READERS) | {'tasks'}
# The tasks subcommands whose arguments are text; attach and the like name files.
TASKS_TEXT = frozenset({'add', 'edit', 'note', 'park', 'done', 'drop', 'feedback', 'search', 'decision', 'start', 'release'})
# Global options of tasks, and options of timeout, that take the next word as their value.
TASKS_VALUED = frozenset({'-C', '--color'})
TIMEOUT_VALUED = frozenset({'-s', '--signal', '-k', '--kill-after'})
DIRECTORY = r"""(?:[^\s;&|()<>`'"$=]*/)?"""
# A program this module has advice for, where a compound command may start one, behind
# assignments, a timeout or its directory. Only the advice depends on it, so a miss inside
# quotes costs wording, not safety. The bound covers timeout's options and duration.
STARTED = re.compile(
    rf'(?:^|[;&|(`\n])[ \t]*(?:\w+=[^\s;&|]*[ \t]+)*(?:{DIRECTORY}timeout(?:[ \t]+[^\s;&|]+){{1,8}}?[ \t]+)?{DIRECTORY}('
    + '|'.join(sorted(LOCAL | {'ssh'}))
    + r')(?=\s)')
SSH = re.compile(r'(?<![\w.-])ssh(?=\s)')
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
IF_REMOTE = 'If the path is on a host this call reaches over ssh: ' + REMOTE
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
    tool_name = _public(tool) or 'this tool'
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
        if _public(key) and any(n in held for n in matched):
            keys.append(key)
    offset = None
    if tool == 'Bash' and 'command' in keys and isinstance(tool_input['command'], str):
        offset = min(at for at in map(tool_input['command'].find, matched) if at >= 0)
    return Match(categories, keys, offset)


def _public(value) -> str | None:
    """The value when it is a name this module lists, the only text of a call repeated."""
    return value if isinstance(value, str) and value in PUBLIC_NAMES else None


def _describe(rejection: allowlist.Rejection) -> str:
    if rejection.rule == allowlist.PROGRAM and rejection.subject == 'ssh':
        return 'remote ssh'
    subject = _public(rejection.subject)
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
    argv = allowlist.parse_argv(command.replace('~', '.'))  # past a ~, which hides the program
    if isinstance(argv, list):
        words = _unwrapped(argv)
    elif len(command) <= allowlist.MAX_TEXT:
        words = _started(command[:offset])
    else:
        words = []
    program = words[0] if words else None
    # One refusal names every obstacle: behind an operator or a tilde, the program too.
    if program in SEARCHERS | DIGESTERS | {'ssh'} and program != first.subject:
        rejections.append(allowlist.Rejection(allowlist.PROGRAM, program))
    if program == 'ssh':
        compound = f' {LOCAL_APART}' if first.rule == allowlist.COMPOUND else ''
        return rejections, f'{REMOTE}{compound} {PROHIBITED}'
    if program == 'tasks' and _subcommand(words[1:]) in TASKS_TEXT:
        return rejections, PROSE
    if program in DIGESTERS:
        advice = f'{DIGEST} {PROHIBITED}'
    else:
        search = f' {SEARCH_ROUTE[harness]}' if program in SEARCHERS else ''
        advice = f'{PROHIBITED} {READ_ROUTE[harness]}{search} {MAYBE_PROSE}'
    # Local advice must not pass for a check of another host where an ssh went unplaced.
    if not (isinstance(argv, list) and program in LOCAL) and SSH.search(command, 0, offset):
        advice += f' {IF_REMOTE}'
    return rejections, advice


def _unwrapped(argv: list[str]) -> list[str]:
    """A parsed command's words from its program on, past a timeout, by its bare name."""
    words = argv
    if argv[0] == 'timeout':
        at = _after_options(argv, 1, TIMEOUT_VALUED) + 1  # and the duration
        words = argv[at:] or argv
    return [words[0].rsplit('/', 1)[-1], *words[1:]]


def _after_options(words: list[str], at: int, valued: frozenset) -> int:
    """The index of the first word from `at` that is no option or option value."""
    while at < len(words) and words[at].startswith('-'):
        at += 2 if words[at] in valued else 1
    return at


def _started(text: str) -> list[str]:
    """The words, from its program on, of the last command STARTED finds in the text
    before a match, or of an ssh in it, since what follows an ssh may run on the other
    host."""
    code = _outside_heredocs(text)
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


def _subcommand(words: list[str]) -> str | None:
    """The subcommand among a tasks command's arguments, past its global options."""
    at = _after_options(words, 0, TASKS_VALUED)
    return words[at] if at < len(words) else None
