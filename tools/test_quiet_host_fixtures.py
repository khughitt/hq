"""Relay's frozen quiet-host fixture set (Q01-Q19 and the three named cases), driven through
HQ's guard and verifier, plus the design's offline cases that are HQ's."""
import hashlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from quiet_host import guard, store, verifier
from quiet_host.strong.coverage import Paths
from quiet_host.testing import BASH_RESPONSE, HANDLE, U, V, FakeProc, World, denied, fire

TOOLS = Path(__file__).resolve().parent
CASES = TOOLS / 'fixtures' / 'quiet-host' / 'cases.json'
FAR = 4_000_000_000_000
ROOT = 'claude-code:s1'
ACTIVE = ['fenced', 'load', 'stopped', 'ended', 'root']
CLOSED = ['ended', 'discharged', 'continued']
COVERAGE = '''
[claude-code]
version = "2.1.0"
mode = "interactive"
configuration = "fixture"
covered = true
gaps = []
stop_backstop = false
resident = []

[codex]
version = "0.166.0"
mode = "interactive"
configuration = "fixture"
covered = false
gaps = ["exec, write_stdin and wait run without hooks (hook-unhooked-tools, 0.166.0)"]
stop_backstop = false
resident = []
'''


def cases():
    return json.loads(CASES.read_text())['cases']


def test_fixture_pinned():
    assert hashlib.sha256(CASES.read_bytes()).hexdigest() == \
        '6c5008ffad487be6b910c9e195c656c16f717d8d0a211adafe24d0c8e1fdc781'
    assert json.loads(CASES.read_text())['hqRevision'] == 'bec40f23edd187e8caad8c467662303d2421d70d'


class Scene:
    """A fake Relay, registry, /proc and qualification file, driven through hook events."""

    def __init__(self, monkeypatch):
        self.world = World()
        self.world.relay.start()
        self.env = self.world.env
        self.proc = FakeProc(os.path.join(self.world.root, 'proc'))
        self.coverage = os.path.join(self.world.root, 'coverage.toml')
        with open(self.coverage, 'w') as f:
            f.write(COVERAGE)
        self.t = 1_800_000_000_000
        monkeypatch.setattr(guard, 'now_ms', lambda: self.t)
        self.calls = 0
        self.member(ROOT)

    def member(self, agent_id, pid=HANDLE['pid']):
        handle = self.proc.add(pid, 1, [agent_id.split(':')[0]], start=HANDLE['start'])
        self.world.register(agent_id, handle)
        return handle

    def hold(self, *pairs):
        self.world.relay.obligations = list(pairs)

    def event(self, event, session='s1', harness='claude-code', **payload):
        body = {'session_id': session, 'hook_event_name': event, **payload}
        output, _ = fire(guard.main, self.env, harness, event, body)
        self.t += 1000
        return output

    def bash(self, command, **payload):
        self.calls += 1
        return self.event('PreToolUse', tool_name='Bash', tool_input={'command': command},
                          tool_use_id=f'c{self.calls}', **payload)

    def done(self, call_id, response=None):
        self.event('PostToolUse', tool_name='Bash', tool_use_id=call_id, tool_response=response)

    def observe(self, slots=ACTIVE, agent=ROOT, waits=(), evidence=0, pid=HANDLE['pid']):
        member = {'platform': 'linux', 'host': 'test-host', 'bootId': 'boot-1', 'pid': pid, 'start': HANDLE['start']}
        request = {'schema': 1, 'call': 'observe', 'id': U, 'revision': 1, 'host': 'test-host',
                   'purpose': 'quiet-host', 'member': {'agentId': agent, 'process': member}, 'root': None,
                   'waits': [{'id': V, 'process': w} for w in waits], 'slots': list(slots),
                   'evidenceRevision': evidence}
        return self.answer(request)['observation']

    def authorize(self, **fields):
        request = {'schema': 1, 'call': 'authorize', 'id': U, 'host': 'test-host', 'purpose': 'quiet-host',
                   'operationId': V, 'deadline': self.t + 60_000, 'expiresAt': self.t + 120_000,
                   'exemption': None, 'releaser': None, **fields}
        return self.answer(request)['authorized']

    def answer(self, request):
        """The verifier's reply; with QUIET_HOST_REPLY_LOG set, also appended there as one JSON line for
        tools/quiet-host-relay-smoke --replies, which passes it through Relay's own validators."""
        reply = verifier.answer(request, Paths(quiet=self.coverage, strong='', harnesses=''), self.env, self.t,
                                proc=self.proc.root)
        log = os.environ.get('QUIET_HOST_REPLY_LOG')
        if log:
            with open(log, 'a') as f:
                f.write(json.dumps({'request': request, 'reply': reply}) + '\n')
        return reply

    def close(self):
        self.world.close()


