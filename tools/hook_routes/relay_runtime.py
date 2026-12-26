"""Run exported relay operations against one binding's pinned installation."""
import json
import os
from pathlib import Path
import pwd
import subprocess

__all__ = ["NODE", "call", "package_for", "standalone_package", "budget_payload"]


# The node every relay hook line and relay tool runs under.
NODE = Path("/usr/bin/node")


def package_for(table, version, home):
    runtime = table.runtimes[version]
    command, filename = runtime.argv(home)
    executable = Path(command)
    if not executable.is_absolute() or executable.resolve() != NODE.resolve():
        raise ValueError(f"relay hook executable {command} must resolve to {NODE}")
    return _package(Path(filename), version, runtime.commit)


def _package(script, version, commit):
    if not script.is_absolute() or not script.is_file():
        raise ValueError(f"missing relay runtime {script}")
    package = script.parent.parent
    manifest = json.loads((package / "package.json").read_bytes())
    if (manifest["name"] != "relay" or f"v{manifest['version']}" != version
            or package / manifest["bin"]["relay"] != script):
        raise ValueError(f"{script}: expected the {version} relay package bin")
    lock = package.parents[1] / "package-lock.json"
    installed = json.loads(lock.read_bytes())["packages"]["node_modules/relay"]
    if (installed["resolved"].rpartition("#")[2] != commit
            or f"v{installed['version']}" != version):
        raise ValueError(f"{lock}: installed relay identity differs from {version} at {commit}")
    return package


def standalone_package(root, home):
    pin = root / "relay"
    version = json.loads((pin / "package.json").read_bytes())["dependencies"]["relay"].rpartition("#")[2]
    lock = json.loads((pin / "package-lock.json").read_bytes())
    entry = lock["packages"]["node_modules/relay"]
    commit = entry["resolved"].rpartition("#")[2]
    if version != f"v{entry['version']}" or not commit:
        raise ValueError(f"{pin}: standalone relay package and lock disagree")
    relative = Path(version) / "node_modules/relay/bin/relay.js"
    if override := os.environ.get("RELAY_INSTALL_ROOT"):
        # The launcher accepts a relative root; resolve it against the current directory.
        script = Path(override).absolute() / relative
    else:
        installed = Path(".local/share/relay") / relative
        script = home / installed
        if not script.is_file():
            # relay/bin/relay also tries the passwd home for an overridden HOME.
            alternate = Path(pwd.getpwuid(os.getuid()).pw_dir) / installed
            if alternate.is_file():
                script = alternate
    return _package(script, version, commit)


def budget_payload(home, binding, line, data, *, tool=None):
    return dict(harness=home.harness, event=line.relay_event or binding.event, outerMs=line.outer_ms,
                config=json.loads(data), tool=tool)


# Where relay finds its state directory, and so the host contract store `qualify` reads.
_STATE_ENV = ("RELAY_STATE_DIR", "XDG_STATE_HOME")


def call(runtime: Path, op: str, payload: dict, *, timeout_s: float = 10) -> dict:
    env = {"PATH": os.defpath, "HOME": str(Path.home())}
    env |= {key: os.environ[key] for key in _STATE_ENV if key in os.environ}
    try:
        result = subprocess.run(
            [NODE, Path(__file__).with_name("relay_call.mjs"), runtime, op],
            input=json.dumps(payload), capture_output=True, text=True, timeout=timeout_s, env=env,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"relay {op} exceeded {timeout_s} seconds") from error
    if result.returncode:
        raise ValueError(f"relay {op}: {result.stderr.strip() or result.returncode}")
    return json.loads(result.stdout)
