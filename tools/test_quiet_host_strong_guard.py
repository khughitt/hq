"""The guard under a strong fence: covered writes refused before Relay is asked, closeout
admitted, entrants registered, fail-closed while a fence file exists (plan Task 3)."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from quiet_host import closeout, fence, guard, store, text
from quiet_host.strong import guard as strong_guard
from quiet_host.testing import HANDLE, U, V, World, denied, fire

TOOLS = Path(__file__).resolve().parent
FAR = 4_000_000_000_000
ROOT = 'claude-code:s1'
TASK = 'hq-aaaaaa'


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


def pre(w, tool, tool_use_id='t1', **tool_input):
    return call(w, 'PreToolUse', tool_name=tool, tool_input=tool_input, tool_use_id=tool_use_id)


def bash(w, command, tool_use_id='t1', **extra):
    return call(w, 'PreToolUse', tool_name='Bash', tool_input={'command': command}, tool_use_id=tool_use_id, **extra)


def record(w, key=ROOT):
    return store.read_binding(w.env, key)


def entry(w, request_id=U, key=ROOT):
    return record(w, key).strong[request_id]


def verified(w, request_id=U, claims=(TASK,), accepted=True, age_ms=0, sealed=False, key=ROOT):
    """The state `hq quiesce verify` leaves (Task 4) for this binding."""
    def apply(r):
        if r.process is None:
            r.process = dict(HANDLE)   # the incarnation the guard binds from the registry
        e = r.strong_entry(request_id, w.clock.t)
        e.update(claims=list(claims), current=list(claims), accepted=accepted,
                 park={'disposition': None, 'handoff': False, 'missing': 'x', 'refs': [],
                       'collectedAt': w.clock.t - age_ms},
                 sealedAt=w.clock.t if sealed else None)
    store.update(w.env, key, apply, w.clock.t)


def reason(output) -> str:
    return output['hookSpecificOutput']['permissionDecisionReason']


def test_no_fence_quiet_guard_unchanged(world):
    # Representative quiet cases with no fence and with only a closed fence; the full quiet
    # table is tools/test_quiet_host_guard.py, run unchanged in this task's gate.
    world.install_fence(V)
    fence.close(world.env, V, 2, world.clock.t)
    assert bash(world, 'pytest -q') is None
    world.relay.obligations = [(U, FAR)]
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))
    assert reason(bash(world, 'pytest -q', tool_use_id='t3')) == text.refusal('claude-code', U, FAR)
    assert bash(world, f'hq quiesce wait {U}', tool_use_id='t4') is None
    notice = call(world, 'UserPromptSubmit', prompt='hello')
    assert notice['hookSpecificOutput']['additionalContext'] == text.notice('claude-code', [U], FAR)
    assert record(world).strong == {}


def test_covered_write_refused_without_relay(world):
    world.relay.stop()
    world.install_fence()
    output = bash(world, 'pytest -q')
    assert denied(output) and 'This call was not run' in reason(output)
    assert entry(world)['refused'] is not None and record(world).inFlight == {}


def test_pending_fence_refuses(world):
    world.install_fence(state='pending')
    assert denied(bash(world, 'pytest -q'))
    assert denied(pre(world, 'Write', file_path='x'))


def test_hold_and_control_calls_admitted(world):
    world.install_fence()
    for n, command in enumerate((f'relay broadcast read {U}', f'hq quiesce verify {U}', f'hq quiesce status {U}',
                                 f'relay broadcast received {U} --revision 1', 'relay broadcast lookup')):
        assert bash(world, command, tool_use_id=f't{n}') is None, command
    assert pre(world, 'TaskOutput', tool_use_id='tx') is None


def test_closeout_write_needs_recorded_claim(world):
    world.install_fence()
    park = f"tasks park {TASK} 'rerun the import check hold:{U}'"
    assert denied(bash(world, park))
    verified(world, claims=())
    assert denied(bash(world, park, tool_use_id='t2'))
    verified(world)
    assert bash(world, park, tool_use_id='t3') is None
    assert bash(world, f"tasks note {TASK} 'left at step 3'", tool_use_id='t4') is None


ALLOWED = (f"tasks note {TASK} 'left at step 3'",
           f"tasks attach {TASK} out.txt --name out.txt --caption 'the run'",
           f"tasks attach {TASK} a.txt b.txt --name=x.txt",
           f"tasks park {TASK} 'rerun hold:{U}' --waiting-on agent --reason session",
           f"tasks park {TASK} 'rerun hold:{U}' --reason=quiet")
EXTRA_OPTIONS = (f"tasks note {TASK} 'x' --stdin",
                 f"tasks note {TASK} 'x' -C /elsewhere",
                 f"tasks note {TASK} 'x' --expect-task-revision abc",
                 f"tasks note {TASK} 'x' --name y",
                 f"tasks note {TASK}",
                 f"tasks note {TASK} 'x' 'y'",
                 f"tasks attach {TASK} out.txt --clipboard",
                 f"tasks attach {TASK} out.txt --multipart",
                 f"tasks attach {TASK} out.txt --name",
                 f"tasks attach {TASK}",
                 f"tasks park {TASK} 'rerun hold:{U}' --pin repo@abc",
                 f"tasks park {TASK} 'rerun hold:{U}' --decision-text x --decision-kind question",
                 f"tasks park {TASK} 'rerun hold:{U}' --caption c",
                 f"tasks park {TASK} --reason quiet",
                 f"tasks park {TASK} 'rerun hold:{U}' --")


def test_closeout_forms_admit_only_their_own_options(world):
    world.install_fence()
    verified(world)
    for n, command in enumerate(ALLOWED):
        assert bash(world, command, tool_use_id=f'a{n}') is None, command
    for n, command in enumerate(EXTRA_OPTIONS):
        assert denied(bash(world, command, tool_use_id=f'r{n}')), command


def test_closeout_write_needs_acceptance(world):
    world.install_fence()
    verified(world, accepted=False)
    output = bash(world, f"tasks park {TASK} 'rerun it hold:{U}'")
    assert denied(output) and 'relay broadcast accept' in reason(output)
    assert denied(bash(world, f"tasks note {TASK} x", tool_use_id='t2'))
    assert bash(world, f'tasks show {TASK}', tool_use_id='t3') is None
    assert pre(world, 'Read', tool_use_id='t4', file_path='x') is None


def test_closeout_write_refused_for_a_task_no_longer_current(world):
    world.install_fence()
    verified(world)

    def moved(r):
        r.strong[U]['current'] = []
    store.update(world.env, ROOT, moved, world.clock.t)
    assert denied(bash(world, f"tasks note {TASK} x"))


def test_closeout_write_refused_when_verification_is_stale(world):
    world.install_fence()
    verified(world, age_ms=121_000)
    output = bash(world, f"tasks note {TASK} x")
    assert denied(output) and f'hq quiesce verify {U}' in reason(output)


def test_sealed_binding_refuses_closeout(world):
    world.install_fence()
    verified(world, sealed=True)
    output = bash(world, f"tasks park {TASK} 'x hold:{U}'")
    assert denied(output) and 'parked' in reason(output)
    assert denied(bash(world, f'tasks show {TASK}', tool_use_id='t2'))
    assert bash(world, f'relay broadcast check {U} --revision 1', tool_use_id='t3') is None


def test_exempt_member_admitted_only_with_matching_process(world):
    exemption = {'member': {'agentId': ROOT, 'process': HANDLE}, 'reason': 'runs it', 'releaser': False}
    world.install_fence(exemption=exemption)
    assert bash(world, 'pytest -q') is None
    world.register(ROOT, {**HANDLE, 'pid': 9})
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))


def test_entrant_registered_once_and_failure_keeps_refusing(world):
    world.install_fence()
    assert denied(bash(world, 'pytest -q'))
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))
    enters = [r for r in world.relay.requests if r.get('op') == 'broadcast.enter']
    assert len(enters) == 1
    assert enters[0]['actor'] == {'agentId': ROOT, 'process': HANDLE}
    assert (enters[0]['id'], enters[0]['revision'], enters[0]['scope']) == (U, 1, 'records')
    assert entry(world)['entered'] is True
    other = 'claude-code:s2'
    world.register(other, {**HANDLE, 'pid': 77})
    world.relay.enter_mode = 'silent'
    output = call(world, 'PreToolUse', tool_name='Bash', tool_input={'command': 'ls'}, tool_use_id='t3',
                  session_id='s2')
    assert denied(output) and entry(world, key=other)['entered'] is None


def test_no_enter_on_pending_fence(world):
    world.install_fence(state='pending')
    assert denied(bash(world, 'pytest -q'))
    assert not [r for r in world.relay.requests if r.get('op') == 'broadcast.enter']


def test_claude_subagent_and_goal_turn_calls_refused(world):
    world.install_fence()
    output = call(world, 'PreToolUse', tool_name='Bash', tool_input={'command': 'ls'}, tool_use_id='c1',
                  agent_id='child-1')
    assert denied(output)
    assert denied(call(world, 'PreToolUse', harness='codex', tool_name='Bash', tool_input={'command': 'ls'},
                       tool_use_id='c2', session_id='g1'))


def test_unreadable_fence_refuses_all_but_hold_calls(world):
    os.makedirs(fence.fences_dir(world.env))
    with open(os.path.join(fence.fences_dir(world.env), f'{U}.json'), 'w') as f:
        f.write('{"id": ')
    output = bash(world, f"tasks show {TASK}")
    assert denied(output) and reason(output) == text.FENCE_UNREADABLE
    assert bash(world, f'hq quiesce status {U}', tool_use_id='t2') is None


def test_guard_crash_with_fence_file_denies(world, monkeypatch):
    world.install_fence()

    def broken(*args, **kwargs):
        raise RuntimeError('boom')
    monkeypatch.setattr(closeout, 'judge', broken)
    output = bash(world, 'ls')
    assert denied(output) and reason(output) == text.FENCE_UNREADABLE
    fence.close(world.env, U, 2, world.clock.t)
    monkeypatch.setattr(guard, 'handle', broken)
    assert bash(world, 'ls', tool_use_id='t2') is None


def test_guard_crash_with_only_a_closed_fence_allows(world, monkeypatch):
    world.install_fence()
    fence.close(world.env, U, 2, world.clock.t)

    def broken(*args, **kwargs):
        raise RuntimeError('boom')
    monkeypatch.setattr(guard, 'handle', broken)
    assert bash(world, 'ls') is None


def test_oversized_payload_denies_only_with_fence_file(world):
    world.install_fence()
    out, err = io.StringIO(), io.StringIO()
    guard.main(['--harness', 'claude-code', 'PreToolUse'], io.BytesIO(b'x' * (guard.PAYLOAD_LIMIT + 1)), out, err,
               world.env)
    assert denied(json.loads(out.getvalue()))
    fence.close(world.env, U, 2, world.clock.t)
    out = io.StringIO()
    guard.main(['--harness', 'claude-code', 'PreToolUse'], io.BytesIO(b'x' * (guard.PAYLOAD_LIMIT + 1)), out, err,
               world.env)
    assert out.getvalue() == ''


def test_launcher_load_failure_denies_only_with_fence_file(world, tmp_path):
    broken = tmp_path / 'tools'
    broken.mkdir()
    launcher = broken / 'quiet-host-guard'
    launcher.write_text((TOOLS / 'quiet-host-guard').read_text())   # no quiet_host package beside it
    launcher.chmod(0o755)
    env = {'PATH': os.defpath, 'HOME': world.env['HOME'], 'XDG_STATE_HOME': world.env['XDG_STATE_HOME']}

    def run(event):
        return subprocess.run([sys.executable, '-S', str(launcher), '--harness', 'claude-code', event],
                              input='{}', capture_output=True, text=True, env=env)
    assert run('PreToolUse').stdout == ''
    world.install_fence()
    out = run('PreToolUse')
    assert out.returncode == 0 and denied(json.loads(out.stdout))
    assert reason(json.loads(out.stdout)) == text.FENCE_UNREADABLE
    assert run('UserPromptSubmit').stdout == ''


def test_quiet_hold_blocks_reads_notes_and_attachments_but_not_parks(world):
    world.install_fence()
    verified(world)
    world.relay.obligations = [(V, FAR)]
    assert bash(world, f"tasks park {TASK} 'rerun it hold:{U}'") is None
    for n, command in enumerate((f'tasks show {TASK}', f"tasks note {TASK} x", f"tasks attach {TASK} f")):
        output = bash(world, command, tool_use_id=f't{n}')
        assert denied(output) and 'in the park' in reason(output), command
    output = pre(world, 'Read', tool_use_id='tr', file_path='x')
    assert denied(output)
    assert record(world).requests[V]['refused'] is not None


def test_quiet_hold_does_not_block_strong_hold_calls(world):
    world.install_fence()
    world.relay.obligations = [(V, FAR)]
    assert bash(world, f'relay broadcast received {U} --revision 1') is None
    assert bash(world, f'hq quiesce verify {U}', tool_use_id='t2') is None
    assert denied(bash(world, f'relay quiet-host received {U}', tool_use_id='t3'))


def test_quiet_release_leaves_strong_fence(world):
    world.install_fence()
    world.relay.obligations = [(V, FAR)]
    assert denied(bash(world, 'pytest -q'))
    world.relay.obligations = []
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))


def test_quiet_bookkeeping_continues_under_strong_fence(world):
    world.install_fence()
    world.relay.obligations = [(V, FAR)]
    assert denied(bash(world, 'pytest -q'))
    world.relay.obligations = []
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))
    quiet = record(world).requests[V]
    assert quiet['refused'] is not None and quiet['discharged'] is not None and quiet['continued'] is None


def test_verify_hold_call_sets_verify_at(world):
    world.install_fence()
    assert bash(world, f'hq quiesce verify {U}') is None
    assert entry(world)['verifyAt'] is not None
    assert bash(world, f'hq quiesce verify {V}', tool_use_id='t2') is None
    assert V not in record(world).strong


def test_notice_on_prompt_and_session_start_never_blocks(world):
    world.install_fence()
    for event, payload in (('UserPromptSubmit', {'prompt': 'hello'}), ('SessionStart', {'source': 'startup'})):
        output = call(world, event, **payload)
        assert 'decision' not in output
        context = output['hookSpecificOutput']['additionalContext']
        assert U in context and 'strong hold' in context
    assert entry(world)['events'] >= 2


def test_stop_backstop_off_by_default_and_once_when_enabled(world, monkeypatch, tmp_path):
    world.install_fence()
    assert denied(bash(world, 'pytest -q'))
    assert call(world, 'Stop', stop_hook_active=False) is None
    coverage_file = tmp_path / 'quiet.toml'
    coverage_file.write_text('[claude-code]\nversion = "1"\nmode = "m"\nconfiguration = "c"\ncovered = false\n'
                             'gaps = ["x"]\nstop_backstop = true\nresident = []\n')
    monkeypatch.setattr(guard, 'COVERAGE_PATH', str(coverage_file))
    blocked = call(world, 'Stop', stop_hook_active=False)
    assert blocked['decision'] == 'block' and U in blocked['reason']
    assert call(world, 'Stop', stop_hook_active=True) is None
    verified(world, sealed=True)
    assert call(world, 'Stop', stop_hook_active=False) is None


def test_store_full_still_refuses(world, monkeypatch):
    world.install_fence()
    monkeypatch.setattr(store, 'BINDING_LIMIT', 0)
    output = bash(world, 'pytest -q')
    assert denied(output)
    assert record(world) is None


def test_strong_entry_resets_with_a_new_incarnation(world):
    world.install_fence()
    verified(world, sealed=True)
    world.register(ROOT, {**HANDLE, 'pid': 5151})
    assert bash(world, f'tasks show {TASK}') is None
    assert entry(world)['sealedAt'] is None and entry(world)['claims'] == []


def test_strong_refusal_copy_names_every_step(world):
    world.install_fence(V)
    world.install_fence(U)
    store.save_reason(world.env, U, 'migrate the records')
    text_ = reason(bash(world, 'pytest -q'))
    for part in ('This call was not run', 'shared-subsystem', 'records', 'migrate the records',
                 f'relay broadcast read {U}', f'hq quiesce verify {U}', f'hold:{U}', f'hold:{V}',
                 'does not resume'):
        assert part in text_, part
    assert strong_guard  # imported for its public surface
