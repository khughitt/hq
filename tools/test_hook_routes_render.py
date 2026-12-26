"""The route table reproduces the tracked hook wiring and detects drift."""
from dataclasses import replace
from hashlib import sha256
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hook_routes.composition import COMPOSITION, decode, hooks_table, settings_member
from hook_routes.render import (composition, next_table, render_live, render_next, settings_files, splice_claude_hooks,
                                subscriber_bytes)
from hook_routes.table import AGY_MATCHED_EVENTS, Line, TargetSubscriberFile, load
from test_hook_routes_relay import PIN, runtime, shared_table  # noqa: F401  (runtime is a pytest fixture)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tools/fixtures/hook-routes'
TABLE = FIXTURE / 'harnesses/hook-routes.toml'
CLAUDE = 'harnesses/claude/settings.json'
CLAUDE_WORK = 'harnesses/claude/work/settings.json'
CODEX = 'harnesses/codex/hooks.json'
CODEX_WORK = 'harnesses/codex/work/hooks.json'
AGY = 'harnesses/agy/hooks.json'
SUBSCRIBERS = 'relay/subscribers.template.json'


def test_splice_preserves_noncanonical_bytes():
    prefix = '{\r\n  "z" : {"hooks": ["nested"]},\r\n  "hooks"  : '
    suffix = ',\r\n  "a": "text with a }"  \r\n}\r\n'
    before = prefix + '{ "Old":["é]"] }' + suffix
    assert splice_claude_hooks(before, {'New': []}) == prefix + '{\n    "New": []\n  }' + suffix


def test_render_reproduces_subscriber_template():
    rendered = render_live(load(TABLE), Path.home())
    assert rendered[SUBSCRIBERS] == (FIXTURE / SUBSCRIBERS).read_bytes()


def schema_3(table, search_path=('~/.local/bin', '/usr/bin')):
    """The table with a relay whose subscriber files are schema 3 behind the live runtime's name."""
    runtimes = {**table.runtimes, 'v0.5.0': replace(table.runtimes['v0.5.0'], subscriber_schema=3)}
    return replace(table, runtimes=runtimes, search_path=search_path)


def compact_profile(command):
    """The table whose first personal Claude line is this native command, and that rendered command."""
    table = schema_3(load(TABLE))
    claude = table.homes['claude']
    first = claude.bindings[0]
    line = Line(('tasks-notices',), command=command, timeout=5)
    bindings = (replace(first, lines=(line,)), *claude.bindings[1:])
    return replace(table, homes={'claude': replace(claude, bindings=bindings)}), first


def rendered_command(command, home=Path('/h'), **changes):
    table, first = compact_profile(command)
    settings = json.loads(settings_files(replace(table, **changes), home)[CLAUDE])
    return settings['hooks'][first.event][0]['hooks'][0]['command']


def test_a_native_command_takes_the_search_path_as_one_quoted_argument():
    # relay's commandWords refuses a bare '=', so the whole assignment is quoted.
    assert rendered_command('/usr/bin/env -u SECRET PATH=@SEARCH_PATH@ /usr/bin/python3 ~/hook') == (
        "/usr/bin/env -u SECRET 'PATH=/h/.local/bin:/usr/bin' /usr/bin/python3 ~/hook")


def test_a_native_command_takes_the_launch_checkout():
    assert rendered_command('@HQ@/tools/run', launch=Path('/a b')) == "'/a b'/tools/run"
    with pytest.raises(ValueError, match='no launch path'):
        rendered_command('@HQ@/tools/run')


@pytest.mark.parametrize('command, changes', [
    ('/usr/bin/env PATH=@SEARCH_PATH@ run', {'search_path': ()}),
    ('/usr/bin/env PATH=@SEARCH_PATH@:/opt/bin run', {}),
    ("/usr/bin/env 'PATH=@SEARCH_PATH@' run", {}),
    ('run --path @SEARCH_PATH@', {}),
])
def test_a_search_path_argument_the_renderer_cannot_fill_is_refused(command, changes):
    with pytest.raises(ValueError, match='SEARCH_PATH'):
        rendered_command(command, **changes)


