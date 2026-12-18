"""The closing allowlist: what a paused session may still call (spec: Closing allowlist).

Every cancellation input is built from the hook payloads and argument schemas Task 1
recorded under tools/fixtures/turn-pause/, so a naming or schema change in a harness
fails a test here rather than silently refusing cancellation."""
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from turn_pause import allowlist
from turn_pause.allowlist import Owned, Verdict, classify, descends_from, shell, touches_protected

TOOLS = Path(__file__).parent
FIX = TOOLS / 'fixtures' / 'turn-pause'
NOBODY = Owned(worker_names=frozenset(), cron_jobs=frozenset(), harness_pid=None)


def _facts():
    loader = importlib.machinery.SourceFileLoader('harness_facts', str(TOOLS / 'harness-facts'))
    spec = importlib.util.spec_from_loader('harness_facts', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def fact(name, harness):
    return _facts().lookup(name, harness)


def hook_names(harness):
    """The hook tool names a harness's hook-tool-names fact records (right of '=')."""
    return {v.split('=', 1)[1] for v in fact('hook-tool-names', harness)['value']}


def payload(fixture, tool, event='PreToolUse'):
    data = json.loads((FIX / 'hooks' / fixture).read_text())
    for record in data['records']:
        p = record['payload']
        if p.get('hook_event_name') == event and p.get('tool_name') == tool:
            return p
    raise LookupError(f'{fixture}: no {event} for {tool}')


def schema(fixture):
    data = json.loads((FIX / 'schemas' / fixture).read_text())
    return data, data.get('input_schema') or data.get('parameters')


def spawned_names():
    """The worker names Task 4 records from the spawn fixture: bare and /root/ form."""
    pre = payload('codex-spawn_agent.json', 'collaborationspawn_agent')
    post = payload('codex-spawn_agent.json', 'collaborationspawn_agent', 'PostToolUse')
    return frozenset({pre['tool_input']['task_name'], json.loads(post['tool_response'])['task_name']})


def cron_id():
    post = payload('claude-code-CronDelete.json', 'CronCreate', 'PostToolUse')
    return post['tool_response']['id']


def owned(**kw):
    base = dict(worker_names=frozenset(), cron_jobs=frozenset(), harness_pid=None)
    base.update(kw)
    return Owned(**base)


@pytest.fixture
def child(tmp_path):
    """A real child of this process and a grandchild through sh (in its own process
    group), all reaped afterwards; each cleanup step runs even if another fails."""
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path)}
    procs = []
    try:
        procs.append(subprocess.Popen(['sleep', '30'], env=env))
        procs.append(subprocess.Popen(['sh', '-c', 'sleep 30 & echo $!; wait'], env=env,
                                      stdout=subprocess.PIPE, text=True, start_new_session=True))
        grandchild = int(procs[1].stdout.readline())
        yield procs[0].pid, grandchild
    finally:
        if len(procs) > 1:
            try:
                os.killpg(procs[1].pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for p in procs:
            try:
                p.kill()
            except ProcessLookupError:
                pass
            try:
                p.wait(timeout=10)
            finally:
                if p.stdout:
                    p.stdout.close()


# ---- shell validator: passes -------------------------------------------------------

@pytest.mark.parametrize('command', [
    'cat -n /srv/config', 'head -n 5 /srv/config', 'tail -c 10 /srv/config',
    'wc -l /srv/config', 'ls -la /srv', "readlink -f '/srv/bin/tool with spaces' /srv/unit",
])
def test_protected_read_accepts_only_filesystem_readers(command):
    assert allowlist.protected_read('codex', 'Bash', {'command': command})


@pytest.mark.parametrize('command', [
    'tasks attach x /srv/config', 'tasks note x /srv/config',
    'tasks feedback --project hq --category friction /srv/config', 'hq pause status', 'kill 123',
    'touch /srv/config', 'cat /srv/config > /srv/out', 'cat /srv/config; touch /srv/out',
    'sed -n 1p /srv/config', 'tail -f /srv/config', 'env cat /srv/config',
    'cat $(echo /srv/config)', 'readlink /srv/config', 'readlink -f',
    'readlink -f -n /srv/config', 'readlink -f ~/bin/tool', 'readlink -f /srv/bin/*',
    '/bin/cat /srv/config', 'readlink -f -- /srv/config',
])
def test_protected_read_rejects_side_effects_and_expansion(command):
    assert not allowlist.protected_read('codex', 'Bash', {'command': command})


@pytest.mark.parametrize('extra', [
    {'description': 1}, {'timeout': True}, {'timeout': '1000'}, {'shell': '/bin/sh'},
    {'login': True}, {'tty': True}, {'workdir': '/srv'}, {'run_in_background': False},
    {'dangerouslyDisableSandbox': False}, {'unknown': 'value'},
])
def test_protected_bash_metadata_rejects_unknown_or_wrong_types(extra):
    assert not allowlist.protected_read('codex', 'Bash', {'command': 'cat /srv/config', **extra})


@pytest.mark.parametrize('command, expected', [
    ('cat /srv/config', None),
    ('cat /srv/a; touch /srv/b', (allowlist.COMPOUND, None)),
    ('cat /srv/a\ncat /srv/b', (allowlist.COMPOUND, None)),
    ('cat ~/a | wc', (allowlist.COMPOUND, None)),
    ('cat =ls', (allowlist.COMPOUND, None)),
    ('cat ~/a ~/b', (allowlist.TILDE, None)),
    ("cat '~/a'", (allowlist.TILDE, None)),
    ('A=1 cat /srv/a', (allowlist.ASSIGNMENT, None)),
    ('/bin/cat /srv/a', (allowlist.PROGRAM_PATH, None)),
    ('grep x /srv/a', (allowlist.PROGRAM, 'grep')),
    ('tail -f /srv/a', (allowlist.OPTION, 'tail')),
    ('tail +1f /srv/a', (allowlist.OPTION, 'tail')),
    ('head -n x /srv/a', (allowlist.OPTION, 'head')),
    ('readlink /srv/a', (allowlist.OPTION, 'readlink')),
    ('cat ' + 'x' * allowlist.MAX_TEXT, (allowlist.LONG_COMMAND, None)),
])
def test_a_rejected_protected_read_names_its_rule(command, expected):
    expected = None if expected is None else allowlist.Rejection(*expected)
    for harness in ('claude-code', 'codex'):
        assert allowlist.rejection(harness, 'Bash', {'command': command}) == expected
        assert allowlist.protected_read(harness, 'Bash', {'command': command}) is (expected is None)


def test_a_rejected_protected_read_names_its_tool_or_key():
    cat = {'command': 'cat /srv/a'}
    for tool_input, expected in ((cat | {'workdir': '/srv'}, (allowlist.METADATA, 'workdir')),
                                 (cat | {'timeout': True}, (allowlist.METADATA, 'timeout')),
                                 ({'command': ['cat']}, (allowlist.MALFORMED, 'command'))):
        assert allowlist.rejection('codex', 'Bash', tool_input) == allowlist.Rejection(*expected)
    assert allowlist.rejection('claude-code', 'Read', {}) == allowlist.Rejection(allowlist.MALFORMED, 'file_path')
    assert allowlist.rejection('codex', 'Read', {'file_path': '/a'}) == allowlist.Rejection(allowlist.NON_READER, 'Read')


@pytest.mark.parametrize('tool,operand', [('Read', 'file_path'), ('Grep', 'pattern'), ('Glob', 'pattern')])
def test_protected_native_reader_requires_known_tool_and_operand(tool, operand):
    assert allowlist.protected_read('claude-code', tool, {operand: '/srv/config'})
    assert not allowlist.protected_read('codex', tool, {operand: '/srv/config'})
    assert not allowlist.protected_read('claude-code', tool, {operand: 1})
    assert not allowlist.protected_read('claude-code', 'Edit', {'file_path': '/srv/config'})


def test_readlink_requires_f_and_literal_operands_in_paused_shell():
    assert shell('readlink -f /srv/bin/tool', NOBODY).klass == 'read'
    assert shell('readlink -f -n /srv/bin/tool', NOBODY).klass == 'refuse'


def test_pause_history_and_list_spend_read_grace_while_status_and_limits_stay_bookkeeping():
    assert shell('hq pause status', NOBODY).klass == 'bookkeeping'
    assert shell('hq pause limits', NOBODY).klass == 'bookkeeping'
    assert shell('hq pause history', NOBODY).klass == 'read'
    assert shell('hq pause list', NOBODY).klass == 'read'
    assert shell('hq pause unknown', NOBODY).klass == 'refuse'
    assert not allowlist.protected_read('codex', 'Bash', {'command': 'hq pause history'})
    assert not allowlist.protected_read('codex', 'Bash', {'command': 'hq pause list'})


SHELL_PASSES = [
    ('tasks park lore-1 "next"', 'bookkeeping'),
    ('tasks note x "y"', 'bookkeeping'),
    ('tasks park lore-1 "next" --waiting-on user --reason decision', 'bookkeeping'),
    ('tasks park lore-1 "next" --waiting-on user --reason decision --decision-kind question '
     '--decision-origin workflow --decision-text "continue?"', 'bookkeeping'),
    ('tasks feedback --project hq --category friction --origin user -b "detail" "wrong block"', 'bookkeeping'),
    ('tasks feedback "unclear pause block" --project hq --category friction --origin agent', 'bookkeeping'),
    ('hq pause status', 'bookkeeping'),
    ('hq pause limits', 'bookkeeping'),
    ('hq pause history', 'read'),
    ('hq pause history --session r1 --harness codex --json -n 10', 'read'),
    ('hq pause list', 'read'),
    ('hq pause list --since 2026-11-04T00:00:00Z --until 2026-11-05T00:00:00Z --json', 'read'),
    ('tasks show x --no-fetch', 'read'),
    ('tasks claims', 'read'),
    ('tasks list', 'read'),
    ('tasks attach x f.txt --caption "what it shows"', 'read'),
    ('cat a.txt', 'read'),
    ('cat -n a.txt b/c.txt', 'read'),
    ('head -n 5 a', 'read'),
    ('tail -c 10 a', 'read'),
    ('tail -n +1 a', 'read'),
    ('tail -c +5 a', 'read'),
    ('wc -l -w a', 'read'),
    ('ls', 'read'),
    ('ls -la docs/', 'read'),
    ('host-load --section session', 'read'),
    ("tasks note x 'quoted; rm -rf / $(x) `y` | z > w ~ =(a) * \\ !'", 'bookkeeping'),
    ('tasks note x "a; b | c > d & e ( ) * ~ # café → ok"', 'bookkeeping'),
    ("tasks note x 'it'\"'\"'s'", 'bookkeeping'),
]


@pytest.mark.parametrize('cmd, klass', SHELL_PASSES)
def test_shell_passes(cmd, klass):
    v = shell(cmd, NOBODY)
    assert isinstance(v, Verdict) and v.klass == klass and v.reason


@pytest.mark.parametrize('cmd, klass', [
    ('tasks -C .worktrees/task park hq-123456 next', 'bookkeeping'),
    ('tasks -C /srv/project/.worktrees/task note hq-123456 paused', 'bookkeeping'),
    ('tasks -C "project worktree" note hq-123456 paused', 'bookkeeping'),
    ('tasks -C .worktrees/task feedback --project hq --category friction --origin user -b "detail" "msg"', 'bookkeeping'),
    ('tasks -C "project worktree" feedback --project hq --category gap "missing allowlist entry"', 'bookkeeping'),
    ('tasks -C . show hq-123456 --no-fetch', 'read'),
    ('tasks -C . claims', 'read'),
    ('tasks -C . list', 'read'),
    ('tasks -C . attach hq-123456 log.txt', 'read'),
    ('tasks -C . show hq-123456', 'refuse'),
    ('tasks -C --no-fetch show hq-123456', 'refuse'),
    ('tasks -C . start hq-123456', 'refuse'),
    ('tasks -C . done hq-123456', 'refuse'),
    ('tasks -C', 'refuse'),
    ('tasks -C .', 'refuse'),
    ('tasks -C "" park hq-123456 next', 'refuse'),
    ('tasks -C -C park hq-123456 next', 'refuse'),
    ('tasks -C . -C /srv/project park hq-123456 next', 'refuse'),
    ('hq -C . pause status', 'refuse'),
    ('cd .worktrees/task && tasks park hq-123456 next', 'refuse'),
    ('env -C .worktrees/task tasks park hq-123456 next', 'refuse'),
    ('tasks -C . park hq-123456 next && git status', 'refuse'),
    ('tasks -C "$(touch marker)" park hq-123456 next', 'refuse'),
])
def test_tasks_directory_selector(cmd, klass):
    assert shell(cmd, NOBODY).klass == klass


@pytest.mark.parametrize('cmd', [
    'tasks feedback --project hq --category friction "summary"',
    'tasks -C .worktrees/task feedback --project hq --category friction --origin user -b "one line" "summary"',
    'tasks -C "project worktree" feedback "summary" --project hq --category idea --origin agent --new',
])
def test_tasks_feedback_classified_as_bookkeeping(cmd):
    v = shell(cmd, NOBODY)
    assert v == Verdict('bookkeeping', 'tasks feedback')


@pytest.mark.parametrize('cmd', [
    'tasks add "regular task"',
    'tasks -C .worktrees/task add "regular task"',
    'tasks edit hq-123456 --status todo',
    "tasks feedback --project hq --category friction -b 'line 1\nline 2' 'summary'",
    'tasks feedback --project hq --category friction -b "line 1\nline 2" "summary"',
    'tasks feedback --project hq --category friction "' + 'a' * allowlist.MAX_TEXT + '"',
    'tasks feedback --project hq --category friction "msg" && git status',
    'env tasks feedback --project hq --category friction "msg"',
    'tasks feedback --project hq --category friction "$(id)"',
    'tasks feedback --project hq --category friction "msg" > /srv/out',
    'tasks -C ~/work feedback --project hq --category friction "msg"',
    'tasks -C "" feedback --project hq --category friction "msg"',
    'tasks -C --project feedback hq --category friction "msg"',
])
def test_tasks_feedback_preserves_parser_and_mutation_refusals(cmd):
    assert shell(cmd, NOBODY).klass == 'refuse'


# ---- shell validator: refusals -------------------------------------------------------

GIT_AND_PROGRAMS = [
    'git diff', 'git status', 'git worktree list', 'git -c core.pager=cat log',
    'tasks show x', 'tasks show x --no-fetchx', 'tasks start x', 'tasks done x', 'tasks',
    'hq sessions', 'hq pause', 'hq pause resume', 'hq', 'sed -n 1p a', 'sh -c "cat a"',
    'host-load', 'host-load --section all', 'host-load --section session --kill',
    'python3 a.py', 'env cat a', 'command cat a', 'exec cat a', 'xargs cat',
]
OPERATORS = [
    'cat a; rm b', 'cat a | sh', 'cat $(x)', 'cat `x`', 'cat a > b', 'cat a >> b', 'cat < a',
    'cat a & rm b', 'cat a && rm b', 'cat a || rm b', 'cat a\nrm b', 'cat a #c', 'cat $HOME',
    'cat ${x}', 'cat a\\ b', 'cat !x', 'cat {a,b}', 'cat a^b',
]
ENV_AND_PATHS = [
    'FOO=1 cat a', "'FOO=1' cat a", '/bin/cat a', './cat a', 'bin/cat a', '', '   ',
]
OPTIONS = [
    'tail -f log', 'tail -F log', 'tail --follow log', 'tail -n5 a', 'head -n -5 a',
    'cat -v a', 'cat --version', 'ls -R', 'ls --color=always', 'wc --files0-from=x',
    'cat -- a', 'ls -lR',
    # GNU tail's obsolete syntax: a leading + operand turns on follow (fix round 1, I1)
    'tail +1f a', 'tail +f a', 'tail +1cf a', 'tail a +1f', 'tail -n +1f a', 'tail -c 5k a',
    'head -n 5x a', 'tail -n', 'tail -c', 'tail -n -n a',
]
GLOBS = ['ls *', 'cat a?', 'cat [ab]', 'cat a*']
ZSH = [
    'cat =(touch x)', 'cat =ls', "cat ''=ls", 'cat ""=ls', "cat '='ls", 'cat ~/x', 'cat ~',
    "cat a(e:'touch x':)", 'cat a~b', 'cat a(.)', "cat '~'x",
]
CHARS = [
    'cat\ta', 'cat ä', 'cat a\u00a0b', 'cat a\u2028b', 'cat a\rb', "cat 'a\nb'", 'cat "a\nb"',
    "cat 'a", 'cat "a', 'cat "a$b"', 'cat "a`b`"', 'cat "a\\b"', 'cat "a!b"', 'cat a\x00b',
    "cat 'a\x00'",
]


@pytest.mark.parametrize('cmd', GIT_AND_PROGRAMS + OPERATORS + ENV_AND_PATHS + OPTIONS + GLOBS + ZSH + CHARS)
def test_shell_refuses(cmd):
    assert shell(cmd, NOBODY).klass == 'refuse'


@pytest.mark.parametrize('cmd, why', [
    ('cat ""=ls', "starts with '='"), ("cat ''=ls", "starts with '='"), ("cat '~'x", "starts with '~'"),
    ('FOO=1 cat a', 'environment assignment'), ("cat 'a", 'unterminated'),
    ('/bin/cat a', 'bare name'), ('git status', 'not on the closing allowlist'),
])
def test_refusal_reasons(cmd, why):
    v = shell(cmd, NOBODY)
    assert v.klass == 'refuse' and why in v.reason, v.reason


# ---- kill -------------------------------------------------------------------------


def test_kill_own_descendants_is_cancellation(child):
    pid, grandchild = child
    me = owned(harness_pid=os.getpid())
    assert shell(f'kill -TERM {pid}', me).klass == 'cancellation'
    assert shell(f'kill {pid}', me).klass == 'cancellation'
    assert shell(f'kill -KILL {pid} {grandchild}', me).klass == 'cancellation'
    for sig in ('-INT', '-HUP'):
        assert shell(f'kill {sig} {grandchild}', me).klass == 'cancellation'


@pytest.mark.parametrize('template', [
    'kill 1', 'kill 0', 'kill -1', 'kill -TERM -1', 'kill -- -1', 'kill -TERM 0',
    'kill {me}', 'kill -TERM {me}', 'kill {parent}', 'kill {pid} 1', 'kill {pid} {me}',
    'kill', 'kill -TERM', 'kill -9 {pid}', 'kill -s TERM {pid}', 'kill -STOP {pid}',
    'kill -TERM -KILL {pid}', 'kill %1', 'kill 0{pid}', 'kill +{pid}', 'kill -- {pid}',
    'kill -l', 'kill {pid}x', 'kill 99999999999999999999',
])
def test_kill_refusals(child, template):
    pid, _ = child
    cmd = template.format(me=os.getpid(), parent=os.getppid(), pid=pid)
    assert shell(cmd, owned(harness_pid=os.getpid())).klass == 'refuse', cmd


def test_kill_many_targets_within_budget(child):
    """Each distinct pid is walked once, and a kill names at most MAX_KILL_TARGETS
    distinct pids, so a MAX_TEXT kill stays within the per-call budget."""
    pid, grandchild = child
    me = owned(harness_pid=os.getppid())  # two levels above the child: a longer walk
    cmd = 'kill'
    while len(cmd) + len(str(pid)) + 1 <= allowlist.MAX_TEXT:
        cmd += f' {pid}'
    v, took = fastest(lambda: shell(cmd, me))
    assert v.klass == 'cancellation' and took < BUDGET, took
    many = 'kill ' + ' '.join(str(pid + 1000 + i) for i in range(allowlist.MAX_KILL_TARGETS + 1))
    v = shell(many, me)
    assert v.klass == 'refuse' and 'distinct pids' in v.reason, v.reason
    assert shell(f'kill {pid} {grandchild} {pid}', owned(harness_pid=os.getpid())).klass == 'cancellation'


def test_kill_walks_each_distinct_pid_once(child, monkeypatch):
    pid, grandchild = child
    calls = []
    real = allowlist.descends_from
    monkeypatch.setattr(allowlist, 'descends_from', lambda p, a: calls.append(p) or real(p, a))
    cmd = 'kill ' + ' '.join([str(pid)] * 300 + [str(grandchild)] * 200)
    assert shell(cmd, owned(harness_pid=os.getpid())).klass == 'cancellation'
    assert sorted(calls) == sorted({pid, grandchild})


def test_kill_without_known_harness_refused(child):
    pid, _ = child
    assert shell(f'kill {pid}', NOBODY).klass == 'refuse'


# ---- descends_from ----------------------------------------------------------------


def fake_proc(tmp_path, parents):
    proc = tmp_path / 'proc'
    for pid, ppid in parents.items():
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / 'status').write_text(f'Name:\tx\nPid:\t{pid}\nPPid:\t{ppid}\nUid:\t1\n')
    return proc


