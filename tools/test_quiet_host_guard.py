"""The quiet-host guard: a fresh Relay lookup before each competing start, failing open."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from quiet_host import guard, relay_socket, store
from quiet_host.testing import BASH_RESPONSE, HANDLE, U, V, World, denied, fire

TOOLS = Path(__file__).resolve().parent
FAR = 4_000_000_000_000
ROOT = 'claude-code:s1'


class Clock:
    def __init__(self):
        self.t = 1_800_000_000_000

    def __call__(self):
        return self.t

    def tick(self, ms=1000):
        self.t += ms


@pytest.fixture
def world(monkeypatch):
    w = World()
    w.relay.start()
    w.register(ROOT)
    clock = Clock()
    monkeypatch.setattr(guard, 'now_ms', clock)
    w.clock = clock
    yield w
    w.close()


def call(w, event, harness='claude-code', **payload):
    base = {'session_id': 's1', 'hook_event_name': event}
    base.update(payload)
    output, _ = fire(guard.main, w.env, harness, event, base)
    w.clock.tick()
    return output


def bash(w, command, tool_use_id='t1', **extra):
    return call(w, 'PreToolUse', tool_name='Bash', tool_input={'command': command}, tool_use_id=tool_use_id, **extra)


def record(w, key=ROOT):
    return store.read_binding(w.env, key)


def hold(w, *pairs):
    w.relay.obligations = list(pairs)


# relay_socket.lookup

def test_lookup_known_filters_expired(world):
    hold(world, (U, FAR), (V, 1000))
    result = relay_socket.lookup(ROOT, world.env, 2000)
    assert result.state == 'known'
    assert result.obligations == ((U, FAR),)
    assert world.relay.requests[-1] == {'reqId': world.relay.requests[-1]['reqId'], 'op': 'quiet-host.lookup',
                                        'agentId': ROOT}


@pytest.mark.parametrize('mode', ['absent', 'refused', 'silent', 'unknown-op', 'mismatch', 'oversize'])
def test_lookup_unknown_cases(world, mode):
    if mode in ('absent', 'refused'):
        world.relay.stop()
        if mode == 'refused':
            import socket
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(world.relay.path)
            s.close()   # the file stays; nothing listens
    else:
        world.relay.mode = mode
    hold(world, (U, FAR))
    started = time.monotonic()
    result = relay_socket.lookup(ROOT, world.env, 1000)
    assert time.monotonic() - started < 0.35
    assert result.state == 'unknown' and result.obligations == () and result.reason


def test_lookup_skips_pushes(world):
    world.relay.mode = 'push-first'
    hold(world, (U, FAR))
    assert relay_socket.lookup(ROOT, world.env, 1000).obligations == ((U, FAR),)


def test_registry_process(world):
    assert relay_socket.registry_process(ROOT, world.env) == HANDLE
    assert relay_socket.registry_process('codex:none', world.env) is None
    os.unlink(os.path.join(world.env['RELAY_STATE_DIR'], 'agents.json'))
    assert relay_socket.registry_process(ROOT, world.env) is None


def test_state_dir_resolution():
    assert relay_socket.state_dir({'RELAY_STATE_DIR': '/r', 'XDG_STATE_HOME': '/x', 'HOME': '/h'}) == '/r'
    assert relay_socket.state_dir({'XDG_STATE_HOME': '/x', 'HOME': '/h'}) == '/x/relay'
    assert relay_socket.state_dir({'HOME': '/h'}) == '/h/.local/state/relay'


# the guard

def test_guard_allows_when_socket_absent(world):
    world.relay.stop()
    assert bash(world, 'pytest') is None
    assert record(world).lastLookup == 'unknown'


def test_guard_allows_on_unknown_op_error(world):
    world.relay.mode = 'unknown-op'
    hold(world, (U, FAR))
    assert bash(world, 'pytest') is None


def test_guard_refuses_competing_under_hold(world):
    hold(world, (U, FAR))
    output = bash(world, 'pytest')
    assert denied(output)
    reason = output['hookSpecificOutput']['permissionDecisionReason']
    assert reason.startswith(f'A quiet-host hold ({U}) is active on this host until ')
    assert f'hq quiesce wait {U}' in reason
    rec = record(world)
    assert rec.requests[U]['refused'] is not None
    assert rec.inFlight == {}


def test_guard_admits_wait_under_hold(world):
    hold(world, (U, FAR))
    assert bash(world, f'hq quiesce wait {U}') is None
    assert record(world).inFlight == {}


def test_guard_refuses_wait_for_other_request(world):
    hold(world, (U, FAR))
    assert denied(bash(world, f'hq quiesce wait {V}'))


def test_claude_subagent_call_refused_under_root(world):
    assert bash(world, 'make', tool_use_id='sub-1', agent_id='a1') is None
    assert record(world).inFlight['sub-1']['agent'] == 'a1'
    hold(world, (U, FAR))
    assert denied(bash(world, 'pytest', tool_use_id='sub-2', agent_id='a1'))
    assert [r['agentId'] for r in world.relay.requests if r['op'] == 'quiet-host.lookup'] == [ROOT, ROOT]
    assert set(record(world).inFlight) == {'sub-1'}


def test_codex_worker_keyed_by_agent_id(world):
    world.register('codex:w1')
    hold(world, (U, FAR))
    out = call(world, 'PreToolUse', harness='codex', session_id='r1', agent_id='w1', tool_name='Bash',
               tool_input={'command': 'pytest'}, tool_use_id='c1')
    assert denied(out)
    assert world.relay.requests[0]['agentId'] == 'codex:w1'
    assert record(world, 'codex:w1').process == HANDLE


def test_guard_never_caches_positive(world):
    hold(world, (U, FAR))
    assert denied(bash(world, 'pytest'))
    hold(world)
    assert bash(world, 'pytest', tool_use_id='t2') is None
    assert len([r for r in world.relay.requests if r['op'] == 'quiet-host.lookup']) == 2


def refuse_then_close(w):
    hold(w, (U, FAR))
    assert denied(bash(w, 'pytest'))
    hold(w)


def completed(world, uid='t2', **extra):
    return call(world, 'PostToolUse', tool_name='Bash', tool_use_id=uid, tool_response=BASH_RESPONSE, **extra)


def test_discharge_then_prior_work_continuation(world):
    refuse_then_close(world)
    assert bash(world, 'pytest', tool_use_id='t2') is None
    completed(world)
    req = record(world).requests[U]
    assert req['discharged'] is not None and req['continued'] == 'prior-work'


def test_prompt_between_close_and_start(world):
    refuse_then_close(world)
    call(world, 'UserPromptSubmit', prompt='carry on')
    assert bash(world, 'pytest', tool_use_id='t2') is None
    completed(world)
    assert record(world).requests[U]['continued'] == 'after-prompt'


def test_continuation_latched_at_first_proof(world):
    refuse_then_close(world)
    bash(world, 'pytest', tool_use_id='t2')
    completed(world)
    for i in range(5):
        call(world, 'UserPromptSubmit', prompt=f'next {i}')
        bash(world, 'ls', tool_use_id=f'x{i}')
    assert record(world).requests[U]['continued'] == 'prior-work'


def test_unknown_prompt_latches_unknown(world):
    hold(world, (U, FAR))
    assert denied(bash(world, 'pytest'))
    world.relay.stop()
    call(world, 'UserPromptSubmit', prompt='hello')
    world.relay.start()
    hold(world)
    bash(world, 'pytest', tool_use_id='t2')
    completed(world)
    assert record(world).requests[U]['continued'] == 'unknown'


def test_hold_commands_after_close_not_admitted(world):
    refuse_then_close(world)
    for command in (f'hq quiesce wait {U}', f'relay quiet-host received {U}', f'hq quiesce status {U}'):
        assert bash(world, command) is None
    req = record(world).requests[U]
    assert req['discharged'] is not None and req['continued'] is None
    assert record(world).inFlight == {}


def test_refusal_records_every_obligation(world):
    hold(world, (V, FAR + 5), (U, FAR))
    output = bash(world, 'pytest')
    assert f'({U})' in output['hookSpecificOutput']['permissionDecisionReason']
    rec = record(world)
    assert rec.requests[U]['refused'] is not None and rec.requests[V]['refused'] is not None


def test_lookup_state_recorded(world):
    world.relay.stop()
    bash(world, 'pytest')
    assert record(world).lastLookup == 'unknown'
    world.relay.start()
    bash(world, 'pytest', tool_use_id='t2')
    assert record(world).lastLookup == 'known'


def test_background_wait_sets_stop_with_wait(world):
    hold(world, (U, FAR))
    bash(world, f'hq quiesce wait {U}')
    call(world, 'Stop')
    assert record(world).stopWithWait is True
    call(world, 'UserPromptSubmit', prompt='hi')
    call(world, 'Stop')
    assert record(world).stopWithWait is False


def test_denied_by_other_hook_clears_on_stop(world):
    bash(world, 'pytest', tool_use_id='r1')
    bash(world, 'make', tool_use_id='s1', agent_id='a1')
    assert set(record(world).inFlight) == {'r1', 's1'}
    call(world, 'SubagentStop', agent_id='a1', agent_type='general')
    assert set(record(world).inFlight) == {'r1'}
    call(world, 'Stop')
    assert record(world).inFlight == {}
    bash(world, 'pytest', tool_use_id='r2')
    call(world, 'UserPromptSubmit', prompt='next')
    assert record(world).inFlight == {}


def test_post_tool_use_clears_call(world):
    bash(world, 'pytest', tool_use_id='r1')
    call(world, 'PostToolUse', tool_name='Bash', tool_use_id='r1')
    assert record(world).inFlight == {}
    bash(world, 'pytest', tool_use_id='r2')
    call(world, 'PostToolUseFailure', tool_name='Bash', tool_use_id='r2')
    assert record(world).inFlight == {}


def test_attempt_recorded_before_lookup(world):
    seen = []
    world.relay.on_answer = lambda request: seen.append(dict(store.read_binding(world.env, ROOT).inFlight))
    bash(world, 'pytest', tool_use_id='r1')
    assert 'r1' in seen[-1]


def test_new_incarnation_resets_record(world):
    hold(world, (U, FAR))
    assert denied(bash(world, 'pytest'))
    world.register(ROOT, dict(HANDLE, pid=5555))
    hold(world)
    call(world, 'SessionStart', source='resume')
    rec = record(world)
    assert rec.process['pid'] == 5555
    assert rec.requests == {}


def test_registry_reread_without_session_start(world):
    """A SessionStart that raced Relay's registry hook stored the old handle; the next
    event rebinds to the row Relay now holds."""
    bash(world, 'ls')
    assert record(world).process['pid'] == HANDLE['pid']
    world.register(ROOT, dict(HANDLE, pid=5555))
    bash(world, 'ls')
    assert record(world).process['pid'] == 5555


def test_prompt_never_blocked(world):
    hold(world, (U, FAR))
    out = call(world, 'UserPromptSubmit', prompt='do the thing')
    assert out['hookSpecificOutput']['hookEventName'] == 'UserPromptSubmit'
    assert U in out['hookSpecificOutput']['additionalContext']
    assert 'decision' not in out and not denied(out)


def test_session_start_notice(world):
    hold(world, (U, FAR))
    out = call(world, 'SessionStart', source='startup')
    assert out['hookSpecificOutput']['hookEventName'] == 'SessionStart'
    assert U in out['hookSpecificOutput']['additionalContext']
    assert U in record(world).requests


def test_session_start_payload_read_directly(world, monkeypatch):
    from turn_pause import adapters

    def boom(*args, **kwargs):
        raise AssertionError('normalize must not be called')

    monkeypatch.setattr(adapters, 'normalize', boom)
    assert call(world, 'SessionStart', source='startup') is None
    assert record(world).process == HANDLE


def test_guard_crash_allows(world, monkeypatch):
    hold(world, (U, FAR))

    def boom(*args, **kwargs):
        raise RuntimeError('broken')

    monkeypatch.setattr(guard, 'handle', boom)
    output, err = fire(guard.main, world.env, 'claude-code', 'PreToolUse',
                       {'session_id': 's1', 'tool_name': 'Bash', 'tool_input': {'command': 'x'}})
    assert output is None and 'broken' in err and err.count('\n') == 1


def test_guard_bad_payload_allows(world):
    import io
    out, err = io.StringIO(), io.StringIO()
    assert guard.main(['--harness', 'claude-code', 'PreToolUse'], io.BytesIO(b'{not json'), out, err, world.env) == 0
    assert out.getvalue() == '' and err.getvalue()


def launcher_env(w):
    return {'PATH': os.defpath, 'HOME': w.env['HOME'], 'XDG_STATE_HOME': w.env['XDG_STATE_HOME'],
            'RELAY_STATE_DIR': w.env['RELAY_STATE_DIR']}


def test_launcher_refuses_under_hold(world):
    hold(world, (U, FAR))
    payload = b'{"session_id":"s1","tool_name":"Bash","tool_input":{"command":"pytest"},"tool_use_id":"t"}'
    out = subprocess.run([str(TOOLS / 'quiet-host-guard'), '--harness', 'claude-code', 'PreToolUse'],
                         input=payload, capture_output=True, env=launcher_env(world))
    assert out.returncode == 0 and b'"deny"' in out.stdout


def test_launcher_import_failure_allows(world, tmp_path):
    fake = tmp_path / 'tools'
    fake.mkdir()
    (fake / 'quiet-host-guard').write_text((TOOLS / 'quiet-host-guard').read_text())
    (fake / 'quiet_host').mkdir()
    (fake / 'quiet_host' / '__init__.py').write_text('raise ImportError("half installed")\n')
    out = subprocess.run([sys.executable, '-S', str(fake / 'quiet-host-guard'), '--harness', 'claude-code',
                          'PreToolUse'], input=b'{}', capture_output=True, env=launcher_env(world))
    assert out.returncode == 0 and out.stdout == b'' and b'half installed' in out.stderr


def test_guard_import_set(world):
    out = subprocess.run([sys.executable, '-S', '-X', 'importtime', str(TOOLS / 'quiet-host-guard'),
                          '--harness', 'claude-code', 'PreToolUse'],
                         input=b'{"session_id":"s1","tool_name":"Read","tool_input":{},"tool_use_id":"t"}',
                         capture_output=True, env=launcher_env(world))
    assert out.returncode == 0
    imported = {line.split('|')[-1].strip() for line in out.stderr.decode().splitlines() if 'import time:' in line}
    forbidden = {'json', 'subprocess', 'tomllib', 'dataclasses', 'hashlib', 'turn_pause.hook', 'turn_pause.engine',
                 'turn_pause.state', 'quiet_host.verifier', 'quiet_host.coverage', 'quiet_host.process', 'typing'}
    assert not imported & forbidden, imported & forbidden


def test_store_bounds(world):
    for i in range(store.BINDING_LIMIT):
        assert store.update(world.env, f'codex:k{i}', lambda b: None, guard.now_ms()) is not None
    assert store.update(world.env, ROOT, lambda b: None, guard.now_ms()) is None
    hold(world, (U, FAR))
    assert denied(bash(world, 'pytest'))   # the store is full: the guard still refuses


def test_store_in_flight_overflow(world):
    for i in range(store.IN_FLIGHT_LIMIT + 1):
        bash(world, 'pytest', tool_use_id=f'c{i}')
    rec = record(world)
    assert len(rec.inFlight) == store.IN_FLIGHT_LIMIT and rec.overflow is True
    for name in list(rec.inFlight):
        call(world, 'PostToolUse', tool_name='Bash', tool_use_id=name)
    assert record(world).overflow is False


def test_store_prunes_idle_records(world):
    store.update(world.env, 'codex:old', lambda b: None, guard.now_ms())
    path = store.binding_path(world.env, 'codex:old')
    old = time.time() - 8 * 86400
    os.utime(path, (old, old))
    store.update(world.env, ROOT, lambda b: None, guard.now_ms())
    assert not os.path.exists(path)


def test_binding_keys():
    assert store.binding_key('claude-code', {'session_id': 's', 'agent_id': 'a'}) == 'claude-code:s'
    assert store.binding_key('codex', {'session_id': 's', 'agent_id': 'w'}) == 'codex:w'
    assert store.binding_key('codex', {'session_id': 's'}) == 'codex:s'
    with pytest.raises(ValueError):
        store.binding_key('pi', {'session_id': 's'})


def test_no_tasks_invocation(world, tmp_path):
    stub = tmp_path / 'bin'
    stub.mkdir()
    marker = tmp_path / 'ran'
    (stub / 'tasks').write_text(f'#!/bin/sh\ntouch {marker}\nexit 1\n')
    (stub / 'tasks').chmod(0o755)
    env = dict(launcher_env(world), PATH=f'{stub}:{os.defpath}')
    hold(world, (U, FAR))
    for event, payload in (('SessionStart', {}), ('UserPromptSubmit', {'prompt': 'x'}),
                           ('PreToolUse', {'tool_name': 'Bash', 'tool_input': {'command': 'pytest'}}),
                           ('PostToolUse', {'tool_use_id': 't'}), ('Stop', {}), ('SubagentStop', {'agent_id': 'a'})):
        body = dict({'session_id': 's1', 'hook_event_name': event, 'tool_use_id': 't'}, **payload)
        import json
        subprocess.run([str(TOOLS / 'quiet-host-guard'), '--harness', 'claude-code', event],
                       input=json.dumps(body).encode(), capture_output=True, env=env, check=True)
    assert not marker.exists()


# the Stop backstop (ruling 7): coded but off unless qualification enables it

BACKSTOP = '''[claude-code]
version = "2.1.0"
mode = "interactive"
configuration = "c"
covered = true
gaps = []
stop_backstop = {on}
resident = []
'''


@pytest.fixture
def backstop(world, tmp_path, monkeypatch):
    from quiet_host.testing import FakeProc
    path = tmp_path / 'coverage.toml'
    path.write_text(BACKSTOP.format(on='true'))
    monkeypatch.setattr(guard, 'COVERAGE_PATH', str(path))
    fake = FakeProc(str(tmp_path / 'proc'))
    fake.add(HANDLE['pid'], 1, ['claude'], start=HANDLE['start'])
    monkeypatch.setattr(guard, 'PROC', fake.root)
    world.coverage, world.proc = path, fake
    hold(world, (U, FAR))
    assert denied(bash(world, 'pytest'))
    return world


def test_stop_backstop_blocks_when_enabled(backstop):
    out = call(backstop, 'Stop', stop_hook_active=False)
    assert out['decision'] == 'block' and f'hq quiesce wait {U}' in out['reason']


def test_stop_backstop_off_by_default(backstop):
    backstop.coverage.write_text(BACKSTOP.format(on='false'))
    assert call(backstop, 'Stop', stop_hook_active=False) is None


def test_stop_backstop_never_blocks_a_retry(backstop):
    assert call(backstop, 'Stop', stop_hook_active=True) is None


def test_stop_backstop_lets_a_waiting_session_stop(backstop):
    backstop.proc.add(4300, HANDLE['pid'], ['node', 'relay.js', 'quiet-host', 'wait', U])
    assert call(backstop, 'Stop', stop_hook_active=False) is None


def test_stop_backstop_after_release(backstop):
    hold(backstop)
    assert call(backstop, 'Stop', stop_hook_active=False) is None


def test_stop_backstop_missing_coverage_allows(backstop, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, 'COVERAGE_PATH', str(tmp_path / 'absent.toml'))
    out, err = fire(guard.main, backstop.env, 'claude-code', 'Stop', {'session_id': 's1', 'stop_hook_active': False})
    assert out is None and 'absent.toml' in err


def test_contended_store_fails_open_without_waiting_for_release(world):
    import fcntl
    import threading

    hold(world, (U, FAR))
    store.update(world.env, ROOT, lambda b: None, world.clock.t)
    lock = Path(store.binding_path(world.env, ROOT)).with_name('.lock')
    with lock.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        rescue = threading.Timer(1, fcntl.flock, (handle, fcntl.LOCK_UN))
        rescue.start()
        try:
            start = time.monotonic()
            assert bash(world, 'pytest') is None
            assert time.monotonic() - start < 0.5
        finally:
            rescue.cancel()
            rescue.join()
    assert denied(bash(world, 'pytest'))


def test_large_write_checks_known_binding_without_parsing_tool_input(world):
    hold(world, (U, FAR))
    data = {'tool_name': 'Write', 'tool_use_id': 'big', 'tool_input': {'content': 'x' * guard.PAYLOAD_LIMIT}}
    assert denied(call(world, 'PreToolUse', **data))
    assert record(world).requests[U]['refused'] is not None
    hold(world)
    assert call(world, 'PreToolUse', **data) is None
    hold(world, (U, FAR))
    assert call(world, 'PreToolUse', session_id='', **data) is None


def test_large_write_real_key_order_does_not_leave_stale_in_flight(world):
    # Real Claude Code / Codex payloads put tool_use_id after tool_input.
    payload = {'session_id': 's1', 'tool_name': 'Write',
               'tool_input': {'content': 'x' * guard.PAYLOAD_LIMIT}, 'tool_use_id': 'big-after'}
    out, err = fire(guard.main, world.env, 'claude-code', 'PreToolUse', payload)
    assert out is None and err == ''
    out, err = fire(guard.main, world.env, 'claude-code', 'PostToolUse',
                    dict(payload, hook_event_name='PostToolUse', tool_response={'type': 'create'}))
    assert out is None
    assert record(world).inFlight == {}


def test_refresh_settles_when_turn_pause_withholds_continued(world):
    refuse_then_close(world)
    assert bash(world, 'make', 'retry') is None
    world.relay.continued = None
    world.relay.withheld = 'turn-pause pause (limit) on the session root'
    completed(world, 'retry')
    entry = record(world).requests[U]
    assert entry['continued'] == 'prior-work'
    assert entry['pendingRevision'] is None
    world.relay.requests.clear()
    bash(world, 'next', 'next')
    assert [r['op'] for r in world.relay.requests] == ['quiet-host.lookup']


def test_pending_approval_is_not_continuation(world):
    refuse_then_close(world)
    assert bash(world, 'make', 'retry') is None
    assert record(world).requests[U]['continued'] is None
    world.relay.continued = 'prior-work'
    completed(world, 'retry')
    entry = record(world).requests[U]
    assert entry['continued'] == 'prior-work' and entry['pendingRevision'] is None
    world.relay.requests.clear()
    bash(world, 'next', 'next')
    assert [r['op'] for r in world.relay.requests] == ['quiet-host.lookup']


@pytest.mark.parametrize('mode,expected', [('answer', 'after-prompt'), ('unknown-op', 'unknown')])
def test_prompt_during_child_call(world, mode, expected):
    refuse_then_close(world)
    bash(world, 'make', 'child', agent_id='a')
    completed(world, 'child', agent_id='b')
    assert 'child' in record(world).inFlight
    world.relay.mode = mode
    call(world, 'UserPromptSubmit', prompt='continue')
    world.relay.mode = 'answer'
    completed(world, 'child', agent_id='a')
    assert record(world).requests[U]['continued'] == expected


@pytest.mark.parametrize('bad', [
    {}, {'tool_response': None}, {'tool_response': ''}, {'tool_response': dict(BASH_RESPONSE, interrupted=True)},
    {'tool_response': dict(BASH_RESPONSE, stdout=1)}, {'tool_response': dict(BASH_RESPONSE, backgroundTaskId='b')},
    *[{'tool_response': BASH_RESPONSE, key: True} for key in
      ('error', 'denial_reason', 'permission_denial', 'permissionDecision', 'is_error', 'isError',
       'denied', 'synthetic', 'interrupted', 'cancelled', 'canceled')]])
def test_ambiguous_completion_not_proof(world, bad):
    refuse_then_close(world)
    bash(world, 'make', 'a')
    call(world, 'PostToolUse', tool_name='Bash', tool_use_id='a', **bad)
    assert record(world).requests[U]['continued'] is None


@pytest.mark.parametrize('case', ['failure', 'rebind', 'duplicate', 'wrong-tool', 'unknown', 'intervening-prompt'])
def test_unmatched_proof(world, case):
    refuse_then_close(world)
    if case == 'unknown':
        world.relay.mode = 'unknown-op'
    bash(world, 'make', 'a')
    world.relay.mode = 'answer'
    if case == 'duplicate':
        bash(world, 'make', 'a')
    if case == 'rebind':
        world.register(ROOT, dict(HANDLE, start='33'))
    if case == 'intervening-prompt':
        call(world, 'UserPromptSubmit', prompt='next')
    call(world, 'PostToolUseFailure' if case == 'failure' else 'PostToolUse',
         tool_name='Read' if case == 'wrong-tool' else 'Bash', tool_use_id='a', tool_response=BASH_RESPONSE)
    assert record(world).requests.get(U, {}).get('continued') is None


def test_codex_string_shape_is_not_enabled(world):
    assert guard._response_shape('codex', 'Bash', '') == 'codex-string'
    world.register('codex:s1')
    hold(world, (U, FAR))
    assert denied(bash(world, 'make', 'a', harness='codex'))
    hold(world)
    bash(world, 'make', 'b', harness='codex')
    call(world, 'PostToolUse', harness='codex', tool_name='Bash', tool_use_id='b', tool_response='')
    assert record(world, 'codex:s1').requests[U]['continued'] is None


def test_no_check_after_hung_lookup(world):
    refuse_then_close(world)
    world.relay.mode = 'silent'
    world.relay.requests.clear()
    bash(world, 'make')
    assert [r['op'] for r in world.relay.requests] == ['quiet-host.lookup']


@pytest.mark.parametrize('mode', ['unavailable', 'stale', 'wrong', 'race', 'registry', 'missing', 'pruned'])
@pytest.mark.parametrize('phase', ['status', 'check'])
def test_refresh_outcomes(world, phase, mode):
    hold(world, (U, FAR))
    call(world, 'SessionStart')
    first = record(world).requests[U]['observationRevision']
    assert first > 0
    setattr(world.relay, phase + '_mode', mode)
    assert denied(bash(world, 'make'))
    entry = record(world).requests[U]
    if phase == 'status' and mode in ('stale', 'unavailable'):
        assert entry['observationRevision'] > first and entry['pendingRevision'] is None
        return
    terminal = mode in ('missing', 'pruned')
    assert bool(entry['terminalReason']) == terminal
    assert (entry['pendingRevision'] is None) == terminal
    assert entry['observationRevision'] == first
    setattr(world.relay, phase + '_mode', 'ok')
    world.relay.requests.clear()
    assert denied(bash(world, 'again'))
    assert len(world.relay.requests) == (1 if terminal else 3)
    assert record(world).requests[U]['pendingRevision'] is None


@pytest.mark.parametrize('event', ['Stop', 'PostToolUse'])
def test_first_close_refresh_without_refusal(world, event):
    hold(world, (U, FAR), (V, FAR))
    call(world, 'SessionStart')
    hold(world)
    world.relay.ended = event == 'Stop'
    call(world, event)
    assert all(world.relay.observations[i]['discharged'] for i in (U, V))
    world.relay.requests.clear()
    call(world, 'Stop')
    assert not [r for r in world.relay.requests if r['op'] == 'quiet-host.check']


def test_legacy_binding_defaults(world):
    old = {'seen': 1, 'refused': 2, 'discharged': None, 'continued': None,
           'unknownPrompt': False, 'promptAfter': False}
    binding = store.Binding.from_json({'schema': 1, 'requests': {U: old}, 'inFlight': {'a': {'tool': 'Bash'}}})
    assert binding.requests[U]['pendingRevision'] is None and binding.inFlight['a']['resumeFor'] == {}
    assert store.Binding.from_json(binding.to_json()).to_json() == binding.to_json()


@pytest.mark.parametrize('action', ['newer', 'evict', 'rebind'])
def test_ack_does_not_overwrite_concurrent_changes(world, action):
    hold(world, (U, FAR))

    def change(request):
        if request['op'] != 'quiet-host.check':
            return

        def modify(binding):
            if action == 'newer':
                binding.requests[U]['pendingRevision'] = 900
            elif action == 'rebind':
                binding.rebind(dict(HANDLE, start='77'))
            else:
                del binding.requests[U]
        store.update(world.env, ROOT, modify, world.clock.t)

    world.relay.on_answer = change
    assert denied(bash(world, 'make'))
    if action == 'newer':
        assert record(world).requests[U]['pendingRevision'] == 900
    else:
        assert U not in record(world).requests


def test_shared_budget_leaves_overlap_due(world, monkeypatch):
    hold(world, (U, FAR), (V, FAR))
    monkeypatch.setattr(guard, 'REFRESH_TIMEOUT_S', 0)
    assert denied(bash(world, 'make'))
    assert len(world.relay.requests) == 1
    assert all(record(world).requests[i]['pendingRevision'] for i in (U, V))


def test_prompt_after_stop_refreshes_changed_end_evidence(world):
    refuse_then_close(world)
    world.relay.ended = True
    call(world, 'Stop')
    assert world.relay.observations[U]['ended']
    world.relay.ended = False
    call(world, 'UserPromptSubmit', prompt='next')
    assert not world.relay.observations[U]['ended']


def test_old_waiting_row_is_updated_once(world):
    hold(world, (U, FAR))
    call(world, 'SessionStart')
    world.relay.status_mode = 'missing'
    call(world, 'SessionStart')
    hold(world)
    call(world, 'SessionStart')
    hold(world, (U, FAR))
    world.relay.status_mode = 'ok'
    assert denied(bash(world, 'again'))
    assert record(world).requests[U]['terminalReason'] is None
    assert record(world).requests[U]['pendingRevision'] is None


def test_refresh_error_preserves_denial(world, monkeypatch):
    def broken(*args):
        raise OSError('unexpected error')

    monkeypatch.setattr(relay_socket, 'check', broken)
    hold(world, (U, FAR))
    assert denied(bash(world, 'make'))
    assert record(world).requests[U]['pendingRevision'] is not None


def test_unconfirmed_overlap_gets_next_turn(world, monkeypatch):
    hold(world, (U, FAR), (V, FAR))
    clock = [1.0]
    check = relay_socket.check

    def expensive(*args):
        reply = check(*args)
        clock[0] += 2
        return reply

    monkeypatch.setattr(relay_socket, 'check', expensive)
    monkeypatch.setattr(guard.time, 'monotonic', lambda: clock[0])
    call(world, 'SessionStart')
    call(world, 'SessionStart')
    assert set(world.relay.observations) == {U, V}
