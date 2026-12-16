"""The strong-hold verifier answers: authorize (Task 1), observe and coverage (Task 5)."""
import os

import pytest

from quiet_host import fence, verifier
from quiet_host.strong import coverage as strong_coverage, verifier as strong_verifier
from quiet_host.testing import U, strong_paths

NOW = 1_800_000_000_000
PROPOSAL = {'purpose': 'shared-subsystem', 'deadline': NOW + 600_000, 'scope': 'records', 'exemption': None,
            'externalGaps': ['europa writes the same records']}
HANDLE = {'platform': 'linux', 'host': 'h', 'bootId': 'b', 'pid': 7, 'start': '1'}
EXEMPTION = {'member': {'agentId': 'claude-code:runner', 'process': HANDLE}, 'reason': 'runs it', 'releaser': False}


@pytest.fixture
def env(tmp_path):
    return {'HOME': str(tmp_path / 'home'), 'XDG_STATE_HOME': str(tmp_path / 'state')}


@pytest.fixture
def paths(tmp_path):
    return strong_paths(str(tmp_path / 'qualification'))


def authorize_frame(**over):
    frame = {'schema': 1, 'call': 'authorize', 'id': U, 'revision': 0, 'host': 'h', 'issuer': {'kind': 'local-user'},
             **PROPOSAL}
    frame.update(over)
    return frame


def test_authorize_needs_matching_installed_fence(env, paths):
    request = authorize_frame()
    assert strong_verifier.authorize(request, paths, env, NOW)['authorized'] is False
    fence.install(env, U, PROPOSAL, strong_coverage.configuration(paths), NOW)
    reply = strong_verifier.authorize(request, paths, env, NOW)
    assert reply['authorized'] is True and reply['configuration'] == fence.read(env, U).configuration
    assert reply['request'] == request
    fence.activate(env, U, 1)
    assert strong_verifier.authorize(request, paths, env, NOW)['authorized'] is True
    fence.close(env, U, 2, NOW)
    assert strong_verifier.authorize(request, paths, env, NOW)['authorized'] is False


def test_authorize_refuses_when_qualification_changed_since_install(env, paths):
    installed = strong_coverage.configuration(paths)
    fence.install(env, U, PROPOSAL, installed, NOW)
    with open(paths.strong, 'a') as f:
        f.write('\n# edited\n')
    reply = strong_verifier.authorize(authorize_frame(), paths, env, NOW)
    assert reply['authorized'] is False and reply['configuration'] == installed


def test_authorize_refuses_agent_issuer_past_deadline_and_changed_scope(env, paths):
    fence.install(env, U, PROPOSAL, strong_coverage.configuration(paths), NOW)
    agent = {'kind': 'agent', 'agentId': 'claude-code:x', 'process': HANDLE}
    for over in ({'issuer': agent}, {'issuer': {'agentId': 'claude-code:x', 'process': HANDLE}},
                 {'deadline': NOW}, {'deadline': NOW + 1}, {'scope': 'other'}, {'externalGaps': []},
                 {'revision': 1}, {'purpose': 'save-for-shutdown'}, {'exemption': EXEMPTION}):
        frame = authorize_frame(**over)
        assert strong_verifier.authorize(frame, paths, env, NOW)['authorized'] is False, over


def test_authorize_refuses_shutdown_exemption(env, paths):
    configuration = strong_coverage.configuration(paths)
    shutdown = {**PROPOSAL, 'purpose': 'save-for-shutdown', 'exemption': EXEMPTION}
    fence.install(env, U, shutdown, configuration, NOW)
    assert strong_verifier.authorize(authorize_frame(**shutdown), paths, env, NOW)['authorized'] is False
    other = '00000000-0000-4000-8000-000000000001'
    fence.install(env, other, {**PROPOSAL, 'exemption': EXEMPTION}, configuration, NOW)
    frame = authorize_frame(id=other, exemption=EXEMPTION)
    assert strong_verifier.authorize(frame, paths, env, NOW)['authorized'] is True


def test_authorize_through_answer_and_unreadable_files_raise(env, paths, tmp_path):
    fence.install(env, U, PROPOSAL, strong_coverage.configuration(paths), NOW)
    assert verifier.answer(authorize_frame(), paths, env, NOW)['authorized'] is True
    broken = strong_coverage.Paths(quiet=paths.quiet, strong=str(tmp_path / 'absent.toml'), harnesses=paths.harnesses)
    with pytest.raises(Exception):
        verifier.answer(authorize_frame(), broken, env, NOW)
    with open(fence.fence_path(env, U), 'w') as f:
        f.write('{')
    with pytest.raises(fence.FenceUnreadable):
        verifier.answer(authorize_frame(), paths, env, NOW)