@pytest.mark.parametrize('home, listed', [(None, '@HOME@/.local/bin'), (Path('/h'), '/h/.local/bin')])
def test_schema_3_runtime_renders_the_search_path(home, listed):
    table = shared_table()
    source = table.subscriber_files[table.reconciliation_file]
    before = json.loads(subscriber_bytes(table, source, home))
    after = json.loads(subscriber_bytes(schema_3(table), source, home))
    assert list(after) == ['schema', 'searchPath', 'subscribers']
    assert after == {**before, 'schema': 3, 'searchPath': [listed, '/usr/bin']}
    # The same list says nothing to a runtime that reads schema 2.
    assert json.loads(subscriber_bytes(replace(table, search_path=('/usr/bin',)), source, home)) == before
    assert before['schema'] == 2 and 'searchPath' not in before


def renamed(table, argv, subscriber='familiar'):
    """The reconciliation file with one selection running `argv` instead of the subscriber's own command."""
    source = table.subscriber_files[table.reconciliation_file]
    return replace(source, subscribers=tuple(
        replace(entry, argv=argv) if entry.name == subscriber else entry for entry in source.subscribers))


def test_a_selection_replaces_its_subscribers_command_in_that_file_only():
    table = schema_3(shared_table())
    source = table.subscriber_files[table.reconciliation_file]
    before = json.loads(subscriber_bytes(table, source))
    after = json.loads(subscriber_bytes(table, renamed(table, ['~/bin/familiar', 'observe'])))
    changed, = (new for old, new in zip(before['subscribers'], after['subscribers'], strict=True) if old != new)
    old, = (entry for entry in before['subscribers'] if entry['name'] == 'familiar')
    assert changed == {**old, 'argv': ['@HOME@/bin/familiar', 'observe']} and list(changed) == list(old)
    assert json.loads(subscriber_bytes(table, source)) == before


def test_a_subscriber_renders_its_purpose_and_an_empty_private_field_list(tmp_path):
    path = edited_table(tmp_path, ('[subscribers.familiar]\n', """[subscribers.addressed-context]
policy = "familiar"
role = "guard"
purpose = "addressed-delivery"
privateFields = []
argv = ["relay", "addressed", "context"]
timeoutMs = 750

[subscribers.familiar]
"""))
    table = load(path)
    source = table.subscriber_files[table.reconciliation_file]
    before = json.loads(subscriber_bytes(table, source))['subscribers']
    context = replace(source.subscribers[0], name='addressed-context', harnesses=['codex'], kinds=['before-tool'],
                      nativeEvents=['PreToolUse'], argv=None)
    *kept, added = json.loads(subscriber_bytes(table, replace(source, subscribers=(*source.subscribers, context))))['subscribers']
    # relay's mid-turn guard must say that it projects no private field; the others stay silent about it.
    assert kept == before and not any('purpose' in entry for entry in kept)
    assert added == {'name': 'addressed-context', 'role': 'guard', 'purpose': 'addressed-delivery', 'harnesses': ['codex'],
                     'kinds': ['before-tool'], 'nativeEvents': ['PreToolUse'], 'privateFields': [],
                     'argv': ['relay', 'addressed', 'context'], 'timeoutMs': 750}


@pytest.mark.parametrize('argv', ['[]', '"familiar"', '["familiar", 1]', '[""]'])
def test_a_selection_command_that_is_not_an_argument_list_is_refused(tmp_path, argv):
    path = edited_table(tmp_path, ('{ name = "familiar", harnesses', f'{{ name = "familiar", argv = {argv}, harnesses'))
    with pytest.raises(ValueError, match='familiar: argv'):
        load(path)


def proposed(table, **changes):
    """The table with Codex's UserPromptSubmit relay line proposed onto a target file, `candidate`."""
    source = table.subscriber_files[table.reconciliation_file]
    home = table.homes['codex']
    index, binding = next((i, b) for i, b in enumerate(home.bindings) if b.event == 'UserPromptSubmit' and b.lines[0].kind == 'relay')
    moved = replace(binding, next=(replace(binding.lines[0], subscriber_file='candidate', **changes),))
    bindings = (*home.bindings[:index], moved, *home.bindings[index + 1:])
    return replace(table, homes={'codex': replace(home, bindings=bindings)},
                   target_files={'candidate': TargetSubscriberFile('v0.5.0', source.subscribers)})


def test_a_target_file_keeps_its_runtimes_schema(tmp_path):
    table = proposed(schema_3(shared_table()))
    rendered = render_next(table, tmp_path)
    address, = (name for name in rendered if name.startswith('v0.5.0-'))
    data = json.loads(rendered[address])
    assert data['schema'] == 3 and data['searchPath'] == [f'{tmp_path}/.local/bin', '/usr/bin']
    assert address.startswith('v0.5.0-' + sha256(rendered[address]).hexdigest()[:12])
    command = json.loads(rendered[CODEX])['hooks']['UserPromptSubmit'][0]['hooks'][0]['command']
    assert shlex.split(command)[-2] == f'{tmp_path}/.config/relay/{address}'