@pytest.fixture
def scene(monkeypatch):
    s = Scene(monkeypatch)
    yield s
    s.close()


def guard_says(scene, column, **payload):
    """The case's guard column, checked with one competing PreToolUse."""
    output = scene.bash('pytest -q', **payload)
    if column == 'hold':
        assert denied(output)
    else:
        assert output is None


def quiet(obs):
    assert obs['fenced'] is True and obs['load'] == 'drained' and obs['missing'] is None


def refused_then_released(scene):
    scene.hold((U, FAR))
    assert denied(scene.bash('pytest'))
    return scene


def run_case(scene, case):
    name, column = case['id'], case['guard']
    if name in ('Q01', 'Q14', 'Q19'):
        scene.hold((U, FAR))
        scene.event('SessionStart', source='startup')
        if name == 'Q14':
            scene.hold((U, FAR + 3_600_000))
        first = scene.observe()
        quiet(first)
        if name == 'Q19':   # the first verifier is lost; its replacement answers newer evidence
            quiet(second := scene.observe(evidence=first['revision']))
            assert second['revision'] > first['revision']
        guard_says(scene, column)
    elif name == 'Q02':
        scene.bash('pytest -x')            # admitted before the hold; no PostToolUse yet
        scene.hold((U, FAR))
        guard_says(scene, column)
        obs = scene.observe()
        assert obs['load'] == 'busy' and obs['refs']
    elif name == 'Q03':
        scene.bash('pytest &')
        scene.done('c1')
        scene.proc.add(4300, HANDLE['pid'], ['python3', '-m', 'pytest'])
        scene.hold((U, FAR))
        guard_says(scene, column)
        obs = scene.observe()
        assert obs['load'] == 'busy' and any('pytest' in r for r in obs['refs'])
    elif name == 'Q04':
        scene.hold((U, FAR), (V, FAR))
        assert scene.bash(f'hq quiesce wait {U}') is None
        waits = [scene.proc.add(4300 + i, HANDLE['pid'], ['node', 'relay.js', 'quiet-host', 'wait', rid])
                 for i, rid in enumerate((U, V))]
        guard_says(scene, column)
        quiet(scene.observe(waits=waits))
    elif name in ('Q05',):
        scene.hold((U, FAR))
        scene.event('SessionStart', source='startup')
        guard_says(scene, column)
        scene.proc.remove(HANDLE['pid'])
        obs = scene.observe()
        assert obs['load'] is None and obs['missing']
    elif name == 'Q06':
        scene.hold((U, FAR))
        scene.member('claude-code:s2', pid=5000)
        guard_says(scene, column, session_id='s2')
        quiet(scene.observe(agent='claude-code:s2', pid=5000))
    elif name == 'Q07':
        scene.hold((U, FAR))
        scene.member('codex:t1', pid=5000)
        assert denied(scene.event('PreToolUse', session='t1', harness='codex', tool_name='Bash',
                                  tool_input={'command': 'pytest'}, tool_use_id='x1'))
        obs = scene.observe(agent='codex:t1', pid=5000)
        assert obs['fenced'] is None and 'exec, write_stdin' in obs['missing']
    elif name == 'Q08':
        refused_then_released(scene)
        assert scene.bash(f'hq quiesce wait {U}') is None
        scene.hold()
        guard_says(scene, column)
        assert scene.observe(slots=CLOSED)['continued'] is None
        scene.done('c3', BASH_RESPONSE)
        obs = scene.observe(slots=CLOSED)
        assert obs['discharged'] is True and obs['continued'] == 'prior-work'
    elif name == 'Q09':
        scene.hold((U, FAR), (V, FAR))
        assert denied(scene.bash('pytest'))
        scene.hold((V, FAR))               # U closes; V remains
        guard_says(scene, column)
        obs = scene.observe(slots=CLOSED)
        assert obs['withheld'] is None and obs['continued'] is None
    elif name == 'Q10':
        refused_then_released(scene)
        scene.event('Stop', stop_hook_active=False)
        scene.hold()
        obs = scene.observe(slots=CLOSED)
        assert obs['ended'] is True
        guard_says(scene, column)
    elif name in ('Q11', 'Q12', 'Q13'):
        if name == 'Q11':
            scene.hold((U, scene.t + 500))
            scene.world.relay.stop()
            assert scene.bash('make') is None   # outage: the start proceeds
            scene.world.relay.start()
        elif name == 'Q12':
            scene.hold((U, FAR))
            scene.event('SessionStart', source='startup')
            scene.hold()
        else:   # the exempt session is never named an obligation by Relay
            scene.hold()
        scene.hold()
        guard_says(scene, column)
        obs = scene.observe(slots=CLOSED)
        assert obs['stopped'] is False and obs['continued'] is None and obs['withheld'] is None
    elif name in ('Q15', 'Q18'):
        refused_then_released(scene)
        if name == 'Q18':
            assert scene.bash(f'hq quiesce wait {U} --slice 590') is None
            scene.event('Stop', stop_hook_active=False)          # background wait: the turn ends
            assert scene.bash(f'hq quiesce wait {U} --slice 590') is None
            scene.event('Stop', stop_hook_active=False)
        scene.hold()
        for command in (f'relay quiet-host received {U}', f'hq quiesce status {U}', f'hq quiesce wait {U}'):
            assert scene.bash(command) is None
        obs = scene.observe(slots=CLOSED)
        assert obs['stopped'] is True and obs['continued'] is None and obs['ended'] is False
        if column == 'admit':
            guard_says(scene, column)
    elif name == 'Q16':
        scene.hold((U, FAR))
        scene.world.relay.stop()
        assert scene.bash('pytest') is None
        assert scene.observe()['fenced'] is None
        scene.done('c1')                   # the call admitted during the outage finishes
        scene.world.relay.start()
        assert denied(scene.bash('pytest'))
        quiet(scene.observe())
    elif name == 'Q17':
        scene.hold((U, FAR))
        scene.member('claude-code:s2', pid=5000)
        scene.event('SessionStart', session='s2', source='startup')
        scene.proc.remove(HANDLE['pid'])                  # the parent dies
        guard_says(scene, column, session_id='s2')
        quiet(scene.observe(agent='claude-code:s2', pid=5000))
        assert scene.observe()['load'] is None
    elif name == 'deny-open':
        assert scene.authorize(revision=0, issuer={'agentId': ROOT, 'process': HANDLE}) is False
        guard_says(scene, column)
    elif name == 'deny-exempt-extension':
        exempt = {'agentId': 'claude-code:s9', 'process': HANDLE}
        assert scene.authorize(revision=1, issuer=exempt, expiresAt=FAR,
                               exemption={'member': exempt, 'reason': 'r', 'releaser': True}) is False
        scene.hold((U, FAR))
        scene.event('SessionStart', source='startup')
        quiet(scene.observe())
        guard_says(scene, column)
    elif name == 'reconcile-entrant':
        scene.hold((U, FAR))
        scene.member('claude-code:s2', pid=5000)
        obs = scene.observe(agent='claude-code:s2', pid=5000)
        assert obs['fenced'] is None and obs['load'] is None and obs['missing']
        guard_says(scene, column, session_id='s2')
    else:
        pytest.fail(f'no scenario for {name}')


