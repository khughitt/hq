"""Golden compact statistics on native traffic, preservation and missing records."""
import json
from pathlib import Path
import runpy


SCRIPT = Path(__file__).resolve().parents[4] / 'harnesses/claude/scripts/compact_stats.py'


def test_aggregates_and_rendering_use_decoded_facts(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(SCRIPT.parents[3] / 'tools'))
    import harness_evidence.consumer as consumer
    stats = runpy.run_path(str(SCRIPT))
    paths = []
    decode = consumer.records
    def observed(path, harness, **options):
        paths.append((path, harness))
        yield from decode(path, harness, **options)
    monkeypatch.setattr(consumer, 'records', observed)
    session = tmp_path / 'sample.jsonl'
    call = {'type': 'tool_use', 'name': 'A', 'id': '1', 'input': 'é'}
    result = {'type': 'tool_result', 'tool_use_id': 'missing', 'content': '"'}
    rows = [{'type': 'assistant', 'uuid': 'a', 'message': {'content': [call]}},
            {'type': 'user', 'message': {'content': [result]}},
            {'uuid': 'meta', 'isSidechain': True},
            {'type': 'assistant', 'isSidechain': True, 'message': {'content': [call]}},
            {'type': 'system', 'subtype': 'compact_boundary', 'compactMetadata': {
                'preservedMessages': {'allUuids': ['a', 'gone', 'meta']}}},
            {'type': 'system', 'subtype': 'compact_boundary'}]
    session.write_text('\n'.join(map(json.dumps, rows)))
    plain = tmp_path / 'plain.jsonl'
    plain.write_text('{}')
    aggregates = stats['analyze']([session, plain])
    assert paths == [(session, 'claude-code'), (plain, 'claude-code')]
    boundaries, *counts = aggregates
    assert boundaries == [dict(session=session.name, n=n, trigger=None, pre=0, post=0,
                               dropped=0, ms=0) for n in (1, 2)]
    assert counts == [{'tool_use': 1, '<dropped-from-transcript>': 1, '<metadata-record>': 1},
                      {'A': 1}, {'A': 8}, {'<unmatched>': 4}, {0: 1, 2: 1}]
    stats['report'](*aggregates)
    report = capsys.readouterr().out
    assert report.startswith('== compactions ==  2 boundaries\n')
    assert 'boundaries per session: {0: 1, 2: 1}' in report
    assert report.splitlines()[-1].split() == ['TOTAL', '1', '3']
