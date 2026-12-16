"""The verifier Relay invokes: authorize, coverage and observe from HQ-held evidence."""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from quiet_host import coverage, process, store, verifier
from quiet_host.strong.coverage import Paths
from quiet_host.testing import U, V, FakeCgroup, FakeProc

TOOLS = Path(__file__).resolve().parent
NOW = 1_800_000_000_000
AGENT = 'claude-code:s1'
OBSERVATION_KEYS = set('revision configuration refs fenced load stopped ended discharged continued withheld '
                       'missing root'.split())
ACTIVE = ['fenced', 'load', 'stopped', 'ended', 'root']
CLOSED = ['ended', 'discharged', 'continued']

COVERED = '''
[claude-code]
version = "2.1.0"
mode = "interactive"
configuration = "hq-route-1"
covered = true
gaps = []
stop_backstop = false
resident = ["mcp-server"]

[codex]
version = "0.166.0"
mode = "interactive"
configuration = "hq-route-1"
covered = false
gaps = ["exec, write_stdin and wait run without hooks (hook-unhooked-tools, 0.166.0)"]
stop_backstop = false
resident = []
'''


@pytest.fixture
def world(tmp_path):
    class W:
        env = {'HOME': str(tmp_path / 'home'), 'XDG_STATE_HOME': str(tmp_path / 'state')}
        cov = tmp_path / 'coverage.toml'
        proc = FakeProc(str(tmp_path / 'proc'))

    w = W()
    w.cov.write_text(COVERED)
    w.member = w.proc.add(100, 1, ['claude'])
    return w


def frame(call, **fields):
    base = {'schema': 1, 'call': call, 'id': U, 'revision': 1, 'host': 'test-host', 'purpose': 'quiet-host'}
    base.update(fields)
    return base


def observe_frame(w, slots=ACTIVE, waits=(), evidence=0, agent=AGENT, member=None):
    return frame('observe', member={'agentId': agent, 'process': member or w.member}, root=None,
                 waits=[{'id': V, 'process': h} for h in waits], slots=list(slots), evidenceRevision=evidence)


def answer(w, request):
    reply = verifier.answer(request, Paths(quiet=str(w.cov), strong='', harnesses=''), w.env, NOW, proc=w.proc.root)
    assert reply['request'] == request
    return reply


def observe(w, **kw):
    reply = answer(w, observe_frame(w, **kw))
    obs = reply['observation']
    assert set(obs) == OBSERVATION_KEYS
    assert_valid(obs)
    return obs


def assert_valid(obs):
    """Relay's validObservation at d1a8f13, transcribed."""
    assert isinstance(obs['revision'], int) and obs['revision'] >= 1
    assert 0 < len(obs['configuration'].encode()) <= 256
    assert len(obs['refs']) <= 4 and all(0 < len(r.encode()) <= 256 for r in obs['refs'])
    assert obs['fenced'] in (True, False, None) and obs['load'] in ('drained', 'busy', None)
    assert all(isinstance(obs[k], bool) for k in ('stopped', 'ended', 'discharged'))
    assert obs['continued'] in ('prior-work', 'after-prompt', None)
    assert obs['withheld'] is None or 0 < len(obs['withheld'].encode()) <= 256
    assert obs['missing'] is None or 0 < len(obs['missing'].encode()) <= 256
    if obs['continued'] is not None:
        assert obs['discharged'] and obs['withheld'] is None
    observed = (obs['fenced'] is not None or obs['load'] is not None or obs['stopped'] or obs['ended']
                or obs['discharged'] or obs['continued'] is not None or obs['withheld'] is not None
                or obs['root'] is not None)
    assert obs['refs'] if observed else obs['missing'] is not None


def evidence(w, agent=AGENT, member=None, **fields):
    def apply(b):
        b.process = member or w.member
        b.lastLookup = 'known'
        for key, value in fields.items():
            setattr(b, key, value)
    store.update(w.env, agent, apply, NOW)


