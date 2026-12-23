"""The pi wrapper binds the release its rendered relay.json names, or stops pi naming that file."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from test_hook_routes_relay import installed_relay_package

EXTENSION = Path(__file__).resolve().parents[4] / "harnesses/pi/extensions/relay.ts"
NODE = shutil.which("node")
# relay binds only inside a process pi named, and finds the session through that process.
DRIVER = r'''
process.title = "pi";
const { default: extension } = await import(process.env.EXTENSION);
const handlers = {};
try {
  await extension({ on(name, handler) { handlers[name] = handler; } });
} catch (error) {
  console.log(JSON.stringify({ error: error.message }));
  process.exit(3);
}
const ctx = { cwd: process.cwd(), isIdle: () => true, sessionManager: { getSessionId: () => "session-1" } };
await handlers.session_start?.({ reason: "startup" }, ctx);
await handlers.session_shutdown?.({ reason: "quit" }, ctx);
console.log(JSON.stringify({ events: Object.keys(handlers) }));
'''
# The one name the wrapper takes from pi, which resolves its agent directory itself.
PI_PACKAGE = "export const getAgentDir = () => process.env.AGENT_DIR;"
FAKE_BINDING = '''
import { writeFileSync } from "node:fs";
export function bind(pi, options) { writeFileSync(process.env.BOUND, JSON.stringify(options)); }
'''


def run(home, **env):
    """The extension beside a stand-in pi package, under a node whose PATH holds a decoy node and the git relay reads the cwd with."""
    decoys = home / "decoys"
    decoys.mkdir(parents=True, exist_ok=True)
    (decoys / "node").write_text(f'#!/bin/sh\necho ran >> "{home}/decoy-ran"\nexit 1\n')
    (decoys / "node").chmod(0o755)
    (decoys / "git").symlink_to(shutil.which("git"))
    package = home / "node_modules/@earendil-works/pi-coding-agent"
    package.mkdir(parents=True, exist_ok=True)
    (package / "package.json").write_text('{"type": "module", "exports": "./index.js"}')
    (package / "index.js").write_text(PI_PACKAGE)
    extension = shutil.copy(EXTENSION, home / "relay.ts")
    done = subprocess.run([NODE, "--input-type=module", "-e", DRIVER], cwd=home, capture_output=True, text=True,
                          timeout=30, env={"PATH": str(decoys), "HOME": str(home), "EXTENSION": str(extension),
                               "AGENT_DIR": str(home / ".pi/agent"), **env})
    assert not (home / "decoy-ran").exists()
    return done


def config(directory, value):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "relay.json"
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    return path


def fake_release(home):
    package = home / "release/node_modules/relay"
    (package / "integrations/pi").mkdir(parents=True)
    (package / "package.json").write_text('{"type": "module"}')
    (package / "integrations/pi/index.js").write_text(FAKE_BINDING)
    return package


def test_binds_the_binary_and_file_of_the_named_release(tmp_path):
    package = fake_release(tmp_path)
    config(tmp_path / "elsewhere", {"node": "/n/node", "package": str(package), "subscribersPath": "/s/subscribers.json"})
    done = run(tmp_path, BOUND=str(tmp_path / "bound"), AGENT_DIR=str(tmp_path / "elsewhere"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads((tmp_path / "bound").read_text()) == {
        "node": "/n/node", "bin": f"{package}/bin/relay.js", "subscribersPath": "/s/subscribers.json"}


GOOD = {"node": "/n/node", "package": "/p/relay", "subscribersPath": "/s/subscribers.json"}


@pytest.mark.parametrize("value, reason", [
    (None, "ENOENT"), ("", "JSON"), ("{", "JSON"), ("null", "object"), ("[]", "node"),
    ({**GOOD, "node": "node"}, "node"), ({**GOOD, "package": 3}, "package"),
    ({key: GOOD[key] for key in ("node", "package")}, "subscribersPath"),
    (GOOD, "/p/relay"),  # an absent release
])
def test_a_missing_or_invalid_file_stops_pi_and_is_named(tmp_path, value, reason):
    path = tmp_path / ".pi/agent/relay.json"
    if value is not None:
        config(path.parent, value)
    done = run(tmp_path)
    assert done.returncode == 3, done.stdout + done.stderr
    message = json.loads(done.stdout)["error"]
    assert str(path) in message and reason in message


def test_the_pinned_release_delivers_start_and_end_to_the_observer(tmp_path):
    package = installed_relay_package()
    commands = tmp_path / "commands"
    commands.mkdir()
    observer = commands / "observe"
    observer.write_text(f'#!/bin/sh\n/usr/bin/cat >> "{tmp_path}/seen"\necho >> "{tmp_path}/seen"\n')
    observer.chmod(0o755)
    subscribers = tmp_path / "subscribers.json"
    subscribers.write_text(json.dumps({"schema": 3, "searchPath": [str(commands)], "subscribers": [
        {"name": "observer", "role": "observer", "registry": "snapshot", "harnesses": ["pi"],
         "kinds": ["session-start", "session-end"], "argv": ["observe"], "timeoutMs": 584}]}))
    subscribers.chmod(0o600)
    config(tmp_path / ".pi/agent", {"node": "/usr/bin/node", "package": str(package), "subscribersPath": str(subscribers)})
    done = run(tmp_path, XDG_STATE_HOME=str(tmp_path / "state"), RELAY_STATE_DIR=str(tmp_path / "state/relay"))
    assert done.returncode == 0, done.stdout + done.stderr
    log = tmp_path / "state/relay/pi-extension.log"
    assert not log.exists(), log.read_text()
    seen = [json.loads(line) for line in (tmp_path / "seen").read_text().splitlines() if line]
    assert [entry["event"]["kind"] for entry in seen] == ["session-start", "session-end"]