def test_quiet_authorize_unchanged(env, paths, tmp_path):
    quiet = {'schema': 1, 'call': 'authorize', 'id': U, 'revision': 0, 'host': 'h', 'purpose': 'quiet-host',
             'issuer': {'kind': 'local-user'}, 'deadline': NOW + 60_000, 'expiresAt': NOW + 120_000,
             'exemption': None, 'releaser': None}
    assert verifier.answer(quiet, paths, env, NOW) == {'request': quiet, 'authorized': True}
    # A host that has not rerun `just setup` has no strong file and still answers quiet calls.
    without = strong_coverage.Paths(quiet=paths.quiet, strong=str(tmp_path / 'absent.toml'),
                                    harnesses=paths.harnesses)
    assert verifier.answer(quiet, without, env, NOW)['authorized'] is True


def test_seed_strong_file_loads_every_declared_harness():
    seed = strong_coverage.default_paths(strong_coverage.CHECKOUT)
    entries = strong_coverage.load_strong(os.path.join(strong_coverage.CHECKOUT, 'examples', 'harnesses',
                                                       'strong-hold-coverage.toml'))
    assert set(entries) == set(strong_coverage.declared(seed.harnesses))
    assert not any(e.sustained or e.shutdown for e in entries.values())
    assert all(e.gaps for e in entries.values())


def test_load_strong_rejects_extra_keys_and_bad_types(tmp_path):
    path = tmp_path / 's.toml'
    path.write_text('[codex]\nversion = "1"\nmode = "m"\nconfiguration = "c"\nsustained = true\nshutdown = false\n'
                    'gaps = []\nresident = []\n')
    with pytest.raises(strong_coverage.CoverageError):
        strong_coverage.load_strong(str(path))
    path.write_text('[codex]\nversion = "1"\nmode = "m"\nconfiguration = "c"\nsustained = "yes"\nshutdown = false\n'
                    'gaps = []\n')
    with pytest.raises(strong_coverage.CoverageError):
        strong_coverage.load_strong(str(path))


def test_configuration_identity_tracks_both_files(paths):
    first = strong_coverage.configuration(paths)
    assert first.startswith('strong:') and len(first) == len('strong:') + 16
    with open(paths.quiet, 'a') as f:
        f.write('\n')
    assert strong_coverage.configuration(paths) != first


# observe and coverage (Task 5)

import hashlib   # noqa: E402
import io   # noqa: E402
import itertools   # noqa: E402
import json   # noqa: E402
import uuid   # noqa: E402

from quiet_host import store   # noqa: E402
from quiet_host.testing import FakeCgroup, FakeProc, strong_text, with_boot   # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'writer-hold', 'exchange.json')
FIXTURE_SHA256 = '9385d82ec2d457d26d5ec7f3840e03ab3a6ef6656177352821535b9d151ca648'
with open(FIXTURE, encoding='utf-8') as _f:
    CASES = {c['case']: c for c in json.load(_f)['cases']}
SEMANTIC = ('park', 'resources', 'handoff', 'fence', 'discharged')
FID = CASES['partial']['reply']['request']['id']
AGENT = 'codex:writer'
CGROUP = '/agents.slice/writer.scope'
OPENED = NOW - 60_000