def req(refused=None, discharged=None, continued=None, **flags):
    return {'seen': NOW - 9000, 'refused': refused, 'discharged': discharged, 'promptAfter': False,
            'unknownPrompt': False, 'continued': continued, **flags}


# authorize

def authorize_frame(**over):
    base = dict(revision=0, operationId=U, issuer={'kind': 'local-user'}, deadline=NOW + 60_000,
                expiresAt=NOW + 120_000, exemption=None, releaser=None)
    base.update(over)
    return frame('authorize', **base)


def test_authorize_local_user_only(world):
    assert answer(world, authorize_frame())['authorized'] is True
    exempt = {'member': {'agentId': 'codex:T', 'process': world.member}, 'reason': 'r', 'releaser': True}
    assert answer(world, authorize_frame(exemption=exempt, releaser=exempt['member']))['authorized'] is True
    for over in ({'issuer': {'agentId': AGENT, 'process': world.member}}, {'expiresAt': None},
                 {'expiresAt': NOW - 1}, {'expiresAt': NOW + 60_000},
                 {'exemption': exempt, 'releaser': {'agentId': 'codex:other', 'process': world.member}}):
        assert answer(world, authorize_frame(**over))['authorized'] is False, over


def test_authorize_extension(world):
    ok = authorize_frame(revision=2, expiresAt=NOW + 999_000)
    assert answer(world, ok)['authorized'] is True
    issuer = {'agentId': 'codex:T', 'process': world.member}
    assert answer(world, authorize_frame(revision=2, issuer=issuer))['authorized'] is False


# coverage

def test_coverage_from_file(world):
    reply = answer(world, frame('coverage'))
    assert set(reply) == {'request', 'coverage'}
    by = {c['harness']: c for c in reply['coverage']}
    assert by['claude-code'] == {'harness': 'claude-code', 'version': '2.1.0', 'mode': 'interactive',
                                 'configuration': 'hq-route-1', 'covered': True, 'gaps': []}


def test_codex_gap_not_covered(world):
    by = {c['harness']: c for c in answer(world, frame('coverage'))['coverage']}
    assert by['codex']['covered'] is False and by['codex']['gaps']


def test_coverage_missing_file_exits_1(world, tmp_path):
    out = io.StringIO()
    code = verifier.main(io.StringIO(json.dumps(frame('coverage')) + '\n'), out,
                         Paths(quiet=str(tmp_path / 'absent.toml'), strong='', harnesses=''),
                         world.env)
    assert code == 1 and out.getvalue() == ''


@pytest.mark.parametrize('text', [
    '', COVERED.replace('stop_backstop', 'stop_backstopp'), COVERED.replace('"2.1.0"', '""'),
    COVERED.replace('gaps = []', 'gaps = ["a", "b", "c", "d", "e"]'),
    ''.join(f'[h{i}]\nversion="v"\nmode="m"\nconfiguration="c"\ncovered=false\ngaps=[]\nstop_backstop=false\n'
            'resident=[]\n' for i in range(17)),
    COVERED.replace('covered = true', 'covered = "yes"'), '[claude-code]\nversion = "v"\n',
])
def test_coverage_rejects_bad_files(tmp_path, text):
    path = tmp_path / 'c.toml'
    path.write_text(text)
    with pytest.raises(coverage.CoverageError):
        coverage.load(str(path))


# observe: evidence for the exact incarnation

def test_observe_no_record_unverified(world):
    obs = observe(world)
    assert obs['fenced'] is None and obs['load'] is None
    assert 'no guard evidence for this binding' in obs['missing']


def test_old_incarnation_evidence_ignored(world):
    evidence(world, member=dict(world.member, start='999'), inFlight={'x': {'tool': 'Bash', 'agent': None, 'at': 1}},
             requests={U: req(refused=NOW - 5000)})
    obs = observe(world)
    assert obs['fenced'] is None and obs['load'] is None and obs['stopped'] is False
    assert 'no guard evidence' in obs['missing']