def test_descends_from_walks_ppid(tmp_path):
    proc = fake_proc(tmp_path, {1: 0, 10: 1, 20: 10, 30: 20, 40: 1, 50: 50})
    assert descends_from(20, 10, proc)
    assert descends_from(30, 10, proc)
    assert not descends_from(10, 10, proc)
    assert not descends_from(40, 10, proc)
    assert not descends_from(10, 20, proc)
    assert not descends_from(99, 10, proc)
    assert not descends_from(50, 10, proc)
    assert not descends_from(50, 50, proc)


def test_descends_from_false_on_unreadable_or_malformed_status(tmp_path):
    proc = fake_proc(tmp_path, {1: 0, 10: 1})
    for pid, text in ((20, 'Name:\tx\n'), (30, 'PPid:\tten\n'), (40, 'PPid:\n')):
        (proc / str(pid)).mkdir()
        (proc / str(pid) / 'status').write_text(text)
        assert not descends_from(pid, 10, proc), text
    (proc / '50' / 'status').mkdir(parents=True)
    assert not descends_from(50, 10, proc)
    (proc / '60').mkdir()
    (proc / '60' / 'status').write_text('PPid:\t10\n')
    (proc / '60' / 'status').chmod(0)
    try:
        if os.access(proc / '60' / 'status', os.R_OK):
            pytest.skip('running with privileges that ignore file modes')
        assert not descends_from(60, 10, proc)
    finally:
        (proc / '60' / 'status').chmod(0o644)