class Place:
    """A host named `h` with a fresh boot id, the writer's process in its own cgroup, and
    qualification files whose strong entries a test chooses before the fence is installed."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.boot_id = str(uuid.uuid4())
        self.fake = FakeProc(str(tmp_path / 'proc'), host='h', boot=self.boot_id)
        self.cgroups = FakeCgroup(str(tmp_path / 'cgroup'))
        self.proc, self.cgroup = self.fake.root, self.cgroups.root
        self.handle = {'platform': 'linux', 'host': 'h', 'bootId': self.boot_id, 'pid': 4242, 'start': '100'}
        self.fake.add(4242, 1, ['codex'], start='100', cgroup=CGROUP)
        self.cgroups.set(CGROUP, [4242])
        self.env = {'HOME': str(tmp_path / 'home'), 'XDG_STATE_HOME': str(tmp_path / 'state')}
        self.paths = strong_paths(str(tmp_path / 'qualification'))

    def qualify(self, **flags):
        with open(self.paths.strong, 'w') as f:
            f.write(strong_text(**flags))

    def install(self, purpose='shared-subsystem', scope='records'):
        proposal = {'purpose': purpose, 'deadline': NOW + 600_000, 'scope': scope, 'exemption': None,
                    'externalGaps': []}
        fence.install(self.env, FID, proposal, strong_coverage.configuration(self.paths), OPENED)
        fence.activate(self.env, FID, 1)

    def bind(self, sealed=False, park=None, handle=None, in_flight=False, entry=True):
        def apply(r):
            r.process = dict(handle or self.handle)
            if entry:
                e = r.strong_entry(FID, OPENED)
                e['verifyAt'] = NOW - 5_000
                e['accepted'] = True
                e['sealedAt'] = NOW - 4_000 if sealed else None
                e['park'] = park
            if in_flight:
                r.add_in_flight('t1', 'Bash', None, NOW)
        store.update(self.env, AGENT, apply, NOW)

    def edit_qualification(self):
        with open(self.paths.strong, 'a') as f:
            f.write('\n# edited after the hold opened\n')

    def frame(self, permitted='acquire', revision=1, purpose='shared-subsystem', scope='records', handle=None,
              call='observe'):
        frame = with_boot(CASES['partial']['reply']['request'], self.boot_id)
        frame.update(permitted=permitted, revision=revision, purpose=purpose, scope=scope, call=call)
        if handle is not None:
            frame['recipient']['process'] = dict(handle)
        if call == 'coverage':
            frame = {k: v for k, v in frame.items() if k not in ('recipient', 'permitted')}
            frame['configuration'] = strong_coverage.configuration(self.paths)
        return frame

    def observe(self, frame=None, now=NOW):
        return strong_verifier.answer(frame or self.frame(), self.paths, self.env, now, self.proc,
                                      self.cgroup)['observation']


@pytest.fixture
def world(tmp_path, monkeypatch):
    clock = itertools.count(1)
    monkeypatch.setattr(strong_verifier, 'revision_clock', lambda: next(clock))
    return Place(tmp_path)


def parked(disposition='all', handoff=True, age=0, missing=None):
    return {'disposition': disposition, 'handoff': handoff, 'missing': missing,
            'refs': ['tasks: 1 request-linked park(s)'] if disposition else [], 'collectedAt': NOW - age}


def text_ok(value) -> bool:
    return (isinstance(value, str) and value != '' and not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in value)
            and len(value.encode()) <= 256)


def valid_observation(value) -> bool:
    """Relay's validBroadcastObservation (src/interaction/hold.js at relay 251de1d)."""
    keys = 'revision configuration observedAt refs park resources handoff fence discharged missing'.split()
    if not isinstance(value, dict) or sorted(value) != sorted(keys):
        return False

    def time_ok(v):
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 2 ** 53 - 1
    if (not time_ok(value['revision']) or value['revision'] < 1 or not text_ok(value['configuration'])
            or not time_ok(value['observedAt']) or not isinstance(value['refs'], list) or len(value['refs']) > 4
            or not all(text_ok(r) for r in value['refs']) or value['park'] not in ('all', 'empty', None)
            or not all(isinstance(value[k], bool) for k in ('resources', 'handoff', 'discharged'))
            or value['fence'] not in ('entry', 'sustained', 'lost', None)
            or not (value['missing'] is None or text_ok(value['missing']))):
        return False
    positive = (value['park'] is not None or value['resources'] or value['handoff']
                or value['fence'] in ('entry', 'sustained') or value['discharged'])
    return ((len(value['refs']) > 0 if positive else value['missing'] is not None)
            and (not value['discharged'] or (value['fence'] is None and value['missing'] is None)))


