"""check-local checks the live operator state; local/'s pre-commit checks only its staged bytes."""
from hashlib import sha256
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hook_routes.render import subscriber_bytes
from hook_routes.table import load
from test_setup import candidate, env, git, setup, world  # noqa: F401  (pytest fixtures)

CHECKOUT = Path(__file__).resolve().parents[1]
CODEX = "harnesses/codex/config.toml"


def _load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


tool_tests = _load("test_codex_instructions", CHECKOUT / "tools/test_codex_instructions.py")


def registry(home, lore):
    """A tasks stub on PATH whose `tasks resolve` finds only the fixture lore."""
    bin_dir = home / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "tasks"
    stub.write_text("#!/bin/sh\nprintf '%s\\n' " + "'" + json.dumps({"results": [{"input": "lore", "kind": "prefix", "status": "resolved", "prefix": "lore",
                                                                                   "checkout": str(lore)}]})
                    + "'\n")
    stub.chmod(0o755)
    return f"{bin_dir}:/usr/bin:/bin"


def stale_config():
    return 'model = "m"\ndeveloper_instructions = ""\n'


def current_config():
    return 'model = "m"\n' + tool_tests.tool.value_line(tool_tests.RENDERED)


def local_commit(root, home, *, path="/usr/bin:/bin"):
    return subprocess.run(["git", "-C", str(root / "local"), "commit", "-qm", "change"], env=env(home, path=path),
                          text=True, capture_output=True)


def hook_run(root, home, *, path="/usr/bin:/bin"):
    return subprocess.run(["git", "-C", str(root / "local"), "hook", "run", "pre-commit"],
                          env=env(home, path=path), text=True, capture_output=True)


def test_check_local_without_local_names_setup(world):
    root, home = world
    result = subprocess.run(["just", "check-local"], cwd=root, env=env(home), text=True, capture_output=True)
    assert result.returncode == 2
    assert "just setup" in result.stderr


