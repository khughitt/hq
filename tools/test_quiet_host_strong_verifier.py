"""The strong-hold verifier answers: authorize (Task 1), observe and coverage (Task 5)."""
import os

import pytest

from quiet_host import fence, strong_coverage, strong_verifier, verifier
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
