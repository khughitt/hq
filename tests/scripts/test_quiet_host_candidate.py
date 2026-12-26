"""The inactive quiet-host projection preserves its donor outside the guard groups."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

import pytest

from hook_routes import operator, render, table

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/quiet_host_candidate.py'
GUARD = '~/.local/bin/quiet-host-guard'
TABLE = 'harnesses/hook-routes.toml'


def test_launcher_link():
    # links.toml stays unchanged until separate rollout authorization; verify the tracked launcher directly.
    required = tomllib.loads((ROOT / 'links.toml').read_text())['required']
    assert GUARD not in required
    assert os.access(ROOT / 'tools/quiet-host-guard', os.X_OK)


@pytest.fixture
def donor(tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    source = tmp_path / 'operator'
    shutil.copytree(ROOT / 'tools/fixtures/hook-routes', source)
    operator.write_render(source, operator.Render(home, ROOT))
    for name, data in render.render_live(table.load(source / TABLE, launch=ROOT), home).items():
        path = source / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    return source


def generate(donor, out, *, home=None):
    private = donor.parent / 'home'
    return subprocess.run([sys.executable, str(SCRIPT), '--home', str(home or private), '--launch', str(ROOT),
                           '--donor', str(donor), '--out', str(out)],
                          env={'HOME': str(private), 'PATH': os.defpath}, text=True, capture_output=True)


def test_projection(donor, tmp_path):
    original = (donor / TABLE).read_bytes()
    out = tmp_path / 'out'
    result = generate(donor, out)
    assert result.returncode == 0, result.stderr
    assert (donor / TABLE).read_bytes() == original
    manifest = json.loads((out / 'candidate/manifest.json').read_text())
    home = tmp_path / 'home'
    live = table.load(donor / TABLE, launch=ROOT)
    staged = table.load(out / 'staged' / TABLE, launch=ROOT)
    assert render.render_live(staged, home) == render.render_live(live, home)
    files = render.render_candidate(staged, out / 'moves.toml', home)
    assert manifest['files'] == {name: sha256(data).hexdigest() for name, data in files.items()}
    second = tmp_path / 'again'
    assert generate(donor, second).returncode == 0
    assert (out / 'candidate/manifest.json').read_bytes() == (second / 'candidate/manifest.json').read_bytes()
    for settings in live.homes.values():
        before = json.loads((donor / settings.path).read_bytes())
        after = json.loads(files[settings.path])
        if settings.harness in ('claude-code', 'codex'):
            events = ['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'SubagentStop', 'Stop']
            if settings.harness == 'claude-code':
                events.append('PostToolUseFailure')
            for event in events:
                group = {'hooks': [{'type': 'command', 'command': f'{GUARD} --harness {settings.harness} {event}',
                                    'timeout': 5}]}
                if event in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure'):
                    group['matcher'] = '*'
                before['hooks'].setdefault(event, []).append(group)
        assert after == before
    for source in live.subscriber_files.values():
        assert files[source.output] == (donor / source.output).read_bytes()
    assert all(not row['covered'] and not row['stop_backstop']
               for row in tomllib.loads((out / 'quiet-host-coverage.toml').read_text()).values())


def test_missing_events(tmp_path):
    source = tmp_path / 'minimal'
    (source / 'harnesses').mkdir(parents=True)
    (source / TABLE).write_text('[states]\n[homes.codex]\nharness = "codex"\npath = "hooks.json"\nbindings = []\n')
    home = tmp_path / 'home'
    home.mkdir()
    operator.write_render(source, operator.Render(home, ROOT))
    for name, data in render.render_live(table.load(source / TABLE), home).items():
        (source / name).write_bytes(data)
    out = tmp_path / 'out'
    result = generate(source, out)
    assert result.returncode == 0, result.stderr
    assert len(json.loads((out / 'candidate/hooks.json').read_text())['hooks']) == 6
    # The candidate is what `render candidate` writes, which records no composition.
    assert sorted(path.name for path in (out / 'candidate').iterdir()) == ['hooks.json', 'manifest.json']


@pytest.mark.parametrize('problem', ['wrong-home', 'duplicate', 'drift', 'escape', 'occupied', 'link', 'inside'])
def test_invalid_inputs(donor, tmp_path, problem):
    out = tmp_path / 'out'
    home = tmp_path / 'home'
    table_path = donor / TABLE
    if problem == 'wrong-home':
        home = tmp_path
    elif problem == 'duplicate':
        source = table.load(table_path, launch=ROOT)
        launcher = next(line.command.split()[0] for _, _, _, binding in source.bindings()
                        for line in binding.lines if '/turn-pause ' in (line.command or ''))
        table_path.write_text(table_path.read_text().replace(launcher, GUARD))
    elif problem == 'drift':
        table_path.write_text(table_path.read_text().replace('startup|resume', 'startup', 1))
    elif problem == 'escape':
        table_path.write_text(table_path.read_text().replace('harnesses/claude/settings.json', '../escape'))
    elif problem == 'occupied':
        out.mkdir()
        (out / 'keep').touch()
    elif problem == 'link':
        out.symlink_to(home)
    else:
        out = donor / 'unsafe'
    result = generate(donor, out, home=home)
    assert result.returncode != 0 and 'quiet-host candidate:' in result.stderr
    if problem == 'duplicate':
        assert 'already contains a guard' in result.stderr
    assert not (out / 'moves.toml').exists()
