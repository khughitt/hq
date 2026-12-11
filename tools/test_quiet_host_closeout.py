"""Closeout classification under a strong fence (plan Task 2, rulings 2, 3 and 4)."""
import pytest

from quiet_host import closeout, parks
from quiet_host.testing import U, V

CLAIMS = frozenset({'hq-aaaaaa'})


def judge(command, claims=CLAIMS, request_ids=(U,), sealed=False, harness='claude-code', tool='Bash'):
    return closeout.judge(harness, tool, {'command': command}, claims, request_ids, sealed)


def test_link_token():
    assert parks.link_token(U) == f'hold:{U}'


def test_park_with_token_on_own_claim_admitted():
    verdict = judge(f"tasks park hq-aaaaaa 'rerun the import check hold:{U}'")
    assert verdict.admit and verdict.kind == 'park' and verdict.reason is None


def test_note_and_attach_on_own_claim_are_writes():
    assert judge("tasks note hq-aaaaaa 'left at step 3'") == closeout.Verdict(True, 'write', None)
    assert judge("tasks attach hq-aaaaaa out.txt --caption c") == closeout.Verdict(True, 'write', None)


def test_park_without_token_or_on_foreign_task_refused():
    verdict = judge("tasks park hq-aaaaaa 'rerun the import check'")
    assert not verdict.admit and verdict.kind == 'park' and f'hold:{U}' in verdict.reason
    verdict = judge(f"tasks park hq-bbbbbb 'x hold:{U}'")
    assert not verdict.admit and f'run hq quiesce verify {U} first' in verdict.reason


def test_write_without_verified_claims_refused():
    for command in (f"tasks park hq-aaaaaa 'x hold:{U}'", "tasks note hq-aaaaaa y", "tasks attach hq-aaaaaa f"):
        verdict = judge(command, claims=None)
        assert not verdict.admit and 'it records the claims you may park' in verdict.reason


def test_closeout_quoted_punctuation():
    assert judge(f"tasks park hq-aaaaaa 'fix (a); then b hold:{U}'").admit
    assert judge(f'tasks park hq-aaaaaa "fix (a); then b & c hold:{U}"').admit
    for command in (f'tasks park hq-aaaaaa "cost $HOME hold:{U}"', f"tasks park hq-aaaaaa 'costs $5 hold:{U}'",
                    f"tasks park hq-aaaaaa 'x hold:{U}'; rm -rf y",
                    f"tasks park hq-aaaaaa `id` hold:{U}", "cd /x && tasks note hq-aaaaaa y",
                    f"tasks park hq-aaaaaa 'x hold:{U}' > out", f"tasks park hq-aaaaaa 'x hold:{U}' | cat",
                    f"tasks park hq-aaaaaa 'x\nhold:{U}'", f"tasks park hq-aaaaaa x hold:{U} *",
                    f"tasks park hq-aaaaaa 'unterminated hold:{U}"):
        verdict = judge(command)
        assert not verdict.admit and verdict.kind == 'covered', command
    assert 'without $ or backticks' in judge(f"tasks park hq-aaaaaa 'costs $5 hold:{U}'").reason


def test_park_under_two_fences_needs_both_tokens():
    one = judge(f"tasks park hq-aaaaaa 'rerun it hold:{U}'", request_ids=(U, V))
    assert not one.admit and f'hold:{V}' in one.reason and f'hold:{U}' not in one.reason
    assert judge(f"tasks park hq-aaaaaa 'rerun it hold:{U} hold:{V}'", request_ids=(U, V)).admit


def test_unquoted_token_and_trailing_punctuation():
    # As bash passes it, the unquoted token is a third argument, not part of the next step.
    assert not judge(f"tasks park hq-aaaaaa rerun hold:{U}").admit
    assert judge(f"tasks park hq-aaaaaa rerun-the-check-hold:{U}").admit
    assert not judge(f"tasks park hq-aaaaaa, 'x hold:{U}'").admit
    assert not judge(f"tasks note hq-aaaaaa. y").admit


def test_reads_admitted_until_sealed():
    for command in ("tasks show hq-zzzzzz", "tasks list --parked", "tasks prime --summary",
                    "tasks retained state hq-aaaaaa --all-projects"):
        assert judge(command, claims=None) == closeout.Verdict(True, 'read', None), command
        verdict = judge(command, sealed=True)
        assert not verdict.admit and verdict.kind == 'read', command
    for tool in ('Read', 'Grep', 'Glob', 'TaskStop'):
        assert closeout.judge('claude-code', tool, {}, None, (U,), False) == closeout.Verdict(True, 'read', None)
        assert not closeout.judge('claude-code', tool, {}, None, (U,), True).admit
    assert closeout.judge('codex', 'Read', {}, CLAIMS, (U,), False).kind == 'covered'


def test_sealed_refuses_closeout_writes_but_not_hold_calls():
    verdict = judge(f"tasks park hq-aaaaaa 'x hold:{U}'", sealed=True)
    assert not verdict.admit and verdict.kind == 'park' and 'end the turn' in verdict.reason
    assert judge(f"relay broadcast check {U} --revision 1", sealed=True) == closeout.Verdict(True, 'hold', None)
    assert judge(f"hq quiesce verify {U}", sealed=True).admit
    assert closeout.judge('claude-code', 'TaskOutput', {}, None, (U,), True) == closeout.Verdict(True, 'control', None)


@pytest.mark.parametrize('tool, tool_input', [
    ('Write', {'file_path': 'x'}), ('Edit', {'file_path': 'x'}), ('Agent', {'prompt': 'p'}),
    ('Bash', {'command': 'git status'}), ('Bash', {'command': 'tasks start hq-aaaaaa'}),
    ('Bash', {'command': 'tasks done hq-aaaaaa m'}), ('Bash', {'command': 'tasks'}),
    ('Bash', {'command': 'tasks retained list'}), ('Bash', {}), ('mcp__x__y', {}),
])
def test_everything_else_is_covered(tool, tool_input):
    verdict = closeout.judge('claude-code', tool, tool_input, CLAIMS, (U,), False)
    assert verdict.admit is False and verdict.kind == 'covered' and verdict.reason
