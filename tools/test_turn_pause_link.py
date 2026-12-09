"""Shell-launched child sessions: which root a session's hook events belong to, and how
a linked child's events land in its root's record (docs/turn-pause.md, "Shell-launched
sessions").

The linkage tests read synthetic /proc trees. The routing tests drive hook.decide with
the harness process and its environment tokens chosen by the test, never the host's. The
entry tests run tools/turn-pause under stub `claude` and `codex` processes, whose real
/proc entries carry the tokens the test puts in their environment.
"""
import json
import os
import subprocess
import sys
import time

import pytest

from test_turn_pause_hook import (
    CHILD_TEXT,
    ENTRY,
    T0,
    Driver,
    _proc,
    _spend_entry,
    _write_spend_signal,
    claude_bare,
    claude_pre,
    claude_prompt,
    codex_bare,
    codex_pre,
    codex_prompt,
    codex_subagent_start,
    denied,
    desktop_alerts,  # noqa: F401  (a fixture)
    make_env,
    notices,  # noqa: F401  (a fixture)
    reason,
    write_limits,
)
from turn_pause import hook, link
from turn_pause.link import Link, Links
from turn_pause.state import MAX_MAINTENANCE, Store, state_dir

ROOT = '11111111-1111-4111-8111-111111111111'
OTHER = '22222222-2222-4222-8222-222222222222'
CHILD = '33333333-3333-4333-8333-333333333333'
GRAND = '44444444-4444-4444-8444-444444444444'
HQ = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hq')


# --- synthetic process trees and stores --------------------------------------------------

def environ(root, pid, **values):
    (root / str(pid) / 'environ').write_bytes(b''.join(f'{k}={v}\0'.encode() for k, v in values.items()))


def live(store, harness, root, created_at=None):
    """A root with active state, as a genuine prompt leaves it."""
    with store.locked(harness, root) as record:
        if created_at is not None:
            record.created_at = created_at


def ended(store, harness, root):
    live(store, harness, root)
    assert store.end(harness, root, T0, compactions_counted=False)


def evaluate(store, harness, session, pid, proc, env=None, above=None):
    return link.evaluate(store, Links(store.dir), harness, session, pid, env or {},
                         above=lambda: above, proc=proc)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'state')


@pytest.fixture
def proc(tmp_path):
    root = tmp_path / 'proc'
    _proc(root, 50, 'claude', 40)
    return root


# --- tokens ------------------------------------------------------------------------------

def test_environ_tokens_name_the_harness_of_each_session_variable(proc):
    environ(proc, 50, PATH='/bin', CLAUDE_CODE_SESSION_ID=ROOT, CODEX_THREAD_ID=OTHER, CODEX_SESSION_ID='x')
    assert link.environ_tokens(50, proc) == [('claude-code', ROOT), ('codex', OTHER)]


def test_environ_tokens_skip_empty_values_and_other_names(proc):
    environ(proc, 50, CLAUDE_CODE_SESSION_ID='', XCLAUDE_CODE_SESSION_ID=ROOT, CODEX_THREAD_ID_X=OTHER)
    assert link.environ_tokens(50, proc) == []


def test_environ_tokens_are_none_when_the_environment_cannot_be_read(proc):
    assert link.environ_tokens(50, proc) is None
    assert link.environ_tokens(51, proc) is None


def test_env_tokens_read_the_hook_environment():
    assert link.env_tokens({'CODEX_THREAD_ID': OTHER, 'HOME': '/h'}) == [('codex', OTHER)]


# --- link files --------------------------------------------------------------------------

def test_a_link_round_trips_and_a_missing_one_is_none(store):
    links = Links(store.dir)
    assert links.read('codex', CHILD) is None
    links.write('codex', CHILD, Link(77, ('claude-code', ROOT), 'environ'))
    assert links.read('codex', CHILD) == Link(77, ('claude-code', ROOT), 'environ')
    links.write('codex', CHILD, Link(None, None, None))
    assert links.read('codex', CHILD) == Link(None, None, None)


def test_link_files_stay_out_of_the_root_listing(store):
    live(store, 'claude-code', ROOT)
    Links(store.dir).write('codex', CHILD, Link(77, ('claude-code', ROOT), 'environ'))
    assert [os.path.basename(p) for p in store._files()] == [f'claude-code-{ROOT}.json']
    assert store.latest_for_cwd('/nowhere') is None


@pytest.mark.parametrize('text', [
    '', 'null', '{"version":2,"harness":"codex","session":"s","pid":1,"root":null,"via":null}',
    '{"version":1,"harness":"codex","session":"other","pid":1,"root":null,"via":null}',
    '{"version":1,"harness":"codex","session":"s","pid":"1","root":null,"via":null}',
    '{"version":1,"harness":"codex","session":"s","pid":1,"root":["claude-code"],"via":"environ"}',
    '{"version":1,"harness":"codex","session":"s","pid":1,"root":["claude-code","r"],"via":"guess"}',
    '{"version":1,"harness":"codex","session":"s","pid":1,"root":null,"via":"environ"}',
    '{"version":1,"harness":"codex","session":"s","pid":1,"root":null,"via":null,"extra":1}',
])
def test_a_malformed_link_file_is_an_error_not_an_absent_link(store, text):
    links = Links(store.dir)
    links.write('codex', 's', Link(1, None, None))
    with open(os.path.join(store.dir, 'links', 'codex-s.json'), 'w') as f:
        f.write(text)
    with pytest.raises(link.LinkError):
        links.read('codex', 's')