def test_observe_quiet_member(world):
    evidence(world)
    obs = observe(world)
    assert obs['fenced'] is True and obs['load'] == 'drained' and obs['missing'] is None and obs['refs']


def test_observe_failing_open_not_fenced(world):
    evidence(world, lastLookup='unknown')
    obs = observe(world)
    assert obs['fenced'] is None and 'guard lookups failing open' in obs['missing']


def test_observe_overflow_not_counted(world):
    evidence(world, overflow=True)
    assert observe(world)['load'] is None


def test_observe_uncovered_harness(world):
    member = world.proc.add(200, 1, ['codex'])
    evidence(world, agent='codex:t1', member=member)
    obs = observe(world, agent='codex:t1', member=member)
    assert obs['fenced'] is None and 'exec, write_stdin' in obs['missing']
    assert obs['configuration'] == 'hq-route-1'


def test_observe_unqualified_harness(world):
    member = world.proc.add(300, 1, ['pi'])
    obs = observe(world, agent='pi:x', member=member)
    assert obs['configuration'] == 'unqualified' and obs['fenced'] is None


# observe: load

def test_observe_busy_in_flight(world):
    evidence(world, inFlight={'t1': {'tool': 'Bash', 'agent': None, 'at': NOW}})
    obs = observe(world)
    assert obs['load'] == 'busy' and any('Bash' in r for r in obs['refs'])


def test_observe_busy_child(world):
    evidence(world)
    world.proc.add(101, 100, ['/bin/bash', '-c', 'pytest'])
    world.proc.add(102, 101, ['python3', '-m', 'pytest'])
    obs = observe(world)
    assert obs['load'] == 'busy' and any('pytest' in r for r in obs['refs'])


def test_observe_refs_name_programs_not_arguments(world):
    evidence(world)
    world.proc.add(101, 100, ['/usr/bin/curl', '-H', 'Authorization: Bearer SECRET-TOKEN', 'https://x'])
    world.proc.add(103, 100, ['/usr/bin/python3', '-u', '/opt/tools/train.py', '--key=SECRET-TOKEN'])
    obs = observe(world)
    assert obs['load'] == 'busy'
    assert not any('SECRET' in r for r in obs['refs'])
    assert {'pid 101: curl', 'pid 103: python3 train.py'} <= set(obs['refs'])


def test_observe_drained_with_two_waits(world):
    evidence(world)
    waits = []
    for base, uid in ((110, U), (120, V)):
        world.proc.add(base, 100, ['/bin/bash', '-c', f'hq quiesce wait {uid}'])
        world.proc.add(base + 1, base, ['python3', '-S', '/opt/hq/tools/hq', 'quiesce', 'wait', uid])
        waits.append(world.proc.add(base + 2, base + 1, ['node', '/opt/relay/bin/relay.js', 'quiet-host', 'wait', uid,
                                                         '--slice-ms', '590000']))
    assert observe(world, waits=waits)['load'] == 'drained'


def test_observe_wait_ancestor_with_other_child_busy(world):
    evidence(world)
    world.proc.add(110, 100, ['make'])
    wait = world.proc.add(111, 110, ['node', 'relay.js', 'quiet-host', 'wait', U])
    world.proc.add(112, 110, ['cc', 'x.c'])
    assert observe(world, waits=[wait])['load'] == 'busy'


def test_observe_resident_excluded(world):
    evidence(world)
    world.proc.add(130, 100, ['node', '/usr/lib/mcp-server', '--stdio'])
    assert observe(world)['load'] == 'drained'
    world.proc.add(131, 130, ['helper'])
    assert observe(world)['load'] == 'busy'
    world.cov.write_text(COVERED.replace('["mcp-server"]', '["mcp-server", "^helper$"]'))
    assert observe(world)['load'] == 'drained'


