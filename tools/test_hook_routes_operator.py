"""hook-routes reads an operator table from local/ and renders into it."""
from dataclasses import replace
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hook_routes import operator, verify
from hook_routes.deploy import deploy, live_files
from hook_routes.render import render_live
from hook_routes.table import load

ROOT = Path(__file__).resolve().parents[1]
TRACKED = ROOT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml"

NATIVE_TABLE = '''
[states.turn-pause]
state = "native"
owner = "hq"
reason = "fixture"

[states.agy-healing]
state = "native"
owner = "hq"
reason = "fixture"

[homes.claude]
harness = "claude-code"
path = "harnesses/claude/settings.json"
bindings = [
  { event = "Stop", lines = [{ policies = ["turn-pause"], command = "@HQ@/tools/turn-pause --harness claude-code Stop", timeout = 5 }] },
]

[homes.codex]
harness = "codex"
path = "harnesses/codex/hooks.json"
bindings = [
  { event = "Stop", lines = [{ policies = ["turn-pause"], command = "@HQ@/tools/turn-pause --harness codex Stop", timeout = 5 }] },
]

[homes.agy]
harness = "agy"
path = "harnesses/agy/hooks.json"

[[homes.agy.bindings]]
event = "PreToolUse"
matcher = "*"
lines = [{ policies = ["agy-healing"], command = "@HQ@/harnesses/agy/hook PreToolUse" }]
'''


LINKS = {".claude/settings.json": "harnesses/claude/settings.json",
         ".codex/hooks.json": "harnesses/codex/hooks.json",
         ".gemini/antigravity-cli/hooks.json": "harnesses/agy/hooks.json"}

FIXTURE_LINKS = """
[harness.claude]
home = "~/.claude"
[harness.claude.links]
"settings.json" = "local/harnesses/claude/settings.json"

[harness.codex]
home = "~/.codex"
[harness.codex.links]
"hooks.json" = "local/harnesses/codex/hooks.json"

[harness.agy]
home = "~/.gemini/antigravity-cli"
[harness.agy.links]
"hooks.json" = "local/harnesses/agy/hooks.json"
"""


def _env(home):
    return {"PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8"}


def _checkout(tmp_path, *, table: str | None = NATIVE_TABLE, record=None):
    """A checkout copy holding the hook-routes tool and, unless table is None, an operator table."""
    checkout = tmp_path / "checkout"
    (checkout / "tools").mkdir(parents=True)
    shutil.copy(ROOT / "tools/hook-routes", checkout / "tools")
    shutil.copy(ROOT / "tools/harness-links", checkout / "tools")
    (checkout / "links.toml").write_text(FIXTURE_LINKS)
    shutil.copytree(ROOT / "tools/hook_routes", checkout / "tools/hook_routes",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "tools/home_links", checkout / "tools/home_links",
                    ignore=shutil.ignore_patterns("__pycache__"))
    if table is not None:
        local = checkout / "local"
        (local / "harnesses/claude").mkdir(parents=True)
        (local / "harnesses/claude/settings.json").write_text('{"hooks": {}}\n')
        (local / "harnesses/hook-routes.toml").write_text(table)
        if record is not None:
            operator.write_render(local, record)
    return checkout


def _run(checkout, *args, home):
    return subprocess.run([sys.executable, str(checkout / "tools/hook-routes"), *args],
                          env=_env(home), capture_output=True, text=True)


def test_missing_operator_table_names_setup(tmp_path):
    checkout = _checkout(tmp_path, table=None)
    result = _run(checkout, "check", home=tmp_path)
    assert result.returncode == 2
    assert "just setup" in result.stderr
    assert "Traceback" not in result.stderr


def test_table_root_is_operator_dir(tmp_path):
    checkout = _checkout(tmp_path)
    table = load(checkout / "local/harnesses/hook-routes.toml")
    assert table.root == checkout / "local"
    assert table.source == ROOT


def test_render_writes_under_operator_dir(tmp_path):
    home = tmp_path / "home"
    checkout = _checkout(tmp_path)
    result = _run(checkout, "--launch", "/opt/x/hq", "render", "--home", str(home), home=home)
    assert result.returncode == 0, result.stderr
    assert "hooks" in json.loads((checkout / "local/harnesses/claude/settings.json").read_text())
    assert (checkout / "local/harnesses/codex/hooks.json").is_file()
    assert not (checkout / "harnesses").exists()


