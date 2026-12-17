"""relay/bin/relay against a fake pinned runtime under a temporary install root."""
import json
import os
import subprocess
import tomllib
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent
PIN = CHECKOUT / "relay"
LAUNCHER = PIN / "bin" / "relay"
PINNED_VERSION = "v0.14.0"
PINNED_COMMIT = "c78a6451bf8f559a466dbed8934e5c244491edb1"


def run(root, *args):
    return subprocess.run(
        [str(LAUNCHER), *args],
        env={"PATH": os.defpath, "HOME": str(root), "RELAY_INSTALL_ROOT": str(root)},
        capture_output=True,
        text=True,
    )


def test_lock_pins_the_release_commit():
    package = json.loads((PIN / "package.json").read_text())
    lock = json.loads((PIN / "package-lock.json").read_text())
    assert package["dependencies"]["relay"] == f"git+https://github.com/khughitt/relay.git#{PINNED_VERSION}"
    assert lock["packages"]["node_modules/relay"]["resolved"] == (
        f"git+https://github.com/khughitt/relay.git#{PINNED_COMMIT}"
    )
    table = tomllib.loads((CHECKOUT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml").read_text())
    reconcile = table["subscriber_files"][table["reconciliation_file"]]
    assert reconcile["runtime"] == PINNED_VERSION
    assert table["runtimes"][PINNED_VERSION]["commit"] == PINNED_COMMIT


def test_launcher_runs_the_pinned_runtime(tmp_path):
    runtime = tmp_path / PINNED_VERSION / "node_modules" / "relay" / "bin" / "relay.js"
    runtime.parent.mkdir(parents=True)
    runtime.write_text('console.log(process.argv.slice(2).join("\\n"));\n')
    result = run(tmp_path, "list", "--json")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["list", "--json"]


def test_launcher_refuses_a_missing_install(tmp_path):
    result = run(tmp_path, "--version")
    assert result.returncode == 127
    assert result.stderr.strip() == (
        f"relay {PINNED_VERSION} is not installed: run just relay-install in the hq checkout"
    )


def test_launcher_falls_back_to_passwd_home_when_home_is_overridden(tmp_path):
    fake_home = tmp_path / "sandbox-home"
    fake_home.mkdir()
    real_home = tmp_path / "passwd-home"
    runtime = real_home / ".local" / "share" / "relay" / PINNED_VERSION / "node_modules" / "relay" / "bin" / "relay.js"
    runtime.parent.mkdir(parents=True)
    runtime.write_text('console.log(process.argv.slice(2).join("\\n"));\n')
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    getent = stub_bin / "getent"
    getent.write_text(f"#!/bin/sh\nprintf 'fixture:x:1000:1000::%s:/bin/sh\\n' {str(real_home)!r}\n")
    getent.chmod(0o755)
    env = {"PATH": f"{stub_bin}:{os.defpath}", "HOME": str(fake_home)}

    result = subprocess.run([str(LAUNCHER), "whoami", "--json"], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["whoami", "--json"]

    # Explicit RELAY_INSTALL_ROOT stays isolated and never falls back to passwd home.
    isolated = subprocess.run(
        [str(LAUNCHER), "--version"],
        env=env | {"RELAY_INSTALL_ROOT": str(tmp_path / "empty-install")},
        capture_output=True,
        text=True,
    )
    assert isolated.returncode == 127
    assert isolated.stderr.strip() == (
        f"relay {PINNED_VERSION} is not installed: run just relay-install in the hq checkout"
    )


def test_install_recipe_allows_only_root_git_and_keeps_frozen_inputs(tmp_path):
    # The npm on PATH is whatever a version manager put first; an nvm npm 11.9 refuses
    # the direct Git dependency under --allow-git=root. The recipe must never call it.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path_npm = bin_dir / "npm"
    path_npm.write_text("#!/bin/sh\necho 'the npm on PATH was used' >&2\nexit 1\n")
    path_npm.chmod(0o755)
    npm = tmp_path / "system-npm"
    npm.write_text("""#!/usr/bin/python3
import sys
from pathlib import Path
args = sys.argv[1:]
if [arg for arg in args if arg.startswith("--allow-git")] != ["--allow-git=root"]:
    sys.exit("EALLOWGIT: direct Git dependencies require --allow-git=root")
assert args[0] == "ci", "installer must use the frozen install command"
assert "--ignore-scripts" in args, "lifecycle scripts must stay disabled"
assert "--no-fund" in args and "--no-audit" in args
prefix = Path(args[args.index("--prefix") + 1])
assert (prefix / "package.json").is_file()
assert (prefix / "package-lock.json").is_file()
(prefix / "npm-ci-finished").touch()
""")
    npm.chmod(0o755)
    install_root = tmp_path / "runtime"
    result = subprocess.run(
        ["/usr/bin/just", "relay-install"],
        cwd=CHECKOUT,
        env={"PATH": f"{bin_dir}:{os.defpath}", "HOME": str(tmp_path),
             "RELAY_INSTALL_ROOT": str(install_root), "RELAY_NPM": str(npm)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    dest = install_root / PINNED_VERSION
    assert (dest / "npm-ci-finished").exists()
    for name in ("package.json", "package-lock.json"):
        assert (dest / name).read_bytes() == (PIN / name).read_bytes()


# The frozen locks the deployed hook bindings use, vendored from the hq revisions that pinned them
# (v0.5.0 0bfce24b, v0.6.0 614907c5, v0.7.0 95089fd1) so CI reads no old commit.
VENDORED_LOCKS = {
    "v0.5.0/package.json": "de95c5f7f9a85538c467ee2f4ae18b8fa5638914d4b5b97efafa52547733603c",
    "v0.5.0/package-lock.json": "e562476730c176b1ce5d851cf2cfcd99d7fb58a3389b9819a3d46be89e24a740",
    "v0.6.0/package.json": "97b20ff40245120ff5fbf36e8b80cdecf7da46fc5956f5513d54e3b0f216ad79",
    "v0.6.0/package-lock.json": "adb2123e435db7e4c4b0ccd015faf7da00e44c593e32858cc223454ba62107cb",
    "v0.7.0/package.json": "157355051283713fc0c076893c25a412f0b9804ec2e07790a25e7e2e50cf3fda",
    "v0.7.0/package-lock.json": "ad83d3136b98d2adf7b157ff82544fde88510bc6ed380c429cffd2d1afb3671e",
}


def test_vendored_locks_match_recorded_hashes():
    from hashlib import sha256
    locks = Path(__file__).resolve().parents[1] / "relay/locks"
    found = {path.relative_to(locks).as_posix(): sha256(path.read_bytes()).hexdigest()
             for path in locks.rglob("*") if path.is_file()}
    assert found == VENDORED_LOCKS