def edited_table(tmp_path, *changes):
    text = TABLE.read_text()
    for before, after in changes:
        assert before in text
        text = text.replace(before, after)
    path = tmp_path / 'harnesses/hook-routes.toml'
    path.parent.mkdir(parents=True)
    path.write_text(text)
    return path


RUNTIME = '[runtimes."v0.5.0"]\n'


def declared(entries):
    """The tracked search_path line, replaced."""
    current = next(line for line in TABLE.read_text().splitlines() if line.startswith('search_path = '))
    return current, '' if entries is None else f'search_path = {json.dumps(entries)}'


def test_a_schema_3_runtime_needs_a_search_path(tmp_path):
    current, removed = declared(None)
    path = edited_table(tmp_path, (RUNTIME, RUNTIME + 'subscriber_schema = 3\n'), (current, removed))
    with pytest.raises(ValueError, match='search_path'):
        load(path)
    # Schema 2 files need none.
    path.write_text(path.read_text().replace('subscriber_schema = 3\n', ''))
    load(path)


def test_a_line_with_a_command_and_a_runtime_is_refused(tmp_path):
    # A retired agy bridge line: its command must not be dropped in favour of the relay hook.
    line = 'policies = ["relay-hooks", "familiar"], runtime = "v0.5.0", relay_kind = "turn-end"'
    path = edited_table(tmp_path, (line, 'command = "~/.local/bin/agy-hook", ' + line))
    with pytest.raises(ValueError, match='own command or a relay runtime, not both'):
        load(path)


@pytest.mark.parametrize('entries', [
    ['bin'], ['./bin'], ['$HOME/bin'], ['~'], ['~other/bin'], [''], [7],
    ['~/bin', '~/bin'], ['/usr/bin/'], ['/usr//bin'], ['//usr/bin'], ['/usr/../bin'], ['~/bin/'], ['~/../bin'], ['/a:b'],
])
def test_a_search_path_relay_would_refuse_is_refused(tmp_path, entries):
    with pytest.raises(ValueError, match='search_path'):
        load(edited_table(tmp_path, declared(entries)))


def test_a_search_path_is_distinct_once_home_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', '/h')
    path = edited_table(tmp_path, declared(['~/bin', '/h/bin']))
    with pytest.raises(ValueError, match='search_path'):
        load(path)
    monkeypatch.setenv('HOME', '/other')
    assert load(path).search_path == ('~/bin', '/h/bin')


@pytest.mark.parametrize('schema', ['1', '4', '"3"', 'true'])
def test_an_unknown_subscriber_schema_is_refused(tmp_path, schema):
    with pytest.raises(ValueError, match='subscriber_schema'):
        load(edited_table(tmp_path, (RUNTIME, f'{RUNTIME}subscriber_schema = {schema}\n')))


def test_a_path_file_cannot_bind_a_schema_3_runtime(tmp_path):
    pinned = '[subscriber_files."shared-v0.5.0-retired-guard"]\nruntime = "v0.5.0"\n'
    by_path = pinned.replace('runtime = "v0.5.0"', 'path = "~/.config/relay/v0.5.0/relay/subscribers.json"')
    load(edited_table(tmp_path / 'schema-2', (pinned, by_path)))
    path = edited_table(tmp_path / 'schema-3', (pinned, by_path), (RUNTIME, RUNTIME + 'subscriber_schema = 3\n'))
    with pytest.raises(ValueError, match='schema 3'):
        load(path)


@pytest.mark.parametrize('event', ['SessionStart', 'Stop'])
def test_an_agy_matcher_that_would_not_render_is_refused(tmp_path, event):
    # agy matches only tool events; the renderer would write the line for every start or stop.
    binding = f'[[homes.agy.bindings]]\nevent = "{event}"\nlines = '
    path = edited_table(tmp_path, (binding, binding.replace('lines', 'matcher = "startup"\nlines')))
    with pytest.raises(ValueError, match=f'homes.agy:{event}.*matcher'):
        load(path)


