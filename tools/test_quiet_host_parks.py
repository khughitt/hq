"""Request-linked park evidence read from Tasks (plan Task 4, rulings 4, 5, 6 and 8)."""
import json
import os

import pytest

from quiet_host import parks, store
from quiet_host.testing import U, V

NOW = 1_800_000_000_000
AGENT = 'claude-code:S'
NEXT = f'rerun the import check hold:{U}'


def view(claims=(), parked=()):
    """claims: (task, session, host, pid, live); parked: (task, session, host, next_step, at)."""
    return parks.TasksView(claims=tuple(claims), parks=tuple(parked))


def evidence(v, claims=(), owns=lambda pid: False, others=frozenset(), agent=AGENT, request_id=U):
    return parks.evidence(v, agent, 'h', owns, request_id, list(claims), NOW, others=others)


def test_all_parked_with_token_is_all():
    grown, current, park = evidence(view(parked=[('hq-a', 'claude:S', 'h', NEXT, 5)]), claims=['hq-a'])
    assert park['disposition'] == 'all' and park['handoff'] is True and park['missing'] is None
    assert grown == ['hq-a'] and current == []
    assert park['refs'] == ['tasks: 1 request-linked park(s)'] and park['collectedAt'] == NOW


def test_empty_claim_set_is_empty_not_all():
    grown, current, park = evidence(view())
    assert (grown, current) == ([], [])
    assert park == {'disposition': 'empty', 'handoff': True, 'missing': None, 'refs': ['tasks: no claim held'],
                    'collectedAt': NOW}


def test_claim_set_grows_and_counts_non_live_claims():
    v = view(claims=[('hq-b', 'S', 'h', None, False)])
    grown, current, park = evidence(v, claims=['hq-a'])
    assert grown == ['hq-a', 'hq-b'] and current == ['hq-b']
    assert park['disposition'] is None and 'hq-b is still claimed' in park['missing']


def test_claim_on_a_record_that_is_not_doing_counts():
    # The view is the claim store: a claim is an obligation whatever its task's status.
    grown, current, _ = evidence(view(claims=[('hq-todo', 'claude-code:S', 'h', 7, True)]))
    assert grown == ['hq-todo'] and current == ['hq-todo']


def test_claim_under_explicit_session_attributed_by_pid():
    grown, current, park = evidence(view(claims=[('hq-w', 'worker-7', 'h', 4243, True)]),
                                    owns=lambda pid: pid == 4243)
    assert grown == ['hq-w'] and 'hq-w is still claimed' in park['missing']


@pytest.mark.parametrize('pid, owned', [(None, None), (99, None)])
def test_unattributed_live_claim_withholds_park(pid, owned):
    _, _, park = evidence(view(claims=[('hq-x', 'someone', 'h', pid, True)]), owns=lambda p: owned)
    assert park['disposition'] is None
    assert park['missing'] == 'hq-x is claimed on this host by a session HQ cannot attribute'


def test_unattributed_claim_elsewhere_or_dead_is_ignored():
    claims = [('hq-x', 'someone', 'europa', None, True), ('hq-y', 'someone', 'h', None, False)]
    assert evidence(view(claims=claims))[2]['disposition'] == 'empty'


def test_foreign_pid_claim_is_ignored():
    _, _, park = evidence(view(claims=[('hq-x', 'someone', 'h', 99, True)]), owns=lambda p: False)
    assert park['disposition'] == 'empty'


def test_pidless_claim_of_another_known_binding_is_not_unattributed():
    v = view(claims=[('hq-x', 'codex-peer', 'h', None, True), ('hq-y', 'R', 'h', None, True)])
    others = frozenset({'codex-peer', 'codex:codex-peer', 'R', 'claude-code:R'})
    assert evidence(v, others=others)[2]['disposition'] == 'empty'


def test_handoff_ignores_every_hold_token():
    _, _, park = evidence(view(parked=[('hq-a', 'claude:S', 'h', f'hold:{U} hold:{V}', 5)]), claims=['hq-a'])
    assert park['disposition'] == 'all' and park['handoff'] is False
    _, _, park = evidence(view(parked=[('hq-a', 'claude:S', 'h', f'hold:{U} hold:{V}', 5)]), claims=['hq-a'],
                          request_id=V)
    assert park['handoff'] is False


def test_still_claimed_or_unlinked_park_is_none():
    _, _, park = evidence(view(claims=[('hq-a', 'S', 'h', 1, True)]), claims=['hq-a'])
    assert park['disposition'] is None and park['missing'] == 'hq-a is still claimed'
    _, _, park = evidence(view(parked=[('hq-a', 'claude:S', 'h', 'rerun the import check', 5)]), claims=['hq-a'])
    assert park['missing'] == 'hq-a has no request-linked park'