def test_descends_from_real_proc(child):
    pid, grandchild = child
    assert descends_from(pid, os.getpid())
    assert descends_from(grandchild, os.getpid())
    assert not descends_from(os.getpid(), os.getpid())
    assert not descends_from(os.getppid(), os.getpid())


# ---- classify: Claude Code --------------------------------------------------------


def test_claude_bash_goes_through_shell():
    assert classify('claude-code', 'Bash', {'command': 'cat a.txt'}, NOBODY).klass == 'read'
    assert classify('claude-code', 'Bash', {'command': 'git status'}, NOBODY).klass == 'refuse'
    assert classify('claude-code', 'Bash', {}, NOBODY).klass == 'refuse'
    assert classify('claude-code', 'Bash', {'command': ['cat', 'a']}, NOBODY).klass == 'refuse'


@pytest.mark.parametrize('tool', ['Read', 'Grep', 'Glob'])
def test_claude_readers(tool):
    assert classify('claude-code', tool, {'file_path': 'a'}, NOBODY).klass == 'read'


def test_claude_taskstop_from_schema():
    data, sch = schema('claude-code-TaskStop.json')
    assert data['tool'] == 'TaskStop' and 'task_id' in sch['properties']
    assert classify('claude-code', 'TaskStop', {'task_id': 'b1'}, NOBODY).klass == 'cancellation'


