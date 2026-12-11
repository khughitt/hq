"""The spec's recovery rows and the re-entry and overlap cases for strong holds, across the
guard, the verifier and `hq quiesce` (plan Task 6). Each test names the row it covers."""
import io
import json
import os

import pytest

import test_hq_quiesce_strong as cli_case
from quiet_host import fence, guard, parks, store, verifier
from quiet_host.strong import coverage as strong_coverage, verifier as strong_verifier
from quiet_host.testing import HANDLE, U, V, FakeCgroup, FakeProc, World, denied, strong_paths
from test_quiet_host_strong_guard import ROOT, TASK, Clock, bash, call, entry, reason, record, verified

PARK = f"tasks park {TASK} 'rerun the import check hold:{U}'"


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The guard's world (registry, fake Relay socket, clock) plus the verifier's /proc,
    cgroups and qualification files, with fences pinned to the current configuration."""
    w = World()
    w.relay.start()
    w.register(ROOT)
    clock = Clock()
    monkeypatch.setattr(guard, 'now_ms', clock)
    w.clock = clock
    w.paths = strong_paths(str(tmp_path / 'qualification'))
    w.fake = FakeProc(str(tmp_path / 'proc'))
    w.cgroups = FakeCgroup(str(tmp_path / 'cgroup'))
    w.fake.add(HANDLE['pid'], 1, ['claude'], start=HANDLE['start'], cgroup='/agents.slice/s1.scope')
    w.cgroups.set('/agents.slice/s1.scope', [HANDLE['pid']])
    yield w
    w.close()


def install(w, request_id=U, **kw):
    return w.install_fence(request_id, configuration=strong_coverage.configuration(w.paths), **kw)


def frame(request_id=U, permitted='acquire', revision=1, handle=HANDLE, agent=ROOT):
    return {'schema': 1, 'call': 'observe', 'id': request_id, 'revision': revision, 'host': 'test-host',
            'purpose': 'shared-subsystem', 'scope': 'records', 'configuration': 'x', 'membershipRevision': 1,
            'recipient': {'agentId': agent, 'process': dict(handle)}, 'permitted': permitted}


def observe(w, request):
    return strong_verifier.observe(request, w.paths, w.env, w.clock.t, w.fake.root, w.cgroups.root)


def view(claims=(), parked=()):
    return parks.TasksView(claims=tuple(claims), parks=tuple(parked))


# Recovery rows

def test_acceptance_only_keeps_fence_and_incomplete(world):
    install(world)
    verified(world, claims=(TASK,))
    assert bash(world, f"tasks note {TASK} 'stopped at step 3'") is None   # closeout stays open
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))
    got = observe(world, frame())
    assert got['fence'] == 'entry' and got['park'] is None and got['missing']


def test_park_without_ack_is_resubmitted(tmp_path):
    relay = cli_case.make_relay(tmp_path)
    w = cli_case.make_world(relay, tmp_path)
    relay.reply(whoami=cli_case.RESOLVED, broadcast_status=cli_case.own_view(),
                broadcast_check=cli_case.checked("parked"))
    w.tasks(parked=[(cli_case.TASK, "claude:S", cli_case.NEXT)])
    w.guard_saw(claims=[cli_case.TASK])
    cli_case.verify(relay, w)
    first = w.entry()["park"]
    cli_case.verify(relay, w)
    second = w.entry()["park"]
    assert first == second and first["disposition"] == "all"
    assert len(cli_case.checks(relay)) == 2


def test_lost_check_reply_replays_operation_id(tmp_path):
    relay = cli_case.make_relay(tmp_path)
    w = cli_case.make_world(relay, tmp_path)
    op = "11111111-2222-4333-8444-555555555555"
    relay.reply(whoami=cli_case.RESOLVED, broadcast_status=cli_case.own_view(),
                broadcast_check=[{"stdout": None, "stderr": "relay: UNAVAILABLE: reply lost\n", "rc": 1},
                                 cli_case.checked()])
    w.guard_saw()
    assert cli_case.verify(relay, w, "--operation-id", op) == 1
    cli_case.verify(relay, w, "--operation-id", op)
    sent = [c["argv"][c["argv"].index("--operation-id") + 1] for c in cli_case.checks(relay)]
    assert sent == [op, op]


def test_other_owner_invalidates_and_old_owner_cannot_park(world):
    install(world)
    grown, current, park = parks.evidence(view(claims=[(TASK, 'other-session', 'test-host', 777, True)]), ROOT,
                                          'test-host', lambda pid: False, U, [TASK], world.clock.t)
    assert park['disposition'] is None and 'started by another session' in park['missing']

    def stored(r):
        r.process = dict(HANDLE)
        e = r.strong_entry(U, world.clock.t)
        e.update(claims=grown, current=current, accepted=True, park=park, sealedAt=world.clock.t)
    store.update(world.env, ROOT, stored, world.clock.t)
    got = observe(world, frame())
    assert got['park'] is None and 'started by another session' in got['missing']
    output = bash(world, PARK)
    assert denied(output) and 'parked' in reason(output)


def test_release_during_park_keeps_park_and_rejects_late_acquire(world):
    install(world)
    verified(world)
    fence.close(world.env, U, 2, world.clock.t)
    late = observe(world, frame())
    assert late['missing'] == 'hold closed at revision 2' and late['fence'] is None
    discharge = observe(world, frame(permitted='discharge', revision=2))
    assert discharge['discharged'] is True and discharge['missing'] is None
    assert bash(world, PARK) is None


def test_unavailable_or_corrupt_state_keeps_refusing(world):
    install(world)
    world.relay.stop()
    assert denied(bash(world, 'pytest -q'))
    with open(store.binding_path(world.env, ROOT), 'w') as f:
        f.write('{"schema": 1, "agentId": ')
    assert observe(world, frame())['missing'] == 'no guard evidence for this binding'
    assert denied(bash(world, 'pytest -q', tool_use_id='t2'))
    with open(fence.fence_path(world.env, U), 'w') as f:
        f.write('{"id": ')
    assert denied(bash(world, 'pytest -q', tool_use_id='t3'))
    out = io.StringIO()
    assert verifier.main(io.StringIO(json.dumps(frame())), out, world.paths, world.env) == 1
    assert out.getvalue() == ''


# Re-entry and overlap

def test_restart_new_incarnation_not_sealed(world):
    install(world)
    verified(world, sealed=True)
    restarted = {**HANDLE, 'pid': 5151}
    world.register(ROOT, restarted)
    assert denied(bash(world, 'pytest -q'))
    assert record(world).process == restarted and entry(world)['sealedAt'] is None
    assert observe(world, frame(handle=restarted))['resources'] is False


def test_reentry_routes_refused(world):
    install(world)
    call(world, 'UserPromptSubmit', prompt='carry on')
    assert denied(bash(world, 'pytest -q'))   # after a prompt
    assert denied(call(world, 'PreToolUse', harness='codex', tool_name='Bash', tool_input={'command': 'ls'},
                       tool_use_id='g1', session_id='goal'))   # a goal turn with no prompt
    assert denied(call(world, 'PreToolUse', tool_name='Bash', tool_input={'command': 'ls'}, tool_use_id='c1',
                       agent_id='child-1'))   # a child wake
    assert denied(bash(world, 'make', tool_use_id='b1'))   # a background wake: a call with no prompt before it
    world.register(ROOT, {**HANDLE, 'pid': 6161})
    call(world, 'SessionStart', source='resume')
    assert denied(bash(world, 'pytest -q', tool_use_id='r1'))   # after a restart


def test_deadline_passing_does_not_unlock(world):
    install(world)
    world.clock.t = fence.read(world.env, U).deadline + 1
    assert denied(bash(world, 'pytest -q'))


def test_two_strong_holds_release_one_keeps_the_other(world):
    install(world, U)
    install(world, V, scope='other')
    fence.close(world.env, U, 2, world.clock.t)
    output = bash(world, 'pytest -q')
    assert denied(output) and V in reason(output) and U not in reason(output)


def test_second_hold_after_seal_reads_empty_claims(world):
    install(world, U)
    verified(world, sealed=True)
    install(world, V, scope='other')
    bash(world, f'hq quiesce verify {V}')
    assert entry(world, V)['claims'] == []
    parked = [(TASK, 'claude:s1', 'test-host', f'rerun the import check hold:{U}', 'now')]
    _, _, park = parks.evidence(view(parked=parked), ROOT, 'test-host', lambda pid: None, V,
                                entry(world, V)['claims'], world.clock.t)
    assert park['disposition'] == 'empty'


def test_joiner_registered_before_first_write(world):
    install(world)
    joiner = 'claude-code:s9'
    world.register(joiner, {**HANDLE, 'pid': 99})
    output = call(world, 'PreToolUse', tool_name='Write', tool_input={'file_path': 'x'}, tool_use_id='j1',
                  session_id='s9')
    assert denied(output)
    enters = [r for r in world.relay.requests if r.get('op') == 'broadcast.enter']
    assert [e['actor']['agentId'] for e in enters] == [joiner]
    assert entry(world, key=joiner)['entered'] is True


def test_cancel_before_acceptance_discharges_without_receipt(world):
    install(world)
    fence.close(world.env, U, 2, world.clock.t)
    assert not os.path.exists(store.binding_path(world.env, ROOT))
    got = observe(world, frame(permitted='discharge', revision=2))
    assert got['discharged'] is True and got['missing'] is None