@pytest.mark.parametrize('name,text', [
    ('1-s.json', '{"version":1,"harness":1,"session":"s","pid":1,"root":null,"via":null}'),
    ('codex-.json', '{"version":1,"harness":"codex","session":"","pid":1,"root":null,"via":null}'),
])
def test_a_link_file_whose_identity_is_no_session_name_is_an_error(store, name, text):
    links = Links(store.dir)
    links.write('codex', CHILD, Link(1, None, None))
    with open(os.path.join(links.dir, name), 'w') as f:
        f.write(text)
    with pytest.raises(link.LinkError):
        links.session_for_pid(1)


@pytest.mark.parametrize('harness,session', [
    ('codex', '../escape'), ('codex', ''), ('codex', '..'), ('co/dex', 's'), ('codex', 'a\0b'), ('codex', 's' * 129),
    ('codex', None),
])
def test_a_name_that_could_leave_the_links_directory_is_refused(store, tmp_path, harness, session):
    links = Links(store.dir)
    with pytest.raises(link.LinkError):
        links.read(harness, session)
    with pytest.raises(link.LinkError):
        links.write(harness, session, Link(1, None, None))
    assert not os.path.exists(links.dir) and not (tmp_path / 'escape.json').exists()


def test_a_link_path_that_is_not_a_regular_file_is_an_error_at_once(store):
    links = Links(store.dir)
    links.write('codex', 'other', Link(1, None, None))
    os.mkfifo(os.path.join(links.dir, f'codex-{CHILD}.json'))
    os.mkdir(os.path.join(links.dir, f'codex-{GRAND}.json'))
    for session in (CHILD, GRAND):
        with pytest.raises(link.LinkError, match='not a regular file'):
            links.read('codex', session)


def test_the_session_of_a_harness_pid_is_found_among_the_links(store):
    links = Links(store.dir)
    links.write('claude-code', ROOT, Link(40, None, None))
    links.write('codex', CHILD, Link(50, ('claude-code', ROOT), 'environ'))
    assert links.session_for_pid(50) == ('codex', CHILD)
    assert links.session_for_pid(40) == ('claude-code', ROOT)
    assert links.session_for_pid(41) is None


def test_prune_removes_only_links_older_than_the_ended_retention(store):
    links = Links(store.dir)
    links.write('codex', 'old', Link(1, None, None))
    links.write('codex', 'new', Link(2, None, None))
    now = time.time()
    path = os.path.join(store.dir, 'links', 'codex-old.json')
    os.utime(path, (now - 31 * 86400, now - 31 * 86400))
    assert links.prune(now) == 1
    assert links.read('codex', 'old') is None and links.read('codex', 'new') == Link(2, None, None)


def test_prune_removes_a_bounded_number_each_pass(store):
    links = Links(store.dir)
    now = time.time()
    for n in range(MAX_MAINTENANCE + 3):
        links.write('codex', f's{n}', Link(n + 1, None, None))
        os.utime(os.path.join(links.dir, f'codex-s{n}.json'), (now - 31 * 86400, now - 31 * 86400))
    assert links.prune(now) == MAX_MAINTENANCE
    assert links.prune(now) == 3


def test_a_link_removed_while_the_links_are_scanned_is_skipped(store, monkeypatch):
    links = Links(store.dir)
    links.write('codex', CHILD, Link(50, None, None))
    monkeypatch.setattr(links, '_names', lambda: ['codex-gone.json', f'codex-{CHILD}.json'])
    assert links.session_for_pid(50) == ('codex', CHILD)


# --- the decision ------------------------------------------------------------------------

def test_a_session_with_no_token_and_no_harness_above_is_its_own_root(store, proc):
    environ(proc, 50, PATH='/bin')
    assert evaluate(store, 'claude-code', CHILD, 50, proc) == Link(50, None, None)


def test_a_token_in_the_harness_environment_links_to_a_live_root(store, proc):
    live(store, 'claude-code', ROOT)
    environ(proc, 50, CLAUDE_CODE_SESSION_ID=ROOT)
    assert evaluate(store, 'codex', CHILD, 50, proc) == Link(50, ('claude-code', ROOT), 'environ')


def test_the_sessions_own_token_is_not_a_parent(store, proc):
    live(store, 'claude-code', CHILD)
    environ(proc, 50, CLAUDE_CODE_SESSION_ID=CHILD)
    assert evaluate(store, 'claude-code', CHILD, 50, proc) == Link(50, None, None)