def apply_observation(hold, row, now, request, reply):
    """The part of Relay's applyObservation (src/serve/broadcast/evidence.js at relay 251de1d)
    these tests reach: validity, configuration, freshness, release, the outcome and the
    invalidation of a quiescent row. Revision ordering and acquisition expiry are left out."""
    value = (reply['observation'] if sorted(reply) == ['observation', 'request'] and reply['request'] == request
             and valid_observation(reply['observation']) else None)
    close = hold['close']
    if (value is None or value['configuration'] != hold['configuration']
            or not (value['observedAt'] <= now and now - value['observedAt'] <= 30_000)
            or value['observedAt'] < (close['at'] if close else hold['openedAt'])
            or value['discharged'] != bool(close)):
        return 'unknown', row
    if close:
        return 'released', {**row, 'released': value}
    decision = row['decision']
    accepted = decision['result']['accepted'] and value['observedAt'] >= decision['at']
    verified_park = accepted and value['park'] is not None
    held = (verified_park and value['missing'] is None and value['fence'] == 'sustained' and value['resources']
            and (hold['purpose'] != 'save-for-shutdown' or value['handoff']))
    outcome = 'quiescent' if held else 'parked' if verified_park else 'entry-fenced' \
        if value['fence'] == 'entry' else 'incomplete'
    invalidation = row['invalidation']
    if row['quiescent'] and not held:
        invalidation = {'reason': value['missing'] or 'current HQ hold evidence was lost', 'observation': value}
    return outcome, {**row, 'observation': value, 'invalidation': invalidation,
                     'quiescent': row['quiescent'] or (value if held else None)}


def arrange(world, case):
    if case in ('quiescent', 'invalidated'):
        world.qualify(sustained=True)
    world.install()
    if case == 'partial':
        world.bind()
    elif case == 'quiescent':
        world.bind(sealed=True, park=parked())
    elif case == 'invalidated':
        world.bind(sealed=True, park=parked())
        world.edit_qualification()
    else:
        world.bind()
        fence.close(world.env, FID, 2, NOW - 1_000)


@pytest.mark.parametrize('case', ['partial', 'quiescent', 'invalidated', 'released'])
def test_fixture_parity(case, world):
    expected = CASES[case]['reply']
    arrange(world, case)
    request = with_boot(expected['request'], world.boot_id)
    reply = strong_verifier.answer(request, world.paths, world.env, NOW, world.proc, world.cgroup)
    got = reply['observation']
    assert reply['request'] == request
    assert {k: got[k] for k in SEMANTIC} == {k: expected['observation'][k] for k in SEMANTIC}
    assert (got['missing'] is None) == (expected['observation']['missing'] is None)
    assert got['configuration'] == fence.read(world.env, expected['request']['id']).configuration
    assert valid_observation(got)


def test_lost_and_discharge_reach_relay_after_a_qualification_edit(world):
    world.qualify(sustained=True)
    proposal = {'purpose': 'shared-subsystem', 'deadline': NOW + 600_000, 'scope': 'records', 'exemption': None,
                'externalGaps': []}
    fence.install(world.env, FID, proposal, strong_coverage.configuration(world.paths), OPENED)
    granted = strong_verifier.authorize({'schema': 1, 'call': 'authorize', 'id': FID, 'revision': 0, 'host': 'h',
                                         'issuer': {'kind': 'local-user'}, **proposal},
                                        world.paths, world.env, OPENED)
    assert granted['authorized'] is True
    fence.activate(world.env, FID, 1)
    hold = {'configuration': granted['configuration'], 'openedAt': OPENED, 'close': None,
            'purpose': 'shared-subsystem'}
    row = {'decision': {'at': OPENED, 'result': {'accepted': True}}, 'invalidation': None, 'quiescent': None}
    world.bind(sealed=True, park=parked())
    frame = world.frame()
    outcome, row = apply_observation(hold, row, NOW, frame, {'request': frame, 'observation': world.observe(frame)})
    assert outcome == 'quiescent'
    world.edit_qualification()
    outcome, row = apply_observation(hold, row, NOW, frame, {'request': frame, 'observation': world.observe(frame)})
    assert outcome == 'incomplete'
    assert row['invalidation']['observation']['fence'] == 'lost'
    fence.close(world.env, FID, 2, NOW)
    hold['close'] = {'at': NOW, 'revision': 2}
    release = world.frame('discharge', 2)
    outcome, _ = apply_observation(hold, row, NOW, release, {'request': release,
                                                             'observation': world.observe(release)})
    assert outcome == 'released'


def test_fixture_handle_without_boot_id_reads_unknown(world):
    arrange(world, 'quiescent')
    request = CASES['quiescent']['reply']['request']
    got = strong_verifier.answer(request, world.paths, world.env, NOW, world.proc, world.cgroup)['observation']
    assert got['resources'] is not True and got['missing'] is not None


