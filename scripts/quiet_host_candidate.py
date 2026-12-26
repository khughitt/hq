#!/usr/bin/env python3
"""Prepare a private, inactive guard composition from a rendered operator snapshot."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))

from hook_routes import operator, render, rules, table  # noqa: E402
from hook_routes.composition import COMPOSITION  # noqa: E402

TABLE = 'harnesses/hook-routes.toml'
GUARD = '~/.local/bin/quiet-host-guard'
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'PostToolUseFailure',
          'SubagentStop', 'Stop')
HOMES = {'claude': 'claude-code', 'claude-work': 'claude-code', 'codex': 'codex', 'codex-work': 'codex'}
STATE = 'states = { quiet-host = { state = "native", owner = "hq-50b5f3", reason = "Enforce host holds" } }'


def _append(text, name, additions):
    """Limit edits to the operator's inline array format. Reparse and check the projection below."""
    section = re.search(rf'(?m)^\[homes\.{re.escape(name)}\]\s*$', text)
    if not section:
        raise ValueError(f'unsupported home header for {name}')
    start = section.end()
    end = text.find('\n[', start)
    body = text[start:end if end != -1 else None]
    match = re.search(r'(?ms)^bindings\s*=\s*\[(.*?)\]\s*\Z', body)
    if not match:
        raise ValueError(f'expected final bindings array in {name}')
    pos = start + match.end(1)
    old = match[1].rstrip()
    comma = ',' if old and not old.endswith(',') else ''
    return text[:pos].rstrip() + comma + '\n' + ''.join(additions) + text[pos:]


def _tables(source, text):
    staged = promoted = text
    moves = []
    for name, settings in source.homes.items():
        if settings.harness == 'agy':
            continue
        if HOMES.get(name) != settings.harness:
            raise ValueError(f'unexpected home {name}')
        empty, full = [], []
        for event in EVENTS:
            if event == 'PostToolUseFailure' and settings.harness == 'codex':
                continue
            matcher = ', matcher = "*"' if 'ToolUse' in event else ''
            command = f'{GUARD} --harness {settings.harness} {event}'
            lines = f'[{{ policies = ["quiet-host"], command = "{command}", timeout = 5, {STATE} }}]'
            prefix = f'  {{ event = "{event}"{matcher}, lines = '
            moves.append(f'[[moves]]\nhome = "{name}"\nbinding = {len(settings.bindings) + len(empty)}\n'
                         f'lines = {lines}\n')
            empty.append(prefix + '[] },\n')
            full.append(prefix + lines + ' },\n')
        staged = _append(staged, name, empty)
        promoted = _append(promoted, name, full)
    if not moves:
        raise ValueError('no eligible homes')
    return staged, promoted, '\n'.join(moves)


def _write(root, name, data):
    path = root / name
    if not path.resolve().is_relative_to(root) or '..' in Path(name).parts or Path(name).is_absolute():
        raise ValueError('unsafe output path')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as stream:
        stream.write(data)


def _review_files(source, home):
    """A table's live render as a candidate render holds it: without the composition record."""
    files = render.render_live(source, home)
    del files[COMPOSITION]
    return files


def _generate(donor, out, launch, home):
    if not all(p.is_absolute() for p in (donor, out, launch, home)):
        raise ValueError('use absolute paths')
    if out.is_symlink() or out.resolve().is_relative_to(donor.resolve()):
        raise ValueError('destination must be separate from donor and cannot be a symlink')
    out = out.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError('destination must be empty')
    if operator.read_render(donor) != operator.Render(home, launch):
        raise ValueError('wrong home or launch for this donor')
    source = table.load(donor / TABLE, launch=launch)
    if any(binding.next is not None or any('quiet-host' in line.policies or 'quiet-host-guard' in (line.command or '')
                                          for line in binding.lines)
           for _, _, _, binding in source.bindings()):
        raise ValueError('donor already contains a guard or pending move')
    problems = rules.validate(source, home=home, records=False) + render.check_live(source, home)
    if problems:
        raise ValueError(f'invalid donor: {problems[0]}')
    live = render.render_live(source, home)
    staged, promoted, moves = _tables(source, (donor / TABLE).read_text())
    for label, text in [('staged', staged), ('promoted', promoted)]:
        _write(out / label, TABLE, text.encode())
        for settings in source.homes.values():
            if settings.harness == 'claude-code':
                _write(out / label, settings.path, (donor / settings.path).read_bytes())
    _write(out, 'moves.toml', moves.encode())
    inputs = table.load(out / 'staged' / TABLE, launch=launch)
    final = table.load(out / 'promoted' / TABLE, launch=launch)
    if render.render_live(inputs, home) != live:
        raise ValueError('staged live projection differs from donor')
    target = table.load_candidate(inputs, out / 'moves.toml')
    inherited = set(rules.checkout_path_findings(source, home=home))
    for variant in (target, final):
        if set(rules.checkout_path_findings(variant, home=home)) - inherited:
            raise ValueError('new checkout path')
    files = render.render_candidate(inputs, out / 'moves.toml', home)
    if files != _review_files(final, home) or files.keys() != _review_files(source, home).keys():
        raise ValueError('promotion changed the candidate')
    for name, data in files.items():
        _write(out / 'candidate', name, data)
    manifest = dict(kind='candidate', files={k: sha256(v).hexdigest() for k, v in sorted(files.items())})
    _write(out / 'candidate', 'manifest.json', (json.dumps(manifest, indent=2) + '\n').encode())
    _write(out, 'quiet-host-coverage.toml', (ROOT / 'examples/harnesses/quiet-host-coverage.toml').read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('donor', 'out', 'launch', 'home'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        _generate(**vars(args))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(f'quiet-host candidate: {error}')


if __name__ == '__main__':
    main()