def test_claude_crondelete_owned_only():
    p = payload('claude-code-CronDelete.json', 'CronDelete')
    assert p['tool_input']['id'] == cron_id()
    mine = owned(cron_jobs=frozenset({cron_id()}))
    assert classify('claude-code', p['tool_name'], p['tool_input'], mine).klass == 'cancellation'
    assert classify('claude-code', p['tool_name'], p['tool_input'], NOBODY).klass == 'refuse'
    assert classify('claude-code', p['tool_name'], {'id': 'other'}, mine).klass == 'refuse'
    assert classify('claude-code', p['tool_name'], {}, mine).klass == 'refuse'


def test_claude_schedulewakeup_stop_only():
    p = payload('claude-code-ScheduleWakeup.json', 'ScheduleWakeup')
    assert classify('claude-code', p['tool_name'], p['tool_input'], NOBODY).klass == 'refuse'
    assert classify('claude-code', p['tool_name'], {'stop': True}, NOBODY).klass == 'cancellation'
    assert classify('claude-code', p['tool_name'], {'stop': False}, NOBODY).klass == 'refuse'
    assert classify('claude-code', p['tool_name'], {'stop': 'true'}, NOBODY).klass == 'refuse'


@pytest.mark.parametrize('query, klass', [
    ('select:TaskStop', 'cancellation'),
    ('select:TaskStop,CronDelete', 'cancellation'),
    ('select:CronDelete,ScheduleWakeup', 'cancellation'),
    ('select:TaskStop,Write', 'refuse'),
    ('select:Write', 'refuse'),
    ('select:WebFetch', 'refuse'),
    ('select:', 'refuse'),
    ('select:TaskStop,', 'refuse'),
    ('TaskStop', 'refuse'),
    ('+cron delete', 'refuse'),
])
def test_claude_toolsearch(query, klass):
    assert classify('claude-code', 'ToolSearch', {'query': query, 'max_results': 5}, NOBODY).klass == klass


