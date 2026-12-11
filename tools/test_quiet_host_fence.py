"""The strong-hold fence store: install, activate, close and read (plan Task 1)."""
import os
import stat

import pytest

from quiet_host import fence
from quiet_host.testing import U

DAY_MS = 86_400_000
PROPOSAL = {'purpose': 'shared-subsystem', 'deadline': 1_800_000_600_000, 'scope': 'records', 'exemption': None,
            'externalGaps': []}


def uuid_n(n: int) -> str:
    return f'00000000-0000-4000-8000-{n:012d}'


@pytest.fixture
def env(tmp_path):
    return {'HOME': str(tmp_path / 'home'), 'XDG_STATE_HOME': str(tmp_path / 'state')}


def test_install_is_pending_private_and_idempotent(env):
    first = fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    assert first.state == 'pending' and first.installedAt == 1000 and first.configuration == 'strong:c1'
    assert fence.install(env, U, PROPOSAL, 'strong:c1', 2000) == first
    assert stat.S_IMODE(os.stat(fence.fences_dir(env)).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(os.path.join(fence.fences_dir(env), f'{U}.json')).st_mode) == 0o600
    assert fence.read(env, U) == first


def test_install_conflict_and_bound(env):
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    with pytest.raises(fence.FenceConflict):
        fence.install(env, U, {**PROPOSAL, 'scope': 'other'}, 'strong:c1', 1000)
    with pytest.raises(fence.FenceConflict):
        fence.install(env, U, PROPOSAL, 'strong:c2', 1000)
    for n in range(1, fence.FENCE_LIMIT):
        fence.install(env, uuid_n(n), PROPOSAL, 'strong:c1', 1000)
    with pytest.raises(fence.FenceFull):
        fence.install(env, uuid_n(99), PROPOSAL, 'strong:c1', 1000)


def test_activate_attempt_and_close(env):
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    assert fence.attempt(env, U, 1500).attemptAt == 1500
    active = fence.activate(env, U, 1)
    assert active.state == 'active' and active.revision == 1 and active.attemptAt == 1500
    assert fence.activate(env, U, 1) == active
    closed = fence.close(env, U, 2, 3000)
    assert (closed.state, closed.closeRevision, closed.closedAt) == ('closed', 2, 3000)
    assert fence.close(env, U, 2, 4000) == closed
    with pytest.raises(ValueError):
        fence.close(env, U, 3, 4000)


def test_closed_fences_prune_and_unresolved_never_do(env):
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    fence.activate(env, U, 1)
    fence.close(env, U, 2, 1000)
    fence.install(env, uuid_n(1), PROPOSAL, 'strong:c1', 1000)
    fence.install(env, uuid_n(2), PROPOSAL, 'strong:c1', 1000)
    fence.activate(env, uuid_n(2), 1)
    fence.install(env, uuid_n(3), PROPOSAL, 'strong:c1', 1000 + 6 * DAY_MS)
    assert fence.read(env, U) is not None
    fence.install(env, uuid_n(4), PROPOSAL, 'strong:c1', 1000 + 8 * DAY_MS)
    assert fence.read(env, U) is None
    assert fence.read(env, uuid_n(1)).state == 'pending' and fence.read(env, uuid_n(2)).state == 'active'


def test_applicable_raises_on_corrupt_file(env):
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    with open(os.path.join(fence.fences_dir(env), f'{uuid_n(1)}.json'), 'w') as f:
        f.write('{"id": ')
    with pytest.raises(fence.FenceUnreadable):
        fence.applicable(env)
    with pytest.raises(fence.FenceUnreadable):
        fence.read(env, uuid_n(1))
    assert fence.any_file(env) is True


def test_any_file_false_without_directory(env):
    assert fence.any_file(env) is False
    assert fence.applicable(env) == []
    assert fence.read(env, U) is None


def test_closed_fence_moves_aside_and_does_not_trigger(env):
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    fence.activate(env, U, 1)
    assert [f.id for f in fence.applicable(env)] == [U] and fence.any_file(env) is True
    fence.close(env, U, 2, 2000)
    assert fence.any_file(env) is False
    assert fence.applicable(env) == []
    assert fence.read(env, U).state == 'closed'
    assert os.path.exists(os.path.join(fence.fences_dir(env), 'closed', f'{U}.json'))


def test_exempt_needs_exact_member_and_process(env):
    handle = {'platform': 'linux', 'host': 'h', 'bootId': 'b', 'pid': 7, 'start': '1'}
    exemption = {'member': {'agentId': 'claude-code:x', 'process': handle}, 'reason': 'runs it', 'releaser': False}
    record = fence.install(env, U, {**PROPOSAL, 'exemption': exemption}, 'strong:c1', 1000)
    assert fence.exempt(record, 'claude-code:x', handle) is True
    assert fence.exempt(record, 'claude-code:x', None) is False
    assert fence.exempt(record, 'claude-code:x', {**handle, 'pid': 8}) is False
    assert fence.exempt(record, 'claude-code:y', handle) is False
    assert fence.exempt(fence.install(env, uuid_n(1), PROPOSAL, 'strong:c1', 1000), 'claude-code:x', handle) is False


def test_remove_pending_refuses_active(env):
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    fence.install(env, uuid_n(1), PROPOSAL, 'strong:c1', 1000)
    fence.activate(env, uuid_n(1), 1)
    fence.remove_pending(env, U)
    assert fence.read(env, U) is None
    with pytest.raises(ValueError):
        fence.remove_pending(env, uuid_n(1))


def test_locked_is_exclusive_per_id(env):
    with fence.locked(env, U):
        with pytest.raises(fence.FenceBusy):
            with fence.locked(env, U):
                pass
        with fence.locked(env, uuid_n(1)):
            pass
    with fence.locked(env, U):
        pass


def test_non_uuid_id_is_refused(env):
    with pytest.raises(ValueError):
        fence.read(env, '../escape')


def test_close_retry_after_an_interrupted_close_removes_the_active_file(env, monkeypatch):
    # Review impl round 1, M1: a close stopped between publishing the closed copy and removing
    # the active file must not leave the host refused once the close is retried.
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    fence.activate(env, U, 1)
    real = fence._unlink

    def interrupted(path):
        raise OSError('interrupted')
    monkeypatch.setattr(fence, '_unlink', interrupted)
    with pytest.raises(OSError):
        fence.close(env, U, 2, 2000)
    monkeypatch.setattr(fence, '_unlink', real)
    assert fence.close(env, U, 2, 3000).state == 'closed'
    assert fence.read(env, U).state == 'closed' and fence.applicable(env) == [] and not fence.any_file(env)


def test_private_dirs_leave_existing_ancestors_alone(tmp_path):
    # Review impl round 1, M2: only directories HQ creates (and the fence directory) become 0700.
    state = tmp_path / 'state'
    state.mkdir(mode=0o755)
    os.chmod(state, 0o755)
    env = {'HOME': str(tmp_path / 'home'), 'XDG_STATE_HOME': str(state)}
    fence.install(env, U, PROPOSAL, 'strong:c1', 1000)
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(fence.fences_dir(env)).st_mode) == 0o700
