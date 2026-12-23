"""Tracked subscribers and the private, non-destructive host install recipe."""
from hashlib import sha256
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path


CHECKOUT = Path(__file__).resolve().parent.parent
FIXTURE = CHECKOUT / "tools/fixtures/hook-routes"
TEMPLATE = FIXTURE / "relay" / "subscribers.template.json"
# The live binding keeps its approved deployment across standalone CLI upgrades.
LIVE_VERSION = "v0.5.0"


def deployed_file(home):
    contents = TEMPLATE.read_bytes().replace(b"@HOME@", os.fsencode(home))
    address = f"{LIVE_VERSION}-{sha256(contents).hexdigest()[:12]}"
    return home / ".config" / "relay" / address / "relay" / "subscribers.json"


def operator_checkout(home):
    """A checkout whose operator table is a copy of the tracked one, rendered for home."""
    checkout = home / "checkout"
    if not checkout.exists():
        (checkout / "local/harnesses").mkdir(parents=True)
        shutil.copy(CHECKOUT / "justfile", checkout)
        shutil.copytree(CHECKOUT / "tools/hook_routes", checkout / "tools/hook_routes",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(CHECKOUT / "tools/home_links", checkout / "tools/home_links",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(CHECKOUT / "tools/hook-routes", checkout / "tools")
        shutil.copy(CHECKOUT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml", checkout / "local/harnesses")
        (checkout / "local/render.toml").write_text(
            f"home = {json.dumps(str(home))}\nlaunch = {json.dumps(str(CHECKOUT))}\n")
    return checkout


def install(home, *, force=False):
    return subprocess.run(
        ["/usr/bin/just", "relay-subscribers"],
        cwd=operator_checkout(home),
        env={"PATH": os.defpath, "HOME": str(home), "FORCE": "1" if force else "0"},
        capture_output=True,
        text=True,
    )


def test_template_renders_home():
    result = subprocess.run(
        ["/bin/sh", "-c", 'sed "s|@HOME@|$HOME|g" relay/subscribers.template.json'],
        cwd=FIXTURE,
        env={"PATH": os.defpath, "HOME": "/h"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "@HOME@" not in result.stdout
    subscribers = json.loads(result.stdout)["subscribers"]
    assert [entry["argv"] for entry in subscribers] == [
        ["env", "/h/d/peer-c/bin/familiar", "observe"]] * 5


def test_template_matches_the_table():
    config = json.loads(TEMPLATE.read_text())
    assert config["schema"] == 2
    familiar = ["env", "@HOME@/d/peer-c/bin/familiar", "observe"]
    assert config["subscribers"] == [
        {
            "name": "familiar", "role": "observer", "registry": "snapshot",
            "harnesses": ["claude-code", "codex"],
            "kinds": ["session-start", "prompt", "before-tool", "activity", "idle",
                      "needs-input", "needs-approval", "turn-end", "turn-error", "reconcile"],
            "privateFields": [{"nativeEvent": "Stop", "fields": ["backgroundTasks"]}],
            "argv": familiar, "timeoutMs": 2000,
        },
        {
            "name": "familiar-codex-workers", "role": "observer", "registry": "snapshot",
            "harnesses": ["codex"], "kinds": ["child-start", "child-stop"],
            "argv": familiar, "timeoutMs": 2000,
        },
        {
            "name": "familiar-opencode", "role": "observer", "registry": "snapshot",
            "harnesses": ["opencode"],
            "kinds": ["session-start", "activity", "idle", "needs-approval",
                      "turn-error", "session-end"],
            "argv": familiar, "timeoutMs": 1000,
        },
        {
            "name": "familiar-teardown", "role": "observer", "registry": "snapshot",
            "harnesses": ["claude-code"], "kinds": ["session-end"],
            "argv": familiar, "timeoutMs": 400,
        },
        # No Codex session-end observer: relay 0.5.0's budget leaves 800 ms of Codex's 3 s
        # SessionEnd cap, below any subscriber's need.
        {
            "name": "familiar-agy", "role": "observer", "registry": "snapshot",
            "harnesses": ["agy"],
            "kinds": ["session-start", "before-tool", "turn-end"],
            "argv": familiar, "timeoutMs": 2000,
        },
    ]


def test_recipe_installs_private_modes(tmp_path):
    result = install(tmp_path)
    assert result.returncode == 0, result.stderr
    dest = deployed_file(tmp_path)
    expected = TEMPLATE.read_text().replace("@HOME@", str(tmp_path))
    assert dest.read_text() == expected
    assert stat.S_IMODE(dest.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(dest.parent.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(dest.parent.parent.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    result = install(tmp_path)
    assert result.returncode == 0, result.stderr
    assert dest.read_text() == expected


def test_recipe_refuses_a_different_file(tmp_path):
    dest = deployed_file(tmp_path)
    dest.parent.mkdir(parents=True)
    dest.write_text("existing subscriber config\n")
    result = install(tmp_path)
    assert result.returncode != 0
    assert "refusing to overwrite" in result.stderr
    assert dest.read_text() == "existing subscriber config\n"
    result = install(tmp_path, force=True)
    assert result.returncode != 0
    assert dest.read_text() == "existing subscriber config\n"


def test_reap_executes_with_the_live_reconciliation_base(tmp_path):
    checkout = operator_checkout(tmp_path)
    cli = checkout / "tools/hook-routes"
    cli.write_text('#!/bin/sh\n[ "$1" = reconcile-base ] || exit 9\necho "$HOME/selected base"\n')
    relay = checkout / "relay/bin/relay"
    relay.parent.mkdir(parents=True)
    relay.write_text('#!/bin/sh\nprintf "%s\\n" "$XDG_CONFIG_HOME" "$@"\n')
    relay.chmod(0o700)
    ambient = str(tmp_path / "ambient")
    env = {"HOME": str(tmp_path), "PATH": os.defpath, "XDG_CONFIG_HOME": ambient}

    def reap():
        return subprocess.run(["/usr/bin/just", "relay-reap"], cwd=checkout, env=env,
                              capture_output=True, text=True)

    result = reap()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        ambient, "reap", "--subscribers", str(tmp_path / "selected base/relay/subscribers.json"),
    ]
    cli.write_text("#!/bin/sh\nexit 9\n")
    failed = reap()
    assert failed.returncode != 0
    assert not failed.stdout


def stop_operator(root, live):
    """An operator tree whose personal Claude Code Stop relay line runs `live`."""
    (root / "harnesses").mkdir(parents=True)
    (root / "relay").mkdir()
    (root / "relay/claude.json").write_text(json.dumps(live))
    (root / "relay/other.json").write_text(json.dumps({"schema": 3, "searchPath": ["/other"], "subscribers": []}))
    (root / "harnesses/hook-routes.toml").write_text("""
[subscriber_files.stop]
output = "relay/claude.json"
[subscriber_files.other]
output = "relay/other.json"
[homes.claude]
bindings = [
  { event = "SessionStart", lines = [{ subscriber_file = "other" }] },
  { event = "Stop", lines = [{ subscriber_file = "stop" }] },
  { event = "Stop", lines = [{ command = "native" }] },
]
""")
    return root


def addressed_stop_candidate(tmp_path, live):
    candidate_bin = tmp_path / "candidate" / "bin"
    candidate_bin.mkdir(parents=True)
    return candidate_bin, subprocess.run(
        ["/usr/bin/python3", str(CHECKOUT / "scripts/addressed-stop-candidate.py"), "--home", str(tmp_path),
         "--relay-bin-dir", str(candidate_bin), "--operator", str(stop_operator(tmp_path / "operator", live))],
        cwd=tmp_path, env={"PATH": os.defpath, "HOME": str(tmp_path)},
        capture_output=True, text=True,
    )


def test_addressed_stop_candidate_adds_the_guard_to_the_live_stop_composition(tmp_path):
    live = {"schema": 3, "searchPath": ["@HOME@/.local/bin", "/usr/bin"], "subscribers": [
        {"name": "familiar", "argv": ["familiar", "observe"]},
        {"name": "helper", "argv": ["env", "@HOME@/helper"]}]}
    candidate_bin, result = addressed_stop_candidate(tmp_path, live)
    assert result.returncode == 0, result.stderr
    candidate = json.loads(result.stdout)
    assert candidate["schema"] == 3
    assert candidate["searchPath"] == [str(candidate_bin), f"{tmp_path}/.local/bin", "/usr/bin"]
    assert candidate["subscribers"][:-1] == [live["subscribers"][0],
                                             {"name": "helper", "argv": ["env", f"{tmp_path}/helper"]}]
    assert candidate["subscribers"][-1] == {
        "name": "addressed-delivery", "purpose": "addressed-delivery", "role": "guard",
        "harnesses": ["claude-code"], "kinds": ["turn-end"], "nativeEvents": ["Stop"],
        "argv": ["relay", "addressed", "stop"], "timeoutMs": 750,
    }


def test_addressed_stop_candidate_refuses_a_schema_2_composition(tmp_path):
    _, result = addressed_stop_candidate(tmp_path, {"schema": 2, "subscribers": []})
    assert result.returncode == 2
    assert "schema-3 subscriber file" in result.stderr