def test_hq_placeholder_expands_to_launch(tmp_path):
    home = tmp_path / "home"
    checkout = _checkout(tmp_path, record=operator.Render(home, Path("/opt/x/hq")))
    assert _run(checkout, "render", "--home", str(home), home=home).returncode == 0
    hooks = json.loads((checkout / "local/harnesses/codex/hooks.json").read_text())["hooks"]
    assert hooks["Stop"][0]["hooks"][0]["command"] == "/opt/x/hq/tools/turn-pause --harness codex Stop"
    assert _run(checkout, "--launch", "/srv/hq", "render", "--home", str(home), home=home).returncode == 0
    hooks = json.loads((checkout / "local/harnesses/codex/hooks.json").read_text())["hooks"]
    assert hooks["Stop"][0]["hooks"][0]["command"] == "/srv/hq/tools/turn-pause --harness codex Stop"


def test_render_without_launch_names_setup(tmp_path):
    checkout = _checkout(tmp_path)
    result = _run(checkout, "render", "--home", str(tmp_path), home=tmp_path)
    assert result.returncode == 2
    assert "just setup" in result.stderr and "--launch" in result.stderr


def test_render_home_mismatch_refuses(tmp_path):
    checkout = _checkout(tmp_path, record=operator.Render(Path("/home/a"), Path("/opt/hq")))
    result = _run(checkout, "render", "--home", "/home/b", home=tmp_path)
    assert result.returncode != 0
    assert "/home/a" in result.stderr and "/home/b" in result.stderr
    assert not (checkout / "local/harnesses/codex/hooks.json").exists()


def test_render_writes_record(tmp_path):
    home = tmp_path / "home"
    checkout = _checkout(tmp_path)
    assert _run(checkout, "--launch", "/opt/x/hq", "render", "--home", str(home), home=home).returncode == 0
    assert operator.read_render(checkout / "local") == operator.Render(home, Path("/opt/x/hq"))
    result = _run(checkout, "check", home=home)
    assert result.returncode == 0, result.stdout + result.stderr