@pytest.mark.parametrize('tool, tool_input', [
    ('Edit', {'file_path': 'a', 'old_string': 'x', 'new_string': 'y'}),
    ('Write', {'file_path': 'a', 'content': 'x'}),
    ('NotebookEdit', {'notebook_path': 'a'}),
    ('Agent', {'prompt': 'x'}),
    ('WebFetch', {'url': 'x'}),
    ('CronCreate', {'cron': '* * * * *', 'prompt': 'x'}),
    ('mcp__x__y', {}),
    ('update_goal', {'status': 'paused'}),
    ('collaborationinterrupt_agent', {'target': 'w0'}),
])
def test_claude_refusals(tool, tool_input):
    mine = owned(worker_names=frozenset({'w0'}))
    assert classify('claude-code', tool, tool_input, mine).klass == 'refuse'


# ---- classify: Codex --------------------------------------------------------------


def test_codex_nested_bash_goes_through_shell():
    assert classify('codex', 'Bash', {'command': 'tasks note x "y"'}, NOBODY).klass == 'bookkeeping'
    p = payload('codex-exec_command-yield.json', 'Bash')
    assert classify('codex', p['tool_name'], p['tool_input'], NOBODY).klass == 'refuse'


def test_codex_interrupt_owned_worker_bare_and_root():
    p = payload('codex-interrupt_agent.json', 'collaborationinterrupt_agent')
    names = spawned_names()
    assert names == {'w0', '/root/w0'}
    mine = owned(worker_names=names)
    for target in sorted(names):
        tool_input = {**p['tool_input'], 'target': target}
        assert classify('codex', p['tool_name'], tool_input, mine).klass == 'cancellation'
    assert classify('codex', p['tool_name'], p['tool_input'], mine).klass == 'refuse'
    assert classify('codex', p['tool_name'], {'target': 'w9'}, mine).klass == 'refuse'
    assert classify('codex', p['tool_name'], {'target': '/root/w9'}, mine).klass == 'refuse'
    assert classify('codex', p['tool_name'], {}, mine).klass == 'refuse'