def test_a_candidate_that_resolves_to_the_sessions_own_root_is_no_parent(store, proc):
    live(store, 'claude-code', ROOT)
    Links(store.dir).write('codex', CHILD, Link(40, ('claude-code', ROOT), 'environ'))
    environ(proc, 50, CODEX_THREAD_ID=CHILD)
    assert evaluate(store, 'claude-code', ROOT, 50, proc) == Link(50, None, None)
    environ(proc, 50, PATH='/bin')
    assert evaluate(store, 'claude-code', ROOT, 50, proc, above=40) == Link(50, None, None)


@pytest.mark.parametrize('prepare', [lambda store: None, lambda store: ended(store, 'claude-code', ROOT)])
def test_a_token_naming_no_live_root_does_not_link(store, proc, prepare):
    prepare(store)
    environ(proc, 50, CLAUDE_CODE_SESSION_ID=ROOT)
    assert evaluate(store, 'codex', CHILD, 50, proc) == Link(50, None, None)


def test_the_hook_environment_is_read_only_when_the_harness_environment_is_unreadable(store, proc):
    live(store, 'codex', ROOT)
    live(store, 'codex', OTHER)
    env = {'CODEX_THREAD_ID': ROOT}
    assert evaluate(store, 'claude-code', CHILD, 50, proc, env) == Link(50, ('codex', ROOT), 'hook-env')
    assert evaluate(store, 'claude-code', CHILD, None, proc, env) == Link(None, ('codex', ROOT), 'hook-env')
    environ(proc, 50, CODEX_THREAD_ID=OTHER)
    assert evaluate(store, 'claude-code', CHILD, 50, proc, env) == Link(50, ('codex', OTHER), 'environ')
    environ(proc, 50, PATH='/bin')
    assert evaluate(store, 'claude-code', CHILD, 50, proc, env) == Link(50, None, None)


def test_a_token_naming_a_linked_child_resolves_to_that_childs_root(store, proc):
    live(store, 'claude-code', ROOT)
    Links(store.dir).write('codex', CHILD, Link(40, ('claude-code', ROOT), 'environ'))
    environ(proc, 50, CODEX_THREAD_ID=CHILD)
    assert evaluate(store, 'claude-code', GRAND, 50, proc) == Link(50, ('claude-code', ROOT), 'environ')
    environ(proc, 50, CODEX_THREAD_ID=CHILD, CLAUDE_CODE_SESSION_ID=ROOT)
    assert evaluate(store, 'claude-code', GRAND, 50, proc) == Link(50, ('claude-code', ROOT), 'environ')


def test_a_token_naming_a_native_worker_resolves_to_the_workers_root(store, proc):
    with store.locked('codex', ROOT) as record:
        record.state.workers.add('worker-thread')
    environ(proc, 50, CODEX_THREAD_ID='worker-thread')
    assert evaluate(store, 'claude-code', CHILD, 50, proc) == Link(50, ('codex', ROOT), 'environ')


def test_among_several_live_roots_the_most_recently_created_wins(store, proc):
    live(store, 'claude-code', ROOT, created_at=100.0)
    live(store, 'codex', OTHER, created_at=200.0)
    environ(proc, 50, CLAUDE_CODE_SESSION_ID=ROOT, CODEX_THREAD_ID=OTHER)
    assert evaluate(store, 'claude-code', CHILD, 50, proc) == Link(50, ('codex', OTHER), 'environ')
    live(store, 'claude-code', ROOT, created_at=300.0)
    assert evaluate(store, 'claude-code', CHILD, 50, proc) == Link(50, ('claude-code', ROOT), 'environ')


def test_a_stripped_launch_links_through_the_harness_process_above_it(store, proc):
    live(store, 'claude-code', ROOT)
    Links(store.dir).write('claude-code', ROOT, Link(40, None, None))
    environ(proc, 50, PATH='/bin')
    assert evaluate(store, 'codex', CHILD, 50, proc, above=40) == Link(50, ('claude-code', ROOT), 'ancestry')
    assert evaluate(store, 'codex', CHILD, 50, proc, above=41) == Link(50, None, None)


def test_the_harness_above_is_consulted_only_when_no_token_links(store, proc):
    live(store, 'claude-code', ROOT)
    live(store, 'codex', OTHER)
    Links(store.dir).write('codex', OTHER, Link(40, None, None))
    environ(proc, 50, CLAUDE_CODE_SESSION_ID=ROOT)

    def above():
        raise AssertionError('not consulted')
    got = link.evaluate(store, Links(store.dir), 'codex', CHILD, 50, {}, above=above, proc=proc)
    assert got == Link(50, ('claude-code', ROOT), 'environ')


def test_harness_above_is_the_next_harness_process_over_the_given_one(tmp_path):
    proc = tmp_path / 'proc'
    _proc(proc, 60, 'codex', 55)
    _proc(proc, 55, 'bash', 40)
    _proc(proc, 40, 'claude', 1)
    _proc(proc, 1, 'systemd', 0)
    assert hook.harness_above(60, proc) == 40
    assert hook.harness_above(40, proc) is None
    assert hook.harness_above(99, proc) is None


# --- routing: a linked child's events land in its root's record -------------------------------