def test_fixture_bytes_pinned():
    with open(FIXTURE, 'rb') as f:
        assert hashlib.sha256(f.read()).hexdigest() == FIXTURE_SHA256


def test_discharge_only_at_exact_close_revision(world):
    world.install()
    world.bind()
    got = world.observe(world.frame('discharge', 2))
    assert got['discharged'] is False and got['missing'] == 'fence not closed at revision 2'
    fence.close(world.env, FID, 2, NOW)
    assert world.observe(world.frame('discharge', 3))['discharged'] is False
    got = world.observe(world.frame('discharge', 2))
    assert got['discharged'] is True and got['fence'] is None and got['missing'] is None
    assert got['refs'] == ['fence closed at revision 2'] and valid_observation(got)


def test_acquire_frame_after_close_is_negative(world):
    world.install()
    world.bind(sealed=True, park=parked())
    fence.close(world.env, FID, 2, NOW)
    got = world.observe()
    assert got['missing'] == 'hold closed at revision 2' and got['fence'] is None and valid_observation(got)


def test_no_fence_or_mismatched_frame_is_negative(world):
    got = world.observe()
    assert got['missing'] == 'no HQ fence for this hold' and valid_observation(got)
    assert got['configuration'] == strong_coverage.configuration(world.paths)
    world.install()
    world.bind()
    assert world.observe(world.frame(scope='other'))['missing'] == 'frame does not match the installed fence'