def test_check_local_reports_one_line_per_check(world):
    root, home = world
    (home / ".claude").mkdir()
    assert setup(root, home).returncode == 0
    assert subprocess.run(["just", "link", "--apply"], cwd=root, env=env(home), capture_output=True).returncode == 0
    result = subprocess.run(["just", "check-local"], cwd=root, env=env(home), text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {line.split("\t")[0] for line in result.stdout.splitlines()} == {"ok"}
    assert "codex instructions" not in result.stdout


def test_local_hook_active_after_setup(world, tmp_path):
    root, home = world
    lore = tool_tests.make_lore(tmp_path / "lore", tool_tests.RULE_TEXT)
    path = registry(home, lore)
    assert setup(root, home).returncode == 0
    (root / "local/checks.toml").write_text("codex_instructions = true\n")
    (root / "local" / CODEX).write_text(current_config())
    git(root / "local", home, "add", "-A")
    assert hook_run(root, home, path=path).returncode == 0
    (root / "local" / CODEX).write_text(stale_config())
    git(root / "local", home, "add", CODEX)
    refused = hook_run(root, home, path=path)
    assert refused.returncode == 1
    assert "developer_instructions" in refused.stderr or "long-wait" in refused.stderr


def test_local_precommit_checks_staged_not_working(world, tmp_path):
    root, home = world
    lore = tool_tests.make_lore(tmp_path / "lore", tool_tests.RULE_TEXT)
    path = registry(home, lore)
    assert setup(root, home).returncode == 0
    (root / "local/checks.toml").write_text("codex_instructions = true\n")
    config = root / "local" / CODEX
    config.write_text(stale_config())
    git(root / "local", home, "add", "-A")
    config.write_text(current_config())
    assert local_commit(root, home, path=path).returncode == 1
    config.write_text(current_config())
    git(root / "local", home, "add", CODEX)
    config.write_text(stale_config())
    committed = local_commit(root, home, path=path)
    assert committed.returncode == 0, committed.stderr


def test_codex_instructions_check_is_opt_in(world):
    root, home = world
    assert setup(root, home).returncode == 0
    (root / "local" / CODEX).write_text(stale_config())
    git(root / "local", home, "add", "-A")
    committed = local_commit(root, home)
    assert committed.returncode == 0, committed.stderr


def test_local_validator_accepts_maintainer_table(world, tmp_path):
    """The maintainer's table, rendered for another home, passes a second tree's local pre-commit
    run from local/."""
    root, home = world
    installed = Path(os.environ.get("HQ_TEST_RELAY_ROOT", Path.home() / ".local/share/relay"))
    if not (installed / "v0.5.0/node_modules/relay/package.json").is_file():
        pytest.skip("the pinned relay runtimes are not installed")
    (home / ".local/share").mkdir(parents=True)
    (home / ".local/share/relay").symlink_to(installed)
    assert setup(root, home).returncode == 0
    local = root / "local"
    shutil.copy2(CHECKOUT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml", local / "harnesses/hook-routes.toml")
    shutil.copytree(CHECKOUT / "tools/fixtures/hook-routes/harnesses/qualification", local / "harnesses/qualification")
    # The tracked records bind digests expanded for the maintainer's home; rewrite them for this one,
    # as test_hook_routes_render's qualified_checkout does.
    table = load(local / "harnesses/hook-routes.toml")
    digests = {}
    for _, _, _, binding in table.bindings():
        for line in (line for line in binding.lines if line.kind == "relay"):
            data = subscriber_bytes(table, table.subscriber_files[line.subscriber_file], home)
            for policy in line.policies:
                state = table.policy_state(policy, line)
                for name in state.records if state and state.kind == "relay" else ():
                    digests.setdefault(name, set()).add(sha256(data).hexdigest())
    for name, (digest,) in digests.items():
        path = local / "harnesses/qualification" / Path(name).with_suffix(".build.json")
        document = json.loads(path.read_bytes())
        for own in document["entries"]:
            own["entry"]["configDigest"] = digest
        path.write_text(json.dumps(document))
    for path in ("harnesses/claude/settings.json", "harnesses/claude/work/settings.json"):
        (local / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CHECKOUT / "tools/fixtures/hook-routes" / path, local / path)
    (local / "render.toml").write_text(f'home = {json.dumps(str(home))}\nlaunch = {json.dumps(str(home / "d/hq"))}\n')
    rendered = subprocess.run([str(root / "tools/hook-routes"), "render", "--home", str(home)], cwd=root,
                              env=env(home), text=True, capture_output=True)
    assert rendered.returncode == 0, rendered.stderr
    git(local, home, "add", "-A")
    other = tmp_path / "other-tree"
    shutil.copytree(root / ".githooks", other / ".githooks")
    shutil.copytree(root / "tools", other / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(root / "relay", other / "relay")  # the standalone pin, which admits qualified routes
    done = subprocess.run([str(other / ".githooks/local/pre-commit")], cwd=local, env=env(home),
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_check_local_refuses_another_home(world, tmp_path):
    root, home = world
    assert setup(root, home).returncode == 0
    other = tmp_path / "other-home"
    other.mkdir()
    result = subprocess.run(["just", "check-local"], cwd=root, env=env(other), text=True, capture_output=True)
    assert result.returncode == 1
    line = next(line for line in result.stdout.splitlines() if line.startswith("FAIL\trender record"))
    assert str(home) in line and str(other) in line


@pytest.mark.parametrize("name", ["render.toml", "checks.toml"])
def test_check_local_reports_a_malformed_record_without_a_traceback(world, name):
    root, home = world
    assert setup(root, home).returncode == 0
    (root / "local" / name).write_text("not = [valid toml\n")
    result = subprocess.run(["just", "check-local"], cwd=root, env=env(home), text=True, capture_output=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert any(line.startswith("FAIL\t") and name in line for line in result.stdout.splitlines()), result.stdout