class Host:
    """The process view the hook sees: the harness pid each call runs under, the tokens
    in each harness process's environment, and the harness process above each."""

    def __init__(self, monkeypatch):
        self.pid = None
        self.tokens = {}
        self.above = {}
        monkeypatch.setattr(hook, 'find_harness_pid', self.find)
        monkeypatch.setattr(hook, 'harness_above', lambda pid, proc='/proc': self.above.get(pid))
        monkeypatch.setattr(link, 'environ_tokens', lambda pid, proc='/proc': self.tokens.get(pid, []))

    def find(self, start, proc='/proc'):
        return self.pid if start == os.getppid() else start


class Session(Driver):
    """A Driver for one session under one harness process."""

    def __init__(self, tmp_path, host, harness, session, pid):
        limits = tmp_path / 'limits.toml'
        kept = limits.read_bytes() if limits.exists() else None
        super().__init__(tmp_path, harness)
        if kept is not None:
            limits.write_bytes(kept)  # one limits file for the family: a rewrite would read as a change
        self.root, self.host, self.pid = session, host, pid

    def __call__(self, event, payload, dt=1.0):
        self.host.pid = self.pid
        return super().__call__(event, payload, dt)

    def end(self):
        return self('SessionEnd', (claude_bare if self.harness == 'claude-code' else codex_bare)('SessionEnd'))


@pytest.fixture
def host(monkeypatch):
    return Host(monkeypatch)


def family(tmp_path, host, parent='claude-code', child='codex'):
    """A root with a started turn, and a child session whose harness environment names it."""
    root = Session(tmp_path, host, parent, ROOT, 40)
    root.prompt('do the work')
    kid = Session(tmp_path, host, child, CHILD, 50)
    kid.t = root.t
    host.tokens[50] = [(parent, ROOT)]
    return root, kid


PAIRS = [('claude-code', 'claude-code'), ('claude-code', 'codex'), ('codex', 'claude-code'), ('codex', 'codex')]


@pytest.mark.parametrize('parent,child', PAIRS)
def test_a_childs_prompt_starts_no_turn_of_its_own_and_sets_no_budget(tmp_path, host, parent, child):
    root, kid = family(tmp_path, host, parent, child)
    before = root.state().turn
    assert kid.prompt('budget: 99h, 9000 calls\nreview the change') is None
    assert kid.store.read(child, CHILD) is None
    turn = root.state().turn
    assert (turn.started, turn.limits, turn.calls) == (before.started, before.limits, before.calls)
    assert turn.spawns == 1 and root.state().budget_note is None
    assert f'{child}:{CHILD}' in root.state().workers
    assert Links(kid.store.dir).read(child, CHILD) == Link(50, (parent, ROOT), 'environ')
    assert Links(kid.store.dir).read(parent, ROOT) == Link(40, None, None)


@pytest.mark.parametrize('parent,child', PAIRS)
def test_a_childs_calls_are_judged_but_count_no_root_call_and_stay_out_of_flight(tmp_path, host, parent, child):
    root, kid = family(tmp_path, host, parent, child)
    kid.prompt('review')
    for _ in range(3):
        assert kid.bash('ls', dt=20) is None
    turn = root.state().turn
    assert turn.calls == 0 and turn.spawns == 1 and turn.in_flight == {}
    assert turn.active == pytest.approx(kid.t - turn.started)
    root.t = kid.t
    assert root.bash('ls') is None
    turn = root.state().turn
    assert turn.calls == 1 and len(turn.in_flight) == 1


def test_each_launched_process_is_one_spawn(tmp_path, host):
    root, kid = family(tmp_path, host)
    kid.prompt('review')
    kid.bash('ls')
    kid.end()
    again = Session(tmp_path, host, 'codex', CHILD, 51)
    again.t = kid.t
    host.tokens[51] = [('claude-code', ROOT)]
    again.prompt('one more thing')
    again.bash('ls')
    assert root.state().turn.spawns == 2
    assert Links(root.store.dir).read('codex', CHILD) == Link(51, ('claude-code', ROOT), 'environ')


def test_a_child_that_outlives_the_turn_is_not_counted_again(tmp_path, host):
    root, kid = family(tmp_path, host)
    kid.prompt('review')
    root.t = kid.t
    root.prompt('next request')
    kid.t = root.t
    kid.bash('ls')
    assert root.state().turn.spawns == 0


def test_a_paused_root_refuses_its_child_with_the_child_text(tmp_path, host, monkeypatch):
    root, kid = family(tmp_path, host)
    write_limits(root.limits, calls=1)
    root.t = kid.t
    root.prompt('work')
    kid.t = root.t
    kid.prompt('review')
    root.t = kid.t
    assert not denied(root.bash('ls')) and denied(root.bash('ls'))
    kid.t = root.t
    out = kid.bash('touch x')
    assert denied(out) and reason(out).startswith(CHILD_TEXT.format(limit='calls'))
    assert root.state().paused == 'calls'
    with root.store.locked('claude-code', ROOT) as record:
        record.state.worker_names.add('reviewer')
        record.state.cron_jobs['job'] = 'nightly'
    from turn_pause import allowlist
    seen = []
    real = allowlist.classify

    def classify(harness, tool, tool_input, owned):
        seen.append((harness, owned))
        return real(harness, tool, tool_input, owned)
    monkeypatch.setattr(allowlist, 'classify', classify)
    assert not denied(kid.bash('tasks note hq-123456 "stopped"'))
    assert seen == [('codex', allowlist.Owned(frozenset(), frozenset(), 50))]