def test_codex_update_goal_paused_only():
    p = next(r['payload'] for r in json.loads((FIX / 'hooks' / 'codex-remaining-tools.json').read_text())['records']
             if r['payload']['tool_name'] == 'update_goal')
    assert set(p['tool_input']) == {'status'}
    assert classify('codex', p['tool_name'], p['tool_input'], NOBODY).klass == 'refuse'
    assert classify('codex', p['tool_name'], {'status': 'paused'}, NOBODY).klass == 'cancellation'
    for status in ('complete', 'blocked', 'active', 'PAUSED', None):
        assert classify('codex', p['tool_name'], {'status': status}, NOBODY).klass == 'refuse'
    assert classify('codex', p['tool_name'], {}, NOBODY).klass == 'refuse'
    # only status may be set (fix round 1, I2)
    for extra in ({'objective': 'keep going'}, {'token_budget': 1e9}):
        assert classify('codex', p['tool_name'], {'status': 'paused', **extra}, NOBODY).klass == 'refuse'


def test_codex_nested_mcp_refused():
    p = payload('codex-mcp-nested.json', 'mcp__codex_apps__pets__list_pets')
    assert classify('codex', p['tool_name'], p['tool_input'], NOBODY).klass == 'refuse'


def test_codex_remaining_tools_refused():
    """Every other hooked Codex tool the probes recorded is refused."""
    records = json.loads((FIX / 'hooks' / 'codex-remaining-tools.json').read_text())['records']
    for r in records:
        p = r['payload']
        if p['tool_name'] == 'update_goal':
            continue
        assert classify('codex', p['tool_name'], p['tool_input'], NOBODY).klass == 'refuse', p['tool_name']


@pytest.mark.parametrize('tool, tool_input', [
    ('apply_patch', {'command': '*** Begin Patch\n*** Add File: a\n+x\n*** End Patch'}),
    ('collaborationspawn_agent', {'task_name': 'w1', 'message': 'x'}),
    ('collaborationsend_message', {'target': 'w0', 'message': 'x'}),
    ('collaborationfollowup_task', {'target': 'w0', 'message': 'x'}),
    ('spawn_agent', {'task_name': 'w1'}),
    ('send_message', {'target': 'w0'}),
    ('Read', {'file_path': 'a'}),
    ('TaskStop', {'task_id': 'x'}),
    ('ToolSearch', {'query': 'select:TaskStop'}),
    ('ScheduleWakeup', {'stop': True}),
    ('CronDelete', {'id': 'j1'}),
])
def test_codex_refusals(tool, tool_input):
    mine = owned(worker_names=frozenset({'w0', '/root/w0'}), cron_jobs=frozenset({'j1'}))
    assert classify('codex', tool, tool_input, mine).klass == 'refuse'


def test_codex_spawn_fixture_refused():
    p = payload('codex-spawn_agent.json', 'collaborationspawn_agent')
    assert classify('codex', p['tool_name'], p['tool_input'], owned(worker_names=spawned_names())).klass == 'refuse'


@pytest.mark.parametrize('tool_input', ['cat a', ['cat', 'a'], None, 3])
@pytest.mark.parametrize('harness, tool', [('claude-code', 'Bash'), ('claude-code', 'TaskStop'),
                                           ('codex', 'update_goal'), ('claude-code', 'Read')])
def test_non_dict_tool_input_refused(harness, tool, tool_input):
    v = classify(harness, tool, tool_input, NOBODY)
    assert v.klass == 'refuse' and 'object' in v.reason


@pytest.mark.parametrize('harness, tool, tool_input', [
    ('claude-code', 'Edit', {'file_path': 'a', 'old_string': 'x', 'new_string': 'y'}),
    ('claude-code', 'Write', {'file_path': 'a', 'content': 'x'}),
    ('claude-code', 'NotebookEdit', {'notebook_path': 'a'}),
    ('codex', 'apply_patch', {'command': '*** Begin Patch\n*** Add File: a\n+x\n*** End Patch'}),
    ('claude-code', 'ToolSearch', {'query': 'select:Write', 'max_results': 5}),
])
def test_paused_write_tools_direct_durable_report_to_tasks_note(harness, tool, tool_input):
    v = classify(harness, tool, tool_input, NOBODY)
    assert v.klass == 'refuse'
    assert 'file writes are refused while paused' in v.reason
    assert 'tasks note' in v.reason
    assert len(v.reason) < 400


@pytest.mark.parametrize('harness, tool, tool_input', [
    ('claude-code', 'AskUserQuestion', {'questions': [{'question': 'Continue?'}]}),
    ('codex', 'request_user_input', {'questions': [{'question': 'Continue?'}]}),
    ('codex', 'request_user_input_async', {'questions': [{'question': 'Continue?'}]}),
    ('claude-code', 'ToolSearch', {'query': 'select:AskUserQuestion', 'max_results': 5}),
])
def test_paused_question_tools_direct_decision_to_closing_message(harness, tool, tool_input):
    v = classify(harness, tool, tool_input, NOBODY)
    assert v.klass == 'refuse'
    assert 'question tools are refused while paused' in v.reason
    assert 'closing message' in v.reason and 'budget:' in v.reason
    assert len(v.reason) < 400
    records = json.loads((FIX / 'hooks' / 'codex-remaining-tools.json').read_text())['records']
    for name in ('request_user_input', 'request_user_input_async'):
        recorded = next(r['payload'] for r in records if r['payload']['tool_name'] == name)
        rv = classify('codex', recorded['tool_name'], recorded['tool_input'], NOBODY)
        assert rv.klass == 'refuse' and 'closing message' in rv.reason