@pytest.fixture
def checkout(tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    repo = tmp_path / 'checkout'
    shutil.copytree(FIXTURE, repo)          # the fixture operator tree: table, records, templates
    for path, data in render_live(load(repo / 'harnesses/hook-routes.toml'), home).items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(data)
    shutil.copytree(ROOT / 'tools/hook_routes', repo / 'tools/hook_routes',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT / 'tools/home_links', repo / 'tools/home_links',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(ROOT / 'tools/hook-routes', repo / 'tools')
    return repo, home


def _tracked(repo):
    """The checkout's tracked table, launched from the checkout itself."""
    return ['--table', str(repo / 'harnesses/hook-routes.toml'), '--launch', str(repo)]


def _check(checkout):
    repo, home = checkout
    return subprocess.run([sys.executable, str(repo / 'tools/hook-routes'), *_tracked(repo), 'check'],
                          env={'PATH': os.environ['PATH'], 'HOME': str(home)},
                          cwd=repo, capture_output=True, text=True)


@pytest.fixture
def qualified_checkout(checkout, runtime):
    """The checkout with the pinned relays and fixture qualification records for its HOME.

    The tracked records bind each subscriber file's sha256 as expanded for the
    account HOME, so they cannot match the temporary HOME. These copies are
    fixture records: identical except for the configDigest of hq's build entries,
    rewritten to the digest of the file each qualified line runs under the
    temporary HOME. Admission runs on the standalone pin, read from the copied
    checkout's relay/ and installed beside the hook runtime.
    """
    repo, home = checkout
    installs = home / '.local/share/relay'
    installs.mkdir(parents=True)
    for version in ('v0.5.0', PIN):
        (installs / version).symlink_to(runtime.parents[2] / version, target_is_directory=True)
    for name in ('package.json', 'package-lock.json'):
        shutil.copy(ROOT / 'relay' / name, repo / 'relay' / name)
    records = repo / 'harnesses/qualification'
    table = load(repo / 'harnesses/hook-routes.toml')
    digests = {}
    for _, _, _, binding in table.bindings():
        for line in (line for line in binding.lines if line.kind == 'relay'):
            data = subscriber_bytes(table, table.subscriber_files[line.subscriber_file], home)
            for policy in line.policies:
                state = table.policy_state(policy, line)
                for name in state.records if state and state.kind == 'relay' else ():
                    digests.setdefault(name, set()).add(sha256(data).hexdigest())
    assert digests, 'the live table names no qualified relay line'
    for name, (digest, *conflict) in digests.items():
        assert not conflict, f'{name} would need two config digests'
        path = records / Path(name).with_suffix('.build.json')
        document = json.loads(path.read_bytes())
        for own in document['entries']:
            own['entry']['configDigest'] = digest
        path.write_text(json.dumps(document))
    return repo, home


def test_claude_check_ignores_live_keys(qualified_checkout):
    path = qualified_checkout[0] / CLAUDE
    settings = json.loads(path.read_bytes())
    settings['model'] = 'test-model'
    path.write_text(json.dumps(settings))
    result = _check(qualified_checkout)
    assert result.returncode == 0, result.stderr

    settings['hooks']['SessionStart'][0]['hooks'][0]['command'] = 'different-command'
    path.write_text(json.dumps(settings))
    result = _check(qualified_checkout)
    assert result.returncode == 1
    assert CLAUDE in result.stderr and 'SessionStart' in result.stderr


def test_promoted_preflight_refuses_settings_rendered_for_another_home(checkout):
    repo, home = checkout
    other_home = home.with_name('other-home')
    other_home.mkdir()
    result = subprocess.run([sys.executable, str(repo / 'tools/hook-routes'), *_tracked(repo), 'preflight'],
                            env={'PATH': os.defpath, 'HOME': str(other_home)},
                            cwd=repo, capture_output=True, text=True)
    assert result.returncode == 1
    assert CODEX in result.stderr and 'hook-drift' in result.stderr


def test_qualified_checkout_passes_unmodified(qualified_checkout):
    # The negative checks below rely on this baseline: only their drift fails.
    result = _check(qualified_checkout)
    assert result.returncode == 0, result.stderr


def test_check_reports_codex_drift(qualified_checkout):
    path = qualified_checkout[0] / CODEX
    settings = json.loads(path.read_bytes())
    settings['hooks']['SessionStart'].reverse()
    path.write_text(json.dumps(settings, indent=2) + '\n')
    result = _check(qualified_checkout)
    assert result.returncode == 1
    assert CODEX in result.stderr


def test_check_reports_a_missing_policy_reference(qualified_checkout):
    path = qualified_checkout[0] / 'harnesses/hook-routes.toml'
    path.write_text(path.read_text().replace('policies = ["claim-guard"]',
                                             'policies = ["unknown-policy"]'))
    result = _check(qualified_checkout)
    assert result.returncode == 1
    assert 'unknown-policy' in result.stderr


def test_check_reports_an_unexpected_claude_event(qualified_checkout):
    path = qualified_checkout[0] / CLAUDE
    settings = json.loads(path.read_bytes())
    settings['hooks']['UnknownEvent'] = None
    path.write_text(json.dumps(settings))
    result = _check(qualified_checkout)
    assert result.returncode == 1
    assert 'UnknownEvent' in result.stderr


def test_check_rejects_a_subscriber_role_override(qualified_checkout):
    root, _ = qualified_checkout
    path = root / 'harnesses/hook-routes.toml'
    path.write_text(path.read_text().replace('{ name = "familiar",',
                                             '{ name = "familiar", role = "guard",'))
    template_path = root / SUBSCRIBERS
    template = json.loads(template_path.read_bytes())
    template['subscribers'][0]['role'] = 'guard'
    template_path.write_text(json.dumps(template, indent=2) + '\n')

    result = _check(qualified_checkout)

    assert result.returncode == 1
    assert 'familiar' in result.stderr and 'role' in result.stderr


def test_ask_line_renders_relay_ask_command_and_validates_shape(tmp_path):
    from hook_routes.table import Binding, Line, RouteState

    table = shared_table()
    home = tmp_path / 'home'
    state = RouteState('ask', owner='relay-f58531', evidence='relay:docs/evidence/claude-code-answer-routes.json@2.1.332')
    pre = Binding('PreToolUse', 'AskUserQuestion', (Line(('claude-ask',), runtime='v0.7.0', ask=True, handback=True, timeout=86400),))
    post = Binding('PostToolUse', 'AskUserQuestion', (Line(('claude-ask',), runtime='v0.7.0', ask=True, timeout=10),))
    claude = replace(table.homes['claude'], bindings=(pre, post))
    configured = replace(table, states={**table.states, 'claude-ask': state}, homes={**table.homes, 'claude': claude})
    hooks = json.loads(render_live(configured, home)[CLAUDE])['hooks']
    script = f"'{home}/.local/share/relay/v0.7.0/node_modules/relay/bin/relay.js'"
    assert hooks['PreToolUse'] == [{
        'matcher': 'AskUserQuestion',
        'hooks': [{'type': 'command', 'command': f"'/usr/bin/node' {script} ask --harness claude-code --handback PreToolUse", 'timeout': 86400}],
    }]
    assert hooks['PostToolUse'] == [{
        'matcher': 'AskUserQuestion',
        'hooks': [{'type': 'command', 'command': f"'/usr/bin/node' {script} ask --harness claude-code PostToolUse", 'timeout': 10}],
    }]


ASK_ERROR = 'ask line needs Claude AskUserQuestion'
NATIVE_ERROR = 'native line needs a command'
RELAY_ERROR = 'relay line needs a known runtime and subscriber file, budget and timeout'
RELAY_LINE = 'runtime = "v0.5.0", subscriber_file = "shared-v0.5.0-retired-guard", outer_ms = 5000, timeout = 10'


@pytest.mark.parametrize(('home', 'event', 'matcher', 'fields', 'error'), [
    ('claude', 'PreToolUse', 'AskUserQuestion', 'ask = true, handback = true, timeout = 86400', None),
    ('claude', 'PostToolUse', 'AskUserQuestion', 'ask = true, timeout = 10', None),
    ('codex', 'PreToolUse', 'AskUserQuestion', 'ask = true, timeout = 86400', ASK_ERROR),
    ('claude', 'PostToolUse', 'AskUserQuestion', 'ask = true, handback = true, timeout = 10', ASK_ERROR),
    ('claude', 'PreToolUse', '*', 'ask = true, timeout = 86400', ASK_ERROR),
    ('claude', 'PreToolUse', 'AskUserQuestion', 'ask = true', ASK_ERROR),
    ('claude', 'PreToolUse', 'AskUserQuestion', 'ask = true, timeout = 10, command = "echo"', ASK_ERROR),
    ('claude', 'PreToolUse', 'AskUserQuestion', 'command = "echo", handback = true', 'handback requires an ask line'),
    ('claude', 'PreToolUse', 'AskUserQuestion', 'command = "echo", subscriber_file = "live"', NATIVE_ERROR),
    ('claude', 'PreToolUse', 'AskUserQuestion', 'timeout = 10', NATIVE_ERROR),
    ('claude', 'PreToolUse', '*', RELAY_LINE, None),
    ('claude', 'PreToolUse', '*', RELAY_LINE.replace('"v0.5.0"', '"v9.9.9"'), RELAY_ERROR),
    ('claude', 'PreToolUse', '*', RELAY_LINE.replace('-retired-guard', '-absent'), RELAY_ERROR),
    ('claude', 'PreToolUse', '*', RELAY_LINE.replace('outer_ms = 5000, ', ''), RELAY_ERROR),
    ('claude', 'PreToolUse', '*', RELAY_LINE.replace(', timeout = 10', ''), RELAY_ERROR),
])
def test_line_shapes(tmp_path, home, event, matcher, fields, error):
    runtime = 'runtime = "v0.5.0", ' if 'ask = true' in fields else ''
    line = f'{{ policies = ["claude-ask"], {runtime}{fields} }}'
    start = re.search(rf'^\[homes\.{home}\]\n(?:.*\n)*?bindings = \[\n', TABLE.read_text(), re.M).group()
    path = edited_table(tmp_path, (start, f'{start}  {{ event = "{event}", matcher = "{matcher}", lines = [{line}] }},\n'))
    if error is None:
        load(path)
    else:
        with pytest.raises(ValueError, match=error):
            load(path)


def test_render_writes_the_composition_its_settings_follow(tmp_path):
    rendered = render_live(load(TABLE), tmp_path)
    homes = decode(rendered[COMPOSITION]).homes
    assert list(homes) == ['claude', 'claude-work', 'codex', 'codex-work', 'agy']
    for home in homes.values():
        assert json.loads(rendered[home.settings])[settings_member(home.harness)] == hooks_table(home)
    # agy reads bare hooks where it applies no matcher, and groups on its tool events.
    agy = hooks_table(homes['agy'])
    assert agy.pop('enabled') is True and {'SessionStart', 'PreToolUse'} <= agy.keys()
    for event, entries in agy.items():
        assert all(('hooks' in entry) == (event in AGY_MATCHED_EVENTS) for entry in entries)
        assert all(('command' in entry) != (event in AGY_MATCHED_EVENTS) for entry in entries)
    # A proposed cutover's review directory holds settings and subscriber files only.
    assert COMPOSITION not in render_next(load(TABLE), tmp_path)


def test_a_proposed_cutover_wires_what_its_review_settings_hold(tmp_path):
    table = proposed(schema_3(shared_table()), timeout=601)
    rendered = render_next(table, tmp_path)
    address, = (name for name in rendered if name.startswith('v0.5.0-'))

    def relayed(wiring):
        return [(line.timeout, line.relay.address, line.relay.configDigest)
                for binding in wiring.homes['codex'].bindings if binding.event == 'UserPromptSubmit'
                for line in binding.lines if line.relay is not None]

    target = composition(next_table(table, tmp_path), tmp_path)
    assert json.loads(rendered[CODEX])['hooks'] == hooks_table(target.homes['codex'])
    assert (601, address, sha256(rendered[address]).hexdigest()) in relayed(target)
    # The table's own composition is still the live one.
    assert 601 not in [timeout for timeout, _, _ in relayed(composition(table, tmp_path))]


def test_a_table_cannot_name_the_composition_as_an_output(tmp_path):
    table = shared_table()
    name, source = next(iter(table.subscriber_files.items()))
    table = replace(table, subscriber_files={**table.subscriber_files, name: replace(source, output=COMPOSITION)})
    with pytest.raises(ValueError, match="the render's own description"):
        render_live(table, tmp_path)


def test_check_refuses_a_stale_composition_file(qualified_checkout):
    path = qualified_checkout[0] / COMPOSITION
    wiring = json.loads(path.read_bytes())
    wiring['homes']['agy']['bindings'][0]['lines'][0]['policies'].append('another-policy')
    path.write_text(json.dumps(wiring))
    result = _check(qualified_checkout)
    assert result.returncode == 1
    assert f'{COMPOSITION}: hook-drift: differs from the route table' in result.stderr

    path.unlink()
    result = _check(qualified_checkout)
    assert result.returncode == 1
    assert f'{COMPOSITION}: settings-read' in result.stderr