def test_a_childs_prompt_lifts_no_pause(tmp_path, host):
    root, kid = family(tmp_path, host)
    write_limits(root.limits, calls=1)
    root.t = kid.t
    root.prompt('work')
    assert not denied(root.bash('ls')) and denied(root.bash('ls'))
    kid.t = root.t
    kid.prompt('budget: 99h\ncarry on')
    assert root.state().paused == 'calls'
    assert denied(kid.bash('touch x'))


def test_children_over_the_spawn_limit_pause_the_tree(tmp_path, host):
    root = Session(tmp_path, host, 'claude-code', ROOT, 40)
    write_limits(root.limits, spawns=1)
    root.prompt('work')
    kid = None
    for n, name in enumerate((CHILD, GRAND)):
        kid = Session(tmp_path, host, 'codex', name, 50 + n)
        host.tokens[50 + n] = [('claude-code', ROOT)]
        kid.t = root.t
        kid.prompt('review')
    root.t = kid.t
    out = root.bash('ls')
    assert denied(out) and root.state().paused == 'spawns' and root.state().turn.spawns == 2


def test_a_child_changes_none_of_the_roots_own_records(tmp_path, host):
    root, kid = family(tmp_path, host, 'claude-code', 'claude-code')
    before = root.state()
    assert before.cwd not in (None, '/elsewhere') and before.harness_pid == 40
    kid('UserPromptSubmit', dict(claude_prompt('review'), cwd='/elsewhere'))
    pre = dict(claude_pre('ScheduleWakeup', {'prompt': 'tick', 'delaySeconds': 60}, 'w1'), cwd='/elsewhere')
    assert kid('PreToolUse', pre) is None
    stop = dict(claude_bare('Stop'), session_crons=[{'id': 'job', 'prompt': 'nightly'}], cwd='/elsewhere')
    kid('Stop', stop)
    after = root.state()
    assert (after.cwd, after.harness_pid, after.other_pids) == (before.cwd, 40, set())
    assert after.wakeups == [] and after.cron_jobs == {} and after.worker_names == set()


def test_a_root_first_seen_on_a_tool_call_still_records_its_harness_process(tmp_path, host):
    root = Session(tmp_path, host, 'claude-code', ROOT, 40)
    assert root.bash('ls') is None
    assert root.state().harness_pid == 40 and root.state().cwd is not None
    assert Links(root.store.dir).read('claude-code', ROOT) == Link(40, None, None)


def test_a_childs_session_end_leaves_the_root_and_an_ended_root_keeps_its_child(tmp_path, host):
    root, kid = family(tmp_path, host)
    kid.prompt('review')
    kid.end()
    assert root.state() is not None and root.state().turn.spawns == 1
    root.t = kid.t
    root.end()
    assert root.state() is None
    kid.t = root.t
    assert kid.prompt('budget: 2h\nkeep going') is None
    assert kid.store.read('codex', CHILD) is None
    out = kid.bash('touch x')
    assert denied(out) and reason(out).startswith(hook.CHILD_ENDED_TEXT)
    assert not denied(kid.bash('tasks note hq-123456 "launcher ended"'))
    kid('Stop', codex_bare('Stop'))
    assert root.state() is None


@pytest.mark.parametrize('harness,variable', [('claude-code', 'CLAUDE_CODE_SESSION_ID'), ('codex', 'CODEX_THREAD_ID')])
def test_a_child_whose_harness_process_is_not_found_links_by_the_hook_environment_and_ends_nothing(
        tmp_path, host, harness, variable):
    root = Session(tmp_path, host, harness, ROOT, 40)
    root.prompt('work')
    kid = Session(tmp_path, host, harness, CHILD, None)
    kid.t = root.t
    kid.env[variable] = ROOT
    kid.prompt('review')
    assert Links(root.store.dir).read(harness, CHILD) == Link(None, (harness, ROOT), 'hook-env')
    kid.end()
    state = root.state()
    assert state is not None and (state.harness_pid, state.turn.spawns) == (40, 1)


def test_a_roots_session_end_prunes_old_links(tmp_path, host):
    root, kid = family(tmp_path, host)
    kid.prompt('review')
    links = Links(root.store.dir)
    links.write('codex', 'long-gone', Link(9, None, None))
    old = kid.t - 31 * 86400
    os.utime(os.path.join(links.dir, 'codex-long-gone.json'), (old, old))
    kid.end()
    assert links.read('codex', 'long-gone') is not None
    root.t = kid.t
    root.end()
    assert links.read('codex', 'long-gone') is None
    assert links.read('codex', CHILD) == Link(50, ('claude-code', ROOT), 'environ')