def test_table_without_work_homes_validates(tmp_path):
    claude_only = NATIVE_TABLE.split("[homes.codex]")[0].replace(
        '[states.agy-healing]\nstate = "native"\nowner = "hq"\nreason = "fixture"\n', "")
    checkout = _checkout(tmp_path, table=claude_only)
    result = _run(checkout, "--launch", "/opt/hq", "validate", home=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_table_without_relay_sections_validates(tmp_path):
    checkout = _checkout(tmp_path)
    table = load(checkout / "local/harnesses/hook-routes.toml", launch=Path("/opt/hq"))
    assert table.reconciliation_file is None and table.subscriber_files == {}
    orphan = NATIVE_TABLE + '''
[runtimes."v0.9.0"]
command = "node"
script = "~/.local/share/relay/v0.9.0/node_modules/relay/bin/relay.js"
commit = "0000000000000000000000000000000000000000"
subscriber_schema = 2

[subscriber_files.only]
runtime = "v0.9.0"
output = "relay/subscribers.only.template.json"
subscribers = []
'''
    (checkout / "local/harnesses/hook-routes.toml").write_text(orphan)
    with pytest.raises(ValueError, match="reconciliation_file"):
        load(checkout / "local/harnesses/hook-routes.toml")


@pytest.mark.parametrize("command", [
    ["validate"], ["render"], ["check"], ["deploy", "live"], ["preflight"], ["status"], ["verify-live"],
])
def test_native_only_table_through_every_command(tmp_path, command):
    home = tmp_path / "home"
    checkout = _checkout(tmp_path)
    # The launch path is this worktree, so preflight finds the hooks the table names.
    assert _run(checkout, "--launch", str(ROOT), "render", "--home", str(home), home=home).returncode == 0
    if command == ["verify-live"]:
        for link, output in LINKS.items():
            (home / link).parent.mkdir(parents=True, exist_ok=True)
            (home / link).symlink_to(checkout / "local" / output)
    result = _run(checkout, *command, home=home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_source_reads_tool_tree(tmp_path, monkeypatch):
    from hook_routes import equivalence, preflight
    seen = []
    monkeypatch.setattr(preflight, "standalone_package", lambda root, home: seen.append(root) or root)
    table = replace(load(TRACKED), root=tmp_path / "operator", launch=tmp_path / "launch")
    preflight.run(table, home=tmp_path, path_env="", next_dir=None)
    assert seen == [ROOT]
    copied = []
    monkeypatch.setattr(equivalence, "_copy", lambda source, dest: copied.append(source))
    equivalence._copy_hq(table, tmp_path / "dest")
    assert copied and all(path.is_relative_to(ROOT) for path in copied)


def _linked_operator(tmp_path):
    """The tracked table rendered and deployed into a temporary operator dir and home."""
    root, home = tmp_path / "local", tmp_path / "home"
    for path in ("harnesses/claude/settings.json", "harnesses/claude/work/settings.json"):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "tools/fixtures/hook-routes" / path, root / path)
    table = replace(load(TRACKED), root=root)
    links = {}
    for output, data in render_live(table, home).items():
        (root / output).parent.mkdir(parents=True, exist_ok=True)
        (root / output).write_bytes(data)
        if output.endswith((".json",)) and not output.startswith("relay/"):
            link = home / "links" / output
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(root / output)
            links[output] = link
    deploy(live_files(table, home), home)
    return table, home, links


def test_verify_live_matches_deployed_payloads(tmp_path):
    table, home, links = _linked_operator(tmp_path)
    assert verify.verify_live(table, home, links) == []
    deployed = sorted((home / ".config/relay").rglob("subscribers.json"))[0]
    deployed.write_bytes(deployed.read_bytes().replace(b"{", b"{ ", 1))
    findings = verify.verify_live(table, home, links)
    assert [finding.where for finding in findings] == [str(deployed.relative_to(home / ".config/relay"))]


def test_verify_live_flags_linked_settings(tmp_path):
    table, home, links = _linked_operator(tmp_path)
    codex = links["harnesses/codex/hooks.json"]
    codex.resolve().write_text(codex.read_text().replace("Stop", "Stop ", 1))
    findings = verify.verify_live(table, home, links)
    assert [finding.where for finding in findings] == ["harnesses/codex/hooks.json"]


def test_verify_live_uses_expanded_bytes(tmp_path):
    table, home, _ = _linked_operator(tmp_path)
    expected = live_files(table, home)
    assert verify.expected_payloads(table, home) == expected
    templates = {source.output for source in table.subscriber_files.values()}
    assert not templates & expected.keys()


def test_precommit_export_accepts_maintainer_bridge(tmp_path):
    export = tmp_path / "export"
    shutil.copytree(ROOT / "tools", export / "tools", ignore=shutil.ignore_patterns("__pycache__", "test_*"))
    shutil.copytree(ROOT / "harnesses", export / "harnesses")
    shutil.copytree(ROOT / "relay", export / "relay", ignore=shutil.ignore_patterns("node_modules"))
    # The maintainer's bridge stays a home-relative launcher, unchanged by this work.
    bridges = [line.command for _, home, _, binding in load(TRACKED).bindings() if home.harness == "agy"
               for line in binding.lines if line.kind == "bridge"]
    assert bridges and all(command.startswith("~/") and command.endswith("/harnesses/agy/hook") for command in bridges)
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, str(export / "tools/hook-routes"), "--table", str(export / "tools/fixtures/hook-routes/harnesses/hook-routes.toml"),
         "--launch", str(tmp_path / "elsewhere/hq"), "validate"],
        env=_env(home), capture_output=True, text=True)
    assert "bridge" not in result.stdout, result.stdout
    assert result.returncode == 0, result.stdout + result.stderr


def test_verify_live_reports_a_broken_overlay(tmp_path):
    home = tmp_path / "home"
    checkout = _checkout(tmp_path)
    assert _run(checkout, "--launch", "/opt/hq", "render", "--home", str(home), home=home).returncode == 0
    (checkout / "local/links.toml").write_text('[harness.claude.links]\n"settings.json" = "x"\n')
    result = _run(checkout, "verify-live", home=home)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr and "declared in both" in result.stderr
