"""Current layout declarations."""
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_declared_layout():
    links = tomllib.loads((ROOT / 'links.toml').read_text())
    assert links['required']['~/.config/ponytail/config.json'] == 'external/ponytail/config.json'
    for old in ('claude', 'codex', 'agy', 'pi', 'ponytail'):
        assert not (ROOT / old).exists()