@pytest.mark.parametrize('case', cases(), ids=[c['id'] for c in cases()])
def test_case(scene, case):
    run_case(scene, case)


# the design's offline cases that are HQ's

def test_third_party_wait_refused(scene):
    scene.hold((U, FAR))
    assert denied(scene.bash(f'hq quiesce wait {V}'))


def test_guard_never_emits_allow(scene):
    outputs = []
    for obligations in ([], [(U, FAR)]):
        scene.hold(*obligations)
        outputs += [scene.bash('pytest'), scene.bash(f'hq quiesce wait {U}'),
                    scene.event('UserPromptSubmit', prompt='x'), scene.event('SessionStart', source='startup')]
    for output in filter(None, outputs):
        assert output.get('hookSpecificOutput', {}).get('permissionDecision') in (None, 'deny')


def test_killed_verifier_leaves_no_child(scene):
    env = {'PATH': os.defpath, 'HOME': scene.env['HOME'], 'XDG_STATE_HOME': scene.env['XDG_STATE_HOME']}
    child = subprocess.Popen([str(TOOLS / 'quiet-host-verifier')], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env=env, start_new_session=True)
    time.sleep(0.2)
    os.killpg(child.pid, signal.SIGKILL)
    child.wait(5)
    child.stdin.close()
    child.stdout.close()
    leftovers = subprocess.run(['pgrep', '-g', str(child.pid)], capture_output=True, text=True)
    assert leftovers.stdout.strip() == ''