def test_observe_hold_command_process_excluded(world):
    evidence(world)
    world.proc.add(140, 100, ['/bin/bash', '-c', f'hq quiesce status {U}'])
    world.proc.add(141, 140, ['python3', '/opt/hq/tools/hq', 'quiesce', 'status', U])
    assert observe(world)['load'] == 'drained'


def test_observe_hook_launcher_excluded(world):
    evidence(world)
    world.proc.add(150, 100, ['/bin/sh', '-c', f'{TOOLS}/quiet-host-guard --harness claude-code PreToolUse'])
    world.proc.add(151, 150, ['python3', '-S', str(TOOLS / 'quiet-host-guard'), '--harness', 'claude-code',
                              'PreToolUse'])
    assert observe(world)['load'] == 'drained'


def test_hook_sibling_temporarily_busy(world):
    evidence(world)
    world.proc.add(150, 100, ['python3', str(TOOLS / 'quiet-host-guard')])
    world.proc.add(151, 100, ['relay', 'hook'])
    assert observe(world)['load'] == 'busy'
    world.proc.remove(151)
    assert observe(world)['load'] == 'drained'


def test_observe_zombie_ignored(world):
    evidence(world)
    world.proc.add(160, 100, ['pytest'], state='Z')
    assert observe(world)['load'] == 'drained'


def test_observe_missing_process(world):
    evidence(world)
    obs = observe(world, member=dict(world.member, start='5'))
    assert obs['load'] is None and obs['missing']


def test_observe_bounds_proc_scan(world):
    evidence(world)
    for pid in range(1000, 6000):
        os.makedirs(os.path.join(world.proc.root, str(pid)))
    started = time.monotonic()
    obs = observe(world)
    assert time.monotonic() - started < 0.5
    assert obs['load'] is None and 'bound' in obs['missing']


def test_observe_revision_advances_on_proc_change(world):
    evidence(world)
    world.proc.add(101, 100, ['pytest'])
    first = observe(world)
    world.proc.remove(101)
    second = observe(world, evidence=first['revision'])
    assert first['load'] == 'busy' and second['load'] == 'drained'
    assert second['revision'] > first['revision']


def test_closed_observation_revision_exceeds_active(world):
    evidence(world)
    active = observe(world, evidence=7)
    closed = observe(world, slots=CLOSED, evidence=active['revision'])
    assert closed['revision'] > active['revision'] > 7


# observe: stopped, ended, release

def test_observe_stopped(world):
    evidence(world, requests={U: req(refused=NOW - 5000)})
    obs = observe(world)
    assert obs['stopped'] is True
    evidence(world, requests={V: req(refused=NOW - 5000)})
    assert observe(world)['stopped'] is False


def test_observe_ended_requires_no_live_wait(world):
    evidence(world, requests={U: req(refused=NOW - 5000)}, lastActivityAt=NOW - 4000, lastStopAt=NOW - 1000)
    wait = world.proc.add(110, 100, ['node', 'relay.js', 'quiet-host', 'wait', U])
    assert observe(world, waits=[wait])['ended'] is False
    world.proc.remove(110)
    assert observe(world, waits=[wait])['ended'] is True


def test_observe_not_ended_after_background_wait_stop(world):
    evidence(world, requests={U: req(refused=NOW - 5000)}, lastActivityAt=NOW - 4000, lastStopAt=NOW - 1000,
             stopWithWait=True)
    assert observe(world, slots=CLOSED)['ended'] is False


def test_observe_not_ended_after_activity(world):
    evidence(world, requests={U: req(refused=NOW - 5000)}, lastActivityAt=NOW - 500, lastStopAt=NOW - 1000)
    assert observe(world)['ended'] is False