def test_other_owner_started_task_invalidates():
    v = view(claims=[('hq-a', 'other-session', 'europa', None, True)],
             parked=[('hq-a', 'claude:S', 'h', NEXT, 5)])
    _, _, park = evidence(v, claims=['hq-a'])
    assert park['disposition'] is None and park['missing'] == 'hq-a was started by another session'


def test_park_by_another_session_or_host_does_not_count():
    for parked in (('hq-a', 'claude:T', 'h', NEXT, 5), ('hq-a', 'claude:S', 'europa', NEXT, 5)):
        _, _, park = evidence(view(parked=[parked]), claims=['hq-a'])
        assert park['missing'] == 'hq-a has no request-linked park', parked


def test_short_next_step_fails_handoff_only():
    _, _, park = evidence(view(parked=[('hq-a', 'claude-code:S', 'h', f'go hold:{U}', 5)]), claims=['hq-a'])
    assert park['disposition'] == 'all' and park['handoff'] is False and park['missing'] is None


def test_first_three_reasons_are_joined():
    claims = [(f'hq-{n}', 'S', 'h', None, True) for n in range(5)]
    _, _, park = evidence(view(claims=claims))
    assert park['missing'] == 'hq-0 is still claimed; hq-1 is still claimed; hq-2 is still claimed'


def test_unattributable_harness_is_none():
    grown, current, park = evidence(view(claims=[('hq-a', 'X', 'h', None, True)]), claims=['hq-z'], agent='agy:X')
    assert grown == ['hq-z'] and current == []
    assert park['disposition'] is None and park['missing'] == 'agy sessions cannot be attributed to Tasks claims'


def test_sessions_forms():
    assert parks.sessions('claude-code:S') == (frozenset({'S', 'claude-code:S'}),
                                               frozenset({'claude:S', 'claude-code:S', 'S'}))
    assert parks.sessions('codex:T') == (frozenset({'T', 'codex:T'}), frozenset({'codex:T'}))
    assert parks.sessions('pi:x') is None


def test_claim_limit():
    claims = [(f'hq-{n:03d}', 'S', 'h', None, True) for n in range(store.CLAIM_LIMIT + 1)]
    grown, current, park = evidence(view(claims=claims), claims=['hq-keep'])
    assert grown == ['hq-keep'] and park['disposition'] is None and park['missing'] == 'more than 32 claims'


def stub(tmp_path, claims_reply, parked_reply, sleep=0, rc=0):
    script = tmp_path / 'tasks'
    script.write_text('#!/usr/bin/env python3\nimport json, sys, time\n'
                      f'time.sleep({sleep})\n'
                      f'claims, parked = {json.dumps(claims_reply)!r}, {json.dumps(parked_reply)!r}\n'
                      'reply = claims if sys.argv[1] == "claims" else parked\n'
                      'sys.stdout.write(reply)\n'
                      f'sys.exit({rc})\n')
    script.chmod(0o755)
    return {'PATH': os.defpath, 'HOME': str(tmp_path), 'HQ_TASKS': str(script)}


CLAIMS_JSON = {'claims': [{'id': 'hq-a', 'session': 'S', 'host': 'h', 'pid': 7, 'live': True}]}
PARKED_JSON = {'tasks': [{'id': 'hq-b', 'park': {'next_step': NEXT, 'session': 'claude:S', 'host': 'h',
                                                 'at': '2026-12-11T18:21:35Z'}}], 'warnings': []}


def test_read_tasks_parses_both_reads(tmp_path):
    seen = parks.read_tasks(stub(tmp_path, CLAIMS_JSON, PARKED_JSON))
    assert seen.claims == (('hq-a', 'S', 'h', 7, True),)
    assert seen.parks == (('hq-b', 'claude:S', 'h', NEXT, '2026-12-11T18:21:35Z'),)
    assert parks.tasks_bin({'HQ_TASKS': '/x/tasks'}) == '/x/tasks' and parks.tasks_bin({}) == 'tasks'


def test_read_tasks_times_out_and_rejects_bad_json(tmp_path, monkeypatch):
    monkeypatch.setattr(parks, 'TASKS_TIMEOUT_S', 0.5)
    with pytest.raises(parks.TasksUnavailable):
        parks.read_tasks(stub(tmp_path, CLAIMS_JSON, PARKED_JSON, sleep=2))
    for claims_reply, parked_reply in (({'x': []}, PARKED_JSON), (CLAIMS_JSON, {'tasks': {}}), ([], PARKED_JSON)):
        with pytest.raises(parks.TasksUnavailable):
            parks.read_tasks(stub(tmp_path, claims_reply, parked_reply))
    with pytest.raises(parks.TasksUnavailable):
        parks.read_tasks(stub(tmp_path, CLAIMS_JSON, PARKED_JSON, rc=1))


def test_read_tasks_with_warnings_is_unavailable(tmp_path):
    with pytest.raises(parks.TasksUnavailable):
        parks.read_tasks(stub(tmp_path, CLAIMS_JSON, {'tasks': [], 'warnings': ['x']}))
