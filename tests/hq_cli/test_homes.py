"""`hq homes --json` schema and validation tests."""
import json
import os
import subprocess

import pytest

from sessions_testing import TOOL


def test_homes_json_lists_declared_stores_even_when_absent(tmp_path):
    user_home = tmp_path / "isolated-home"
    user_home.mkdir()
    result = subprocess.run(
        [str(TOOL), "homes", "--json"],
        cwd=tmp_path, env={"PATH": os.environ["PATH"], "HOME": str(user_home)},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    expected = {
        "claude": ("claude-code", "personal", ".claude", {"live": "projects"}),
        "claude-work": ("claude-code", "work", ".claude-work", {"live": "projects"}),
        "codex": ("codex", "personal", ".codex",
                  {"live": "sessions", "archived": "archived_sessions"}),
        "codex-work": ("codex", "work", ".codex-work",
                       {"live": "sessions", "archived": "archived_sessions"}),
        "agy": ("agy", "personal", ".gemini/antigravity-cli", {"live": "brain"}),
        "pi": ("pi", "personal", ".pi/agent", {"live": "sessions"}),
    }
    assert json.loads(result.stdout) == {
        "schema": 1,
        "homes": {
            name: {
                "harness": harness, "profile": profile, "path": str(user_home / path),
                "stores": {kind: str(user_home / path / store) for kind, store in stores.items()},
            }
            for name, (harness, profile, path, stores) in expected.items()
        },
    }


@pytest.mark.parametrize(("harness", "stores", "field"), [
    ("claude", '{ live = "projects" }', "harness"),
    ("codex", '{ live = "sessions" }', "stores"),
    ("pi", '{ live = "sessions", archived = "archived" }', "stores"),
])
def test_homes_json_rejects_invalid_declarations(tmp_path, monkeypatch, capfd, harness, stores, field):
    from hq_cli import cli, homes

    registry = tmp_path / "homes.toml"
    registry.write_text(
        f'schema = 1\n[homes.sample]\nharness = "{harness}"\n'
        f'profile = "personal"\npath = "sample"\nstores = {stores}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(homes, "REGISTRY", registry)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert cli.main(["homes", "--json"]) == 1
    output = capfd.readouterr()
    assert not output.out
    assert f"homes.sample.{field}" in output.err