def test_refusal_reasons_truncate_untrusted_text():
    long = 'x' * 5000
    over = 'x' * (allowlist.MAX_TEXT + 100)
    mine = owned(harness_pid=os.getpid())
    for v in (shell(f'git {long}', NOBODY), shell(f'kill {long}', mine), shell(f'cat -{long}', NOBODY),
              shell(f'{long}=1 cat', NOBODY), classify('claude-code', 'CronDelete', {'id': long}, NOBODY),
              classify('codex', 'collaborationinterrupt_agent', {'target': long}, NOBODY),
              shell(f'tasks note hq-123456 {over}', NOBODY),
              classify('claude-code', 'CronDelete', {'id': over}, NOBODY)):
        assert v.klass == 'refuse' and len(v.reason) < 400, len(v.reason)


DEEP = 50_000


def deep_json():
    """A dict nested DEEP levels, parsed from JSON where this interpreter's json accepts
    the depth (3.14 does); otherwise the same object built directly."""
    try:
        return json.loads('{"a":' * DEEP + '1' + '}' * DEEP)
    except RecursionError:
        value = 1
        for _ in range(DEEP):
            value = {'a': value}
        return value


@pytest.mark.parametrize('harness, tool, arg', [
    ('claude-code', 'CronDelete', 'id'),
    ('codex', 'collaborationinterrupt_agent', 'target'),
    ('claude-code', 'ToolSearch', 'query'),
    ('claude-code', 'ScheduleWakeup', 'stop'),
    ('codex', 'update_goal', 'status'),
    ('claude-code', 'Bash', 'command'),
])
def test_deep_argument_refused_without_raising(harness, tool, arg):
    """A deeply nested argument must not raise out of classify (RecursionError in a
    reason's repr would crash the hook, which lets the call through)."""
    mine = owned(worker_names=frozenset({'w0'}), cron_jobs=frozenset({'j1'}), harness_pid=os.getpid())
    v = classify(harness, tool, {arg: deep_json()}, mine)
    assert v.klass == 'refuse' and len(v.reason) < 400


@pytest.mark.parametrize('tool', [['Bash'], {'Read': 1}, None, 3, deep_json])
def test_non_str_tool_name_refused(tool):
    tool = tool() if callable(tool) else tool
    for harness in ('claude-code', 'codex'):
        v = classify(harness, tool, {'command': 'cat a'}, NOBODY)
        assert v.klass == 'refuse' and 'tool name' in v.reason


MB = 1 << 20
BUDGET = 0.05  # the spec's per-call latency budget, in seconds


def fastest(f, runs=3):
    """The result of f and its best wall time over a few runs."""
    best, result = None, None
    for _ in range(runs):
        start = time.perf_counter()
        result = f()
        took = time.perf_counter() - start
        best = took if best is None else min(best, took)
    return result, best


@pytest.mark.parametrize('size', [MB, 10 * MB])
@pytest.mark.parametrize('template', ['cat {}', "tasks note x '{}'", 'cat {}'.format('a ' * 8 + '{}')])
def test_long_command_refused_within_budget(template, size):
    """A padded command is refused by length before any scan or split (fix round 3):
    a hook that outlives the harness's timeout lets the call proceed."""
    cmd = template.format('x' * size)
    v, took = fastest(lambda: shell(cmd, NOBODY))
    assert v.klass == 'refuse' and str(len(cmd)) in v.reason and took < BUDGET, (v.reason[:80], took)
    v, took = fastest(lambda: classify('codex', 'Bash', {'command': cmd}, NOBODY))
    assert v.klass == 'refuse' and took < BUDGET, took


def test_command_length_bound_is_exact():
    assert allowlist.MAX_TEXT == 16384
    at = 'cat ' + 'x' * (allowlist.MAX_TEXT - 4)
    assert len(at) == allowlist.MAX_TEXT and shell(at, NOBODY).klass == 'read'
    assert shell(at + 'x', NOBODY).klass == 'refuse'
    handoff_cmd = "tasks -C .worktrees/task note hq-123456 '" + 'r' * 6500 + "' --stamp"
    v, took = fastest(lambda: shell(handoff_cmd, NOBODY))
    assert v == Verdict('bookkeeping', 'tasks note') and took < BUDGET, took
    prefix = "tasks note hq-123456 '"
    suffix = "'"
    exact_note = prefix + 'n' * (allowlist.MAX_TEXT - len(prefix) - len(suffix)) + suffix
    assert len(exact_note) == allowlist.MAX_TEXT
    v, took = fastest(lambda: shell(exact_note, NOBODY))
    assert v == Verdict('bookkeeping', 'tasks note') and took < BUDGET, took
    over_note = prefix + 'n' * (allowlist.MAX_TEXT + 1 - len(prefix) - len(suffix)) + suffix
    assert len(over_note) == allowlist.MAX_TEXT + 1
    v, took = fastest(lambda: shell(over_note, NOBODY))
    assert v.klass == 'refuse' and '16384' in v.reason and took < BUDGET, (v.reason, took)
    assert 'split a longer pause report across multiple single-line tasks note calls' in v.reason
    for bad in (
        "tasks note hq-123456 '" + 'a' * 5000 + "\nsecond line'",
        'tasks note hq-123456 "' + 'a' * 5000 + '" && ls',
        'cat <<EOF\n' + 'a' * 5000 + '\nEOF',
    ):
        assert shell(bad, NOBODY).klass == 'refuse'