def test_a_childs_prompt_under_a_root_with_no_turn_starts_an_implicit_one(tmp_path, host):
    root = Session(tmp_path, host, 'claude-code', ROOT, 40)
    live(root.store, 'claude-code', ROOT)
    assert root.state().turn is None
    kid = Session(tmp_path, host, 'codex', CHILD, 50)
    host.tokens[50] = [('claude-code', ROOT)]
    assert kid.prompt('budget: 99h\nreview') is None
    turn = root.state().turn
    assert turn is not None and (turn.spawns, turn.calls) == (1, 0)
    assert root.state().budget_note is None and kid.store.read('codex', CHILD) is None


def test_a_child_of_an_ended_root_resumes_with_it(tmp_path, host):
    root, kid = family(tmp_path, host)
    kid.prompt('review')
    root.t = kid.t
    root.end()
    root.prompt('back again')
    kid.t = root.t
    assert kid.bash('ls') is None
    assert root.state().turn.calls == 0 and root.state().turn.spawns == 0


def test_a_childs_native_subagents_count_as_spawns_under_its_own_name(tmp_path, host):
    root, kid = family(tmp_path, host, 'codex', 'claude-code')
    kid.prompt('review')
    assert kid('PreToolUse', claude_pre('Agent', {'prompt': 'look'}, 'agent-call')) is None
    assert kid('PreToolUse', claude_pre('Bash', {'command': 'ls'}, 'sub-call', agent='sub1')) is None
    state = root.state()
    assert state.turn.spawns == 2 and state.turn.calls == 0
    assert {f'claude-code:{CHILD}', f'claude-code:{CHILD}/sub1'} <= state.workers
    assert f'claude-code:{CHILD}/agent-call' in state.turn.spawn_keys


def test_a_codex_childs_subagent_start_is_a_spawn_of_the_root(tmp_path, host):
    root, kid = family(tmp_path, host, 'claude-code', 'codex')
    kid.prompt('review')
    kid('SubagentStart', codex_subagent_start('worker-7'))
    assert root.state().turn.spawns == 2


def test_a_grandchild_lands_in_the_same_root(tmp_path, host):
    root, kid = family(tmp_path, host, 'claude-code', 'codex')
    kid.prompt('review')
    grand = Session(tmp_path, host, 'claude-code', GRAND, 60)
    grand.t = kid.t
    host.tokens[60] = [('claude-code', ROOT), ('codex', CHILD)]
    grand.prompt('check one file')
    grand.bash('ls')
    assert root.state().turn.spawns == 2 and root.state().turn.calls == 0
    assert Links(root.store.dir).read('claude-code', GRAND) == Link(60, ('claude-code', ROOT), 'environ')
    assert grand.store.read('claude-code', GRAND) is None


def test_a_stripped_launch_links_through_the_launchers_recorded_process(tmp_path, host):
    root = Session(tmp_path, host, 'claude-code', ROOT, 40)
    root.prompt('work')
    kid = Session(tmp_path, host, 'codex', CHILD, 50)
    kid.t = root.t
    host.above[50] = 40
    kid.prompt('budget: 99h\nreview')
    assert root.state().turn.spawns == 1 and kid.store.read('codex', CHILD) is None
    assert Links(root.store.dir).read('codex', CHILD) == Link(50, ('claude-code', ROOT), 'ancestry')


def test_a_token_for_an_ended_root_leaves_the_session_its_own_root(tmp_path, host):
    root, kid = family(tmp_path, host)
    root.end()
    kid.t = root.t
    kid.prompt('budget: 2h\nreview')
    state = kid.store.read('codex', CHILD)
    assert state is not None and state.turn.limits.active_seconds == 7200
    assert kid.bash('ls') is None
    assert kid.store.read('codex', CHILD).turn.calls == 1
    assert Links(kid.store.dir).read('codex', CHILD) == Link(50, None, None)


def test_a_session_resumed_by_another_process_is_decided_again(tmp_path, host):
    root, kid = family(tmp_path, host)
    kid.prompt('review')
    human = Session(tmp_path, host, 'codex', CHILD, 70)
    human.t = kid.t
    human.prompt('I will take it from here')
    assert human.store.read('codex', CHILD) is not None
    assert Links(root.store.dir).read('codex', CHILD) == Link(70, None, None)
    assert root.state().turn.spawns == 1


def test_a_pause_reached_on_a_childs_call_notifies_for_the_root(tmp_path, host, monkeypatch):
    sent = []
    monkeypatch.setattr(hook.notify, 'send', lambda title, body, **kw: sent.append((title, body, kw)) or None)
    root = Session(tmp_path, host, 'claude-code', ROOT, 40)
    write_limits(root.limits, spawns=1)
    root.prompt('work')
    kid = None
    for n, name in enumerate((CHILD, GRAND)):
        kid = Session(tmp_path, host, 'codex', name, 50 + n)
        host.tokens[50 + n] = [('claude-code', ROOT)]
        kid.t = root.t + n
        kid.prompt('review')
    out = kid.bash('ls')
    assert denied(out) and reason(out).startswith(CHILD_TEXT.format(limit='spawns'))
    assert [(title, kw['agent']) for title, _, kw in sent] == [('turn paused (spawns)', f'claude-code:{ROOT}')]
    assert f'claude-code session {ROOT}' in sent[0][1]