def test_full_store_still_refuses_and_discharges(scene):
    scene.hold((U, FAR))
    assert denied(scene.bash('pytest'))                      # the binding's record exists
    for i in range(store.BINDING_LIMIT - 1):
        store.update(scene.env, f'codex:k{i}', lambda b: None, scene.t)
    assert store.update(scene.env, 'codex:extra', lambda b: None, scene.t) is None
    assert denied(scene.bash('pytest'))
    scene.hold()
    assert scene.bash('pytest') is None
    assert store.read_binding(scene.env, ROOT).requests[U]['continued'] is None
    scene.done('c3', BASH_RESPONSE)
    entry = store.read_binding(scene.env, ROOT).requests[U]
    assert entry['discharged'] is not None and entry['continued'] == 'prior-work'


def test_restart_keeps_refusal(scene):
    scene.hold((U, FAR))
    assert denied(scene.bash('pytest'))
    env = {'PATH': os.defpath, **{k: scene.env[k] for k in ('HOME', 'XDG_STATE_HOME', 'RELAY_STATE_DIR')}}
    body = json.dumps({'session_id': 's1', 'tool_name': 'Read', 'tool_input': {}, 'tool_use_id': 'r9'}).encode()
    out = subprocess.run([str(TOOLS / 'quiet-host-guard'), '--harness', 'claude-code', 'PreToolUse'],
                         input=body, capture_output=True, env=env)
    assert b'"deny"' in out.stdout
    assert store.read_binding(scene.env, ROOT).requests[U]['refused'] is not None


def test_spawn_races_drain(scene):
    scene.hold((U, FAR))
    scene.event('SessionStart', source='startup')
    seen = []
    scene.world.relay.on_answer = lambda request: seen.append((request['op'], scene.observe()['load']))
    scene.hold()
    assert scene.bash('pytest') is None
    assert seen == [('quiet-host.lookup', 'busy'), ('quiet-host.status', 'busy'), ('quiet-host.check', 'busy')]