@pytest.mark.parametrize('harness, tool, arg, value', [
    ('claude-code', 'ToolSearch', 'query', 'select:' + 'TaskStop,' * (10 * MB // 9) + 'TaskStop'),
    ('claude-code', 'CronDelete', 'id', 'j' * 10 * MB),
    ('codex', 'collaborationinterrupt_agent', 'target', 'w' * 10 * MB),
    ('codex', 'update_goal', 'status', 'p' * 10 * MB),
])
def test_long_control_argument_refused_within_budget(harness, tool, arg, value):
    mine = owned(worker_names=frozenset({'w0'}), cron_jobs=frozenset({'j1'}))
    v, took = fastest(lambda: classify(harness, tool, {arg: value}, mine))
    assert v.klass == 'refuse' and str(len(value)) in v.reason and took < BUDGET, (v.reason[:80], took)


def test_unknown_harness_is_an_error():
    with pytest.raises(ValueError):
        classify('opencode', 'Bash', {'command': 'cat a'}, NOBODY)


# ---- fixtures bind what classify reads ---------------------------------------------


def test_cancellation_controls_match_recorded_names_and_arguments():
    """Each control classify accepts reads the argument its fixture names, under the hook
    name the fixtures and the hook-tool-names fact record."""
    controls = allowlist.CONTROLS
    assert controls == {
        'claude-code': {'TaskStop': None, 'CronDelete': 'id', 'ScheduleWakeup': 'stop', 'ToolSearch': 'query'},
        'codex': {'collaborationinterrupt_agent': 'target', 'update_goal': 'status'},
    }
    _, sch = schema('claude-code-TaskStop.json')
    assert 'task_id' in sch['properties']
    _, sch = schema('claude-code-CronDelete.json')
    assert sch['required'] == ['id']
    assert set(payload('claude-code-CronDelete.json', 'CronDelete')['tool_input']) == {'id'}
    _, sch = schema('claude-code-ScheduleWakeup.json')
    assert sch['properties']['stop']['type'] == 'boolean'
    data, sch = schema('codex-interrupt_agent.json')
    assert (data['namespace'] + data['tool'], sch['required']) == ('collaborationinterrupt_agent', ['target'])
    assert set(payload('codex-interrupt_agent.json', 'collaborationinterrupt_agent')['tool_input']) == {'target'}
    assert {'CronDelete', 'ScheduleWakeup', 'ToolSearch', 'Bash'} <= hook_names('claude-code')
    assert {'collaborationinterrupt_agent', 'update_goal', 'Bash', 'apply_patch'} <= hook_names('codex')
    assert 'exec.exec_command=Bash' in fact('hook-tool-names', 'codex')['value']
    for name in ('claude-code-subagent-bash-denied.json', 'codex-exec_command-yield.json'):
        assert 'command' in payload(name, 'Bash')['tool_input']


def test_unhooked_codex_controls_still_unhooked():
    """write_stdin and wait never reach classify; a Codex that starts hooking them
    must prompt the spec's follow-up."""
    unhooked = fact('hook-unhooked-tools', 'codex')['value']
    assert 'exec.write_stdin' in unhooked and 'wait' in unhooked
    for name in ('codex-write_stdin.json', 'codex-wait.json'):
        assert json.loads((FIX / 'hooks' / name).read_text())['records'] == []


# ---- touches_protected ------------------------------------------------------------


@pytest.fixture
def protected(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setenv('HOME', str(home))
    return [home / '.local' / 'state' / 'hq' / 'pause', tmp_path / 'hq' / 'tools' / 'turn_pause' / 'limits.toml']


def test_touches_protected(protected):
    state, limits = protected
    assert touches_protected({'command': 'cat ~/.local/state/hq/pause/x.json'}, protected)
    assert touches_protected({'command': f'cat {state}/x.json'}, protected)
    assert touches_protected({'file_path': str(limits), 'old_string': 'a', 'new_string': 'b'}, protected)
    assert touches_protected({'edits': [{'path': f'x {limits}'}]}, protected)
    assert touches_protected({'file_path': '~/.local/state/hq/pause'}, protected)
    assert not touches_protected({'command': 'cat ~/.local/state/hq/other'}, protected)
    assert not touches_protected({'file_path': 'limits.toml', 'n': 3, 'flag': True, 'none': None}, protected)
    assert not touches_protected({}, protected)


def nest(leaf, depth, as_dict):
    value = leaf
    for _ in range(depth):
        value = {'k': value} if as_dict else [value]
    return value


@pytest.mark.parametrize('as_dict', [False, True])
def test_touches_protected_deep_input(protected, as_dict):
    """A deeply nested input neither escapes as RecursionError nor hides a path (I3)."""
    state, _ = protected
    assert touches_protected({'x': nest(f'cat {state}/x', 20000, as_dict)}, protected)
    assert not touches_protected({'x': nest('cat a', 20000, as_dict)}, protected)


def test_touches_protected_large_input_within_budget(protected):
    """touches_protected runs on every call, paused or not, where a multi-megabyte Write
    is normal: it must stay linear and within the per-call budget."""
    state, limits = protected
    big = 'z' * 10 * MB
    for tool_input, expected in (
        ({'content': big}, False),
        ({'content': big + str(limits)}, True),
        ({'content': big, 'file_path': '~/.local/state/hq/pause/x'}, True),
        ({'edits': [{'old_string': 'a' * 100, 'new_string': 'b' * 100}] * 10000}, False),
        ({'edits': [{'old_string': 'a' * 100, 'new_string': 'b' * 100}] * 10000 + [{'p': f'{state}/x'}]}, True),
    ):
        result, took = fastest(lambda: touches_protected(tool_input, protected))
        assert result is expected and took < BUDGET, took