def test_stale_park_evidence_withholds_park(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(sealed=True, park=parked(age=21_000))
    got = world.observe()
    assert got['park'] is None and got['handoff'] is False and 'park not verified in the last 20 s' in got['missing']
    assert got['observedAt'] == NOW and valid_observation(got)


def test_positive_park_is_stamped_with_its_collection_time(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(sealed=True, park=parked(age=15_000))
    got = world.observe()
    assert got['park'] == 'all' and got['observedAt'] == NOW - 15_000
    frame = world.frame()
    hold = {'configuration': fence.read(world.env, FID).configuration, 'openedAt': OPENED, 'close': None,
            'purpose': 'shared-subsystem'}
    row = {'decision': {'at': OPENED, 'result': {'accepted': True}}, 'invalidation': None, 'quiescent': None}
    reply = {'request': frame, 'observation': got}
    assert apply_observation(hold, row, NOW, frame, reply)[0] == 'quiescent'
    assert apply_observation(hold, row, NOW + 16_000, frame, reply)[0] == 'unknown'


@pytest.mark.parametrize('shutdown', [False, True])
def test_shutdown_handoff_withheld_without_resource_qualification(world, shutdown):
    world.qualify(sustained=True, shutdown=shutdown)
    world.install(purpose='save-for-shutdown')
    world.bind(sealed=True, park=parked())
    got = world.observe(world.frame(purpose='save-for-shutdown'))
    cover = strong_verifier.answer(world.frame(purpose='save-for-shutdown', call='coverage'), world.paths,
                                   world.env, NOW)['coverage']
    if shutdown:
        assert got['handoff'] is True and got['missing'] is None and cover['complete'] is True
    else:
        assert got['handoff'] is False and 'codex has no qualified resource evidence for shutdown' in got['missing']
        assert cover['complete'] is False


def test_shutdown_needs_handoff(world):
    world.qualify(sustained=True, shutdown=True)
    world.install(purpose='save-for-shutdown')
    world.bind(sealed=True, park=parked(handoff=False))
    got = world.observe(world.frame(purpose='save-for-shutdown'))
    assert got['handoff'] is False and 'handoff next step missing' in got['missing']


def test_restart_new_process_has_no_evidence(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(sealed=True, park=parked())
    restarted = {**world.handle, 'pid': 4300, 'start': '200'}
    world.fake.add(4300, 1, ['codex'], start='200', cgroup=CGROUP)
    got = world.observe(world.frame(handle=restarted))
    assert got['missing'] == 'no guard evidence for this binding' and got['fence'] is None


def test_binding_record_without_strong_entry_is_negative(world):
    world.install()
    world.bind(entry=False)
    assert world.observe()['missing'] == 'no guard evidence for this binding'


def test_unsealed_binding_never_reports_resources(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(park=parked())
    got = world.observe()
    assert got['resources'] is False and got['fence'] == 'entry' and 'closeout not sealed' in got['missing']


def test_sealed_unqualified_harness_reads_entry_not_sustained(world):
    world.install()
    world.bind(sealed=True, park=parked())
    got = world.observe()
    assert got['fence'] == 'entry' and 'codex has no qualified strong-hold route' in got['missing']


def test_busy_child_after_seal_withholds_resources(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(sealed=True, park=parked())
    world.fake.add(5000, 4242, ['cargo', 'build'], cgroup=CGROUP)
    world.cgroups.set(CGROUP, [4242, 5000])
    got = world.observe()
    assert got['resources'] is False and 'pid 5000: cargo' in got['missing']


def test_call_in_flight_after_seal_withholds_resources(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(sealed=True, park=parked(), in_flight=True)
    got = world.observe()
    assert got['resources'] is False and got['missing'] is not None


def test_revisions_strictly_increase_across_calls(world):
    world.install()
    world.bind()
    revisions = [world.observe()['revision'] for _ in range(3)]
    assert revisions == sorted(set(revisions)) and len(revisions) == 3


def test_coverage_complete_needs_every_declared_harness(world):
    world.qualify(sustained=True)
    world.install()
    cover = strong_verifier.answer(world.frame(call='coverage'), world.paths, world.env, NOW)['coverage']
    assert cover['complete'] is True and cover['gaps'] == [] and cover['refs'] == [f'fence {FID} active',
                                                                                   '2 harnesses qualified']
    with open(world.paths.harnesses, 'a') as f:
        f.write('[harnesses.pi]\ncommand = "pi"\n')
    cover = strong_verifier.answer(world.frame(call='coverage'), world.paths, world.env, NOW)['coverage']
    assert cover['complete'] is False and 'pi has no strong-hold entry' in cover['gaps'] and cover['refs'] == []


def test_coverage_gap_when_configuration_changed_or_fence_missing(world):
    world.qualify(sustained=True)
    frame = world.frame(call='coverage')
    cover = strong_verifier.answer(frame, world.paths, world.env, NOW)['coverage']
    assert cover['complete'] is False and 'no active HQ fence for this hold' in cover['gaps']
    world.install()
    world.edit_qualification()
    cover = strong_verifier.answer(frame, world.paths, world.env, NOW)['coverage']
    assert cover['complete'] is False and 'configuration changed since issuance' in cover['gaps']
    assert sorted(cover) == ['complete', 'gaps', 'observedAt', 'refs', 'revision'] and len(cover['gaps']) <= 4


def test_reply_within_bounds(world):
    world.qualify(sustained=True)
    world.install()
    world.bind(sealed=True, park=parked(disposition=None, handoff=False, missing='x' * 300))
    for n in range(10):
        world.fake.add(5000 + n, 4242, ['/opt/' + 'very-long-program-name-' * 20], cgroup=CGROUP)
    world.cgroups.set(CGROUP, [4242, *range(5000, 5010)])
    reply = strong_verifier.answer(world.frame(), world.paths, world.env, NOW, world.proc, world.cgroup)
    got = reply['observation']
    assert len(got['refs']) <= 4 and all(text_ok(r) for r in got['refs']) and text_ok(got['missing'])
    assert valid_observation(got) and len(json.dumps(reply).encode()) <= 64 * 1024


def test_unreadable_fence_or_qualification_exits_1(world):
    world.install()
    world.bind()

    def run(paths):
        out = io.StringIO()
        code = verifier.main(io.StringIO(json.dumps(world.frame())), out, paths, world.env)
        return code, out.getvalue()
    assert run(world.paths)[0] == 0
    broken = strong_coverage.Paths(quiet=world.paths.quiet, strong=str(world.tmp / 'absent.toml'),
                                   harnesses=world.paths.harnesses)
    assert run(broken) == (1, '')
    with open(fence.fence_path(world.env, FID), 'w') as f:
        f.write('{')
    assert run(world.paths) == (1, '')


def test_resident_cannot_hide_work_from_sealed_resources(world):
    world.qualify(sustained=True)
    with open(world.paths.quiet) as f:
        quiet = f.read()
    with open(world.paths.quiet, 'w') as f:
        f.write(quiet.replace('resident = []', 'resident = ["mcp-server"]'))
    world.install()
    world.bind(sealed=True, park=parked())
    world.fake.add(4300, 4242, ['mcp-server'], cgroup=CGROUP)
    assert world.observe()['resources'] is True
    world.fake.add(4301, 4300, ['pytest'], cgroup=CGROUP)
    assert world.observe()['resources'] is False