def test_active_reply_keeps_release_fields_empty(world, monkeypatch):
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 100, continued='prior-work')})
    monkeypatch.setattr(verifier, 'turn_pause_withheld', lambda env, agent_id: 'turn-pause pause (calls)')
    obs = observe(world)
    assert obs['withheld'] is None and obs['discharged'] is False and obs['continued'] is None


def test_observe_closed_continued_prior_work(world):
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 100, continued='prior-work')})
    obs = observe(world, slots=CLOSED)
    assert obs['discharged'] is True and obs['continued'] == 'prior-work' and obs['withheld'] is None


def test_observe_closed_after_prompt(world):
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 100, continued='after-prompt')})
    assert observe(world, slots=CLOSED)['continued'] == 'after-prompt'


def test_observe_closed_equal_timestamp_after_prompt(world):
    # the latch itself is the guard's (test_quiet_host_guard); equal timestamps latch after-prompt there
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 100, promptAfter=True,
                                     continued='after-prompt')})
    assert observe(world, slots=CLOSED)['continued'] == 'after-prompt'


def test_observe_closed_unknown_prompt_gives_null(world):
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 100, continued='unknown')})
    obs = observe(world, slots=CLOSED)
    assert obs['continued'] is None and obs['discharged'] is True


def test_observe_closed_withheld_by_turn_pause(world, monkeypatch):
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 100, continued='prior-work')})
    monkeypatch.setattr(verifier, 'turn_pause_withheld', lambda env, agent_id: 'turn-pause pause (calls)')
    obs = observe(world, slots=CLOSED)
    assert obs['withheld'] == 'turn-pause pause (calls)' and obs['continued'] is None


def test_observe_closed_other_hold_left_to_relay(world):
    evidence(world, requests={U: req(refused=NOW - 5000), V: req(refused=NOW - 5000)})
    obs = observe(world, slots=CLOSED)
    assert obs['withheld'] is None and obs['continued'] is None


def test_observe_continued_latched_after_late_prompt(world):
    evidence(world, requests={U: req(refused=NOW - 5000, discharged=NOW - 4000, promptAfter=True,
                                     continued='prior-work')}, lastPromptAt=NOW - 10)
    assert observe(world, slots=CLOSED)['continued'] == 'prior-work'


def test_turn_pause_withheld_reads_root_state(world):
    from turn_pause import limits as limits_mod
    from turn_pause.counters import TurnState
    from turn_pause.state import Store, state_path
    defaults, _ = limits_mod.load()
    with Store(state_path(world.env)).locked('claude-code', 's1') as record:
        record.state.turn = TurnState(started=1.0, limits=defaults, limits_sha='x', active=1.0, calls=1, spawns=0)
        record.state.paused = 'calls'
    assert 'calls' in verifier.turn_pause_withheld(world.env, AGENT)
    assert verifier.turn_pause_withheld(world.env, 'claude-code:other') is None


def test_reply_shapes_match_relay_validators(world):
    assert set(answer(world, authorize_frame())) == {'request', 'authorized'}
    assert set(answer(world, frame('coverage'))) == {'request', 'coverage'}
    assert set(answer(world, observe_frame(world))) == {'request', 'observation'}
    for c in answer(world, frame('coverage'))['coverage']:
        assert set(c) == {'harness', 'version', 'mode', 'configuration', 'covered', 'gaps'}


# main and the launcher

@pytest.mark.parametrize('raw', ['{"schema":2,"call":"coverage"}', '{"schema":1,"call":"nope"}', 'not json',
                                 '{"schema":1,"call":"coverage","pad":"' + 'x' * 70000 + '"}'])
def test_main_rejects_bad_input(world, raw):
    out = io.StringIO()
    assert verifier.main(io.StringIO(raw + '\n'), out, Paths(quiet=str(world.cov), strong='', harnesses=''),
                         world.env) == 1
    assert out.getvalue() == ''