def test_a_spend_signal_for_a_childs_own_tree_refuses_that_child_and_leaves_the_root(
        tmp_path, host, notices, desktop_alerts):  # noqa: F811
    root, kid = family(tmp_path, host, 'claude-code', 'codex')
    kid.prompt('review')
    entry = _spend_entry('codex', CHILD, episode='ep-child', now_s=kid.t)
    _write_spend_signal(kid.env, [entry], now_s=kid.t)
    out = kid.bash('touch x')
    assert denied(out)
    assert reason(out).startswith("turn paused: spend. This session's own token spend")
    assert 'obs measured 500.0M tokens in 72 h against a threshold of 350.0M' in reason(out)
    assert 'episode ep-child' in reason(out)
    assert not denied(kid.bash('tasks note hq-123456 "spend signal ep-child"'))
    state = root.state()
    assert state.paused is None and state.spend_snapshot is None and state.turn.calls == 0
    root.t = kid.t
    assert root.bash('ls') is None
    other = Session(tmp_path, host, 'codex', GRAND, 51)
    host.tokens[51] = [('claude-code', ROOT)]
    other.t = root.t
    other.prompt('another review')
    assert other.bash('ls') is None
    assert notices == [] and desktop_alerts == []
    _write_spend_signal(kid.env, [], now_s=other.t)
    kid.t = other.t
    assert kid.bash('touch x') is None


def test_a_spend_signal_for_the_root_pauses_the_tree_on_a_childs_call(
        tmp_path, host, notices, desktop_alerts):  # noqa: F811
    root, kid = family(tmp_path, host, 'claude-code', 'codex')
    kid.prompt('review')
    _write_spend_signal(kid.env, [_spend_entry('claude-code', ROOT, episode='ep-root', now_s=kid.t)], now_s=kid.t)
    out = kid.bash('touch x')
    assert denied(out) and reason(out).startswith(CHILD_TEXT.format(limit='spend'))
    assert root.state().paused == 'spend'
    assert [title for title, _, _ in notices] == ['turn paused (spend)']


def test_a_limit_warning_waits_for_the_roots_own_call(tmp_path, host):
    root = Session(tmp_path, host, 'claude-code', ROOT, 40)
    write_limits(root.limits, spawns=4)
    root.prompt('work')
    kid = None
    for n, name in enumerate((CHILD, GRAND, OTHER)):
        kid = Session(tmp_path, host, 'codex', name, 50 + n)
        host.tokens[50 + n] = [('claude-code', ROOT)]
        kid.t = root.t + n
        kid.prompt('review')
    assert kid.bash('ls') is None
    assert root.state().turn.spawns == 3 and root.state().turn.warned == set()
    root.t = kid.t
    out = root.bash('ls')
    assert 'tree spawns at 75%' in out['hookSpecificOutput']['additionalContext']
    assert root.state().turn.warned == {'spawns'}


def test_a_first_event_that_fails_leaves_the_spawn_to_the_next(tmp_path, host, monkeypatch):
    root, kid = family(tmp_path, host)
    real = hook._prompt

    def fail(*args, **kwargs):
        raise ValueError('interrupted')
    monkeypatch.setattr(hook, '_prompt', fail)
    with pytest.raises(ValueError):
        kid.prompt('review')
    assert Links(root.store.dir).read('codex', CHILD) is None and root.state().turn.spawns == 0
    monkeypatch.setattr(hook, '_prompt', real)
    assert kid.bash('ls') is None
    assert root.state().turn.spawns == 1
    assert Links(root.store.dir).read('codex', CHILD) == Link(50, ('claude-code', ROOT), 'environ')
    assert kid.bash('ls') is None
    assert root.state().turn.spawns == 1


# --- the entry under stub harness processes ---------------------------------------------------

def stub(tmp_path, name):
    """An executable whose process is named `name` and runs its arguments as a child, as
    a harness runs its hooks: the hook finds it as its harness process."""
    directory = tmp_path / 'stubs'
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text('#!/bin/sh\n"$@"\nstatus=$?\nexit $status\n')
    path.chmod(0o755)
    return str(path)


def hook_calls(tmp_path, label, steps):
    """A script making the hook calls `steps` ((harness, event, payload) each) in order."""
    lines = ['#!/bin/sh', 'set -e']
    for n, (harness, event, payload) in enumerate(steps):
        data = tmp_path / f'{label}-{n}.json'
        data.write_text(json.dumps(payload))
        lines.append(f'/usr/bin/python3 -S {ENTRY} --harness {harness} {event} < {data}')
    script = tmp_path / f'{label}.sh'
    script.write_text('\n'.join(lines) + '\n')
    script.chmod(0o755)
    return str(script)


def session(tmp_path, harness, label, steps, tokens=None):
    """Run `steps` as the hook calls of one harness process, a stub named for the harness
    and started with `tokens` in its environment beside the hermetic test environment."""
    env = dict(make_env(tmp_path), **(tokens or {}))
    name = 'claude' if harness == 'claude-code' else 'codex'
    calls = [(harness, event, payload) for event, payload in steps]
    r = subprocess.run([stub(tmp_path, name), hook_calls(tmp_path, label, calls)], env=env,
                       capture_output=True, timeout=30)
    assert (r.returncode, r.stdout, r.stderr) == (0, b'', b''), r
    return r