def test_verifier_end_to_end_under_budget(world, tmp_path):
    env = {'PATH': os.defpath, 'HOME': world.env['HOME'], 'XDG_STATE_HOME': world.env['XDG_STATE_HOME']}
    times = []
    for _ in range(10):
        started = time.monotonic()
        out = subprocess.run([str(TOOLS / 'quiet-host-verifier')], input=json.dumps(frame('coverage')) + '\n',
                             capture_output=True, text=True, env=env)
        times.append(time.monotonic() - started)
        assert out.returncode in (0, 1)
    assert max(times) < 1.0
    print(f'verifier median {sorted(times)[5] * 1000:.0f} ms')


def test_launcher_answers_with_checkout_coverage(world, tmp_path):
    fake = tmp_path / 'checkout'
    (fake / 'tools').mkdir(parents=True)
    (fake / 'local' / 'harnesses').mkdir(parents=True)
    (fake / 'local' / 'harnesses' / 'quiet-host-coverage.toml').write_text(COVERED)
    launcher = fake / 'tools' / 'quiet-host-verifier'
    launcher.write_text((TOOLS / 'quiet-host-verifier').read_text().replace(
        "sys.path.insert(0, HERE)", f"sys.path.insert(0, {str(TOOLS)!r})"))
    launcher.chmod(0o755)
    env = {'PATH': os.defpath, 'HOME': world.env['HOME'], 'XDG_STATE_HOME': world.env['XDG_STATE_HOME']}
    out = subprocess.run([str(launcher)], input=json.dumps(frame('coverage')) + '\n', capture_output=True,
                         text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert {c['harness'] for c in json.loads(out.stdout)['coverage']} == {'claude-code', 'codex'}


def test_seed_file_loads():
    entries = coverage.load(str(TOOLS.parent / 'examples' / 'harnesses' / 'quiet-host-coverage.toml'))
    assert set(entries) == {'claude-code', 'codex', 'agy', 'pi', 'opencode'}
    assert not any(e.covered or e.stop_backstop or e.resident for e in entries.values())


def test_process_alive(world):
    assert process.alive(world.member, world.proc.root) is True
    assert process.alive(dict(world.member, start='1'), world.proc.root) is False
    assert process.alive(dict(world.member, pid=99999), world.proc.root) is False
    assert process.alive(dict(world.member, bootId='boot-2'), world.proc.root) is False
    assert process.alive(dict(world.member, bootId=None), world.proc.root) is None
    assert process.alive(dict(world.member, host='elsewhere'), world.proc.root) is None


# accounted and within: the strong-hold drain reading (plan Task 4, ruling 7)

SCOPE = '/agents.slice/s1.scope'


@pytest.fixture
def scoped(tmp_path):
    proc = FakeProc(str(tmp_path / 'sproc'))
    cgroups = FakeCgroup(str(tmp_path / 'cgroup'))
    member = proc.add(100, 1, ['claude'], cgroup=SCOPE)
    return proc, cgroups, member


def test_accounted_resident_and_orphan(scoped):
    proc, cgroups, member = scoped
    proc.add(101, 100, ['node', 'mcp-server.js'], cgroup=SCOPE)          # resident
    proc.add(102, 100, ['relay', 'broadcast', 'check', U, '--revision', '1'], cgroup=SCOPE)   # hold command
    proc.add(103, 1, ['pytest', '-q'], cgroup=SCOPE)                     # reparented, still in the scope
    proc.add(104, 1, ['other'], cgroup='/user.slice/x.scope')            # elsewhere
    proc.add(105, 100, ['zombie'], state='Z', cgroup=SCOPE)
    cgroups.set(SCOPE, [100, 101, 102, 103, 105])
    assert process.accounted(member, ('mcp-server',), proc.root, cgroups.root) == ['pid 103: pytest']
    proc.add(106, 101, ['helper'], cgroup=SCOPE)
    assert process.accounted(member, ('mcp-server',), proc.root, cgroups.root) == ['pid 103: pytest', 'pid 106: helper']
    proc.remove(106)
    proc.add(107, 100, ['sh'], cgroup=SCOPE)
    proc.add(108, 107, ['mcp-server'], cgroup=SCOPE)
    assert 'pid 107: sh' in process.accounted(member, ('mcp-server',), proc.root, cgroups.root)
    proc.remove(107)
    proc.remove(108)
    proc.remove(103)
    cgroups.set(SCOPE, [100, 101, 102, 105])
    assert process.accounted(member, ('mcp-server',), proc.root, cgroups.root) == []
    assert process.accounted(member, (), proc.root, cgroups.root) == ['pid 101: node mcp-server.js']


def test_accounted_unknown_when_cgroup_unreadable_or_member_handle_stale(scoped):
    proc, cgroups, member = scoped
    assert process.accounted(member, (), proc.root, cgroups.root) is None          # no cgroup.procs
    cgroups.set(SCOPE, [100])
    assert process.accounted(member, (), proc.root, cgroups.root) == []
    assert process.accounted(dict(member, start='999'), (), proc.root, cgroups.root) is None   # PID reuse
    assert process.accounted(dict(member, bootId=None), (), proc.root, cgroups.root) is None
    os.remove(os.path.join(proc.root, '100', 'cgroup'))
    assert process.accounted(member, (), proc.root, cgroups.root) is None


def test_accounted_excludes_the_member_ancestors(scoped):
    proc, cgroups, _ = scoped
    proc.add(200, 1, ['bash'], cgroup=SCOPE)
    member = proc.add(201, 200, ['claude'], cgroup=SCOPE)
    cgroups.set(SCOPE, [200, 201])
    assert process.accounted(member, (), proc.root, cgroups.root) == []


def test_within_member_descendant_or_cgroup(scoped):
    proc, _, member = scoped
    proc.add(110, 100, ['bash'], cgroup='/elsewhere')
    proc.add(111, 110, ['tasks'], cgroup='/elsewhere')
    proc.add(112, 1, ['tasks'], cgroup=SCOPE)
    proc.add(113, 1, ['tasks'], cgroup='/user.slice/other.scope')
    assert process.within(100, member, proc.root) is True
    assert process.within(111, member, proc.root) is True
    assert process.within(112, member, proc.root) is True
    assert process.within(113, member, proc.root) is False
    assert process.within(999, member, proc.root) is None                 # gone: cannot place it
    assert process.within(113, dict(member, start='9'), proc.root) is None


def test_accounted_reads_child_cgroups(tmp_path):
    # Review impl round 1, M4: a process in a child cgroup of the session's cgroup is the
    # session's (as `within` already says) and must be accounted.
    proc, cgroups = FakeProc(str(tmp_path / 'proc')), FakeCgroup(str(tmp_path / 'cgroup'))
    member = proc.add(4242, 1, ['claude'], start='123456', cgroup=SCOPE)
    proc.add(6000, 1, ['cargo', 'build'], cgroup=SCOPE + '/delegated')
    cgroups.set(SCOPE, [4242])
    cgroups.set(SCOPE + '/delegated', [6000])
    found = process.accounted(member, (), proc.root, cgroups.root)
    assert found is not None and any('pid 6000' in ref for ref in found)


@pytest.mark.parametrize('strong', [False, True])
def test_scan_deadline_includes_last_cmdline(scoped, monkeypatch, strong):
    proc, cgroups, member = scoped
    proc.add(101, 100, ['mcp-server'], cgroup=SCOPE)
    cgroups.set(SCOPE, [100, 101])
    clock = [10.0]
    original = process._argv

    def slow_read(root, pid):
        clock[0] += 1
        return original(root, pid)

    monkeypatch.setattr(process.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(process, '_argv', slow_read)
    if strong:
        assert process.accounted(member, ('mcp-server',), proc.root, cgroups.root) is None
    else:
        assert process.competing(member, [], ('mcp-server',), proc.root) is None