def prompt_for(harness, session_id, text):
    maker = claude_prompt if harness == 'claude-code' else codex_prompt
    return dict(maker(text), session_id=session_id)


def call_for(harness, session_id, cmd):
    maker = claude_pre if harness == 'claude-code' else codex_pre
    return dict(maker('Bash', {'command': cmd}, 'c1'), session_id=session_id)


@pytest.mark.parametrize('parent,child', PAIRS)
def test_entry_links_a_child_whose_harness_was_started_with_the_parents_token(tmp_path, parent, child):
    store = Store(state_dir(make_env(tmp_path)))
    session(tmp_path, parent, 'parent', [('UserPromptSubmit', prompt_for(parent, ROOT, 'work'))])
    tokens = {'CLAUDE_CODE_SESSION_ID' if parent == 'claude-code' else 'CODEX_THREAD_ID': ROOT}
    session(tmp_path, child, 'child', [
        ('UserPromptSubmit', prompt_for(child, CHILD, 'budget: 99h\nreview')),
        ('PreToolUse', call_for(child, CHILD, 'ls')),
        ('PreToolUse', call_for(child, CHILD, 'ls')),
    ], tokens)
    assert store.read(child, CHILD) is None
    turn = store.read(parent, ROOT).turn
    assert (turn.calls, turn.spawns, turn.in_flight) == (0, 1, {})
    assert turn.limits.active_seconds == 57600
    found = Links(store.dir).read(child, CHILD)
    assert found.root == (parent, ROOT) and found.via == 'environ' and found.pid is not None


def test_entry_links_a_stripped_launch_through_the_process_tree(tmp_path):
    """One stub `claude` process makes the parent's prompt and then runs a stub `codex`
    with no token: the child's harness has the parent's process above it."""
    env = make_env(tmp_path)
    store = Store(state_dir(env))
    parent = hook_calls(tmp_path, 'parent', [('claude-code', 'UserPromptSubmit', prompt_for('claude-code', ROOT, 'work'))])
    child = hook_calls(tmp_path, 'child', [('codex', 'UserPromptSubmit', prompt_for('codex', CHILD, 'budget: 99h\nreview'))])
    launch = tmp_path / 'launch.sh'
    launch.write_text(f'#!/bin/sh\nset -e\n{parent}\n{stub(tmp_path, "codex")} {child}\n')
    launch.chmod(0o755)
    r = subprocess.run([stub(tmp_path, 'claude'), str(launch)], env=env, capture_output=True, timeout=30)
    assert (r.returncode, r.stdout, r.stderr) == (0, b'', b''), r
    assert store.read('codex', CHILD) is None
    assert store.read('claude-code', ROOT).turn.spawns == 1
    assert Links(store.dir).read('codex', CHILD).via == 'ancestry'


def test_entry_keeps_a_session_whose_token_names_no_live_root_its_own_root(tmp_path):
    store = Store(state_dir(make_env(tmp_path)))
    session(tmp_path, 'codex', 'alone', [('UserPromptSubmit', prompt_for('codex', CHILD, 'work'))],
            {'CLAUDE_CODE_SESSION_ID': ROOT})
    assert store.read('codex', CHILD).turn is not None
    found = Links(store.dir).read('codex', CHILD)
    assert found.root is None and found.via is None and found.pid is not None


# --- hq pause status -----------------------------------------------------------------------

def status(tmp_path, *args, **tokens):
    env = dict(make_env(tmp_path), **tokens)
    return subprocess.run([sys.executable, HQ, 'pause', 'status', *args], env=env, cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=20)


def test_status_for_a_linked_child_shows_its_roots_counts(tmp_path, host):
    root, kid = family(tmp_path, host, 'claude-code', 'codex')
    kid.prompt('review')
    root.t = kid.t
    root.bash('ls')
    by_env = status(tmp_path, CODEX_THREAD_ID=CHILD)
    assert by_env.returncode == 0, by_env.stderr
    assert 'root calls 1/2000 tree spawns 1/60' in by_env.stdout
    assert by_env.stdout.rstrip().endswith(f'linked:codex:{CHILD}->claude-code:{ROOT}')
    data = json.loads(status(tmp_path, '--session', CHILD, '--json').stdout)
    assert (data['harness'], data['root'], data['spawns']['used']) == ('claude-code', ROOT, 1)
    assert data['linked'] == {'harness': 'codex', 'session': CHILD, 'via': 'environ'}
    own = json.loads(status(tmp_path, '--session', ROOT, '--json').stdout)
    assert own['root'] == ROOT and 'linked' not in own


def test_status_for_a_child_of_an_ended_root_says_so(tmp_path, host):
    root, kid = family(tmp_path, host, 'claude-code', 'codex')
    kid.prompt('review')
    root.end()
    result = status(tmp_path, '--session', CHILD)
    assert result.returncode != 0
    assert f'linked to claude-code session {ROOT}, which has ended' in result.stderr
