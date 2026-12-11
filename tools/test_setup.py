"""just setup seeds an operator directory from examples/ and never overwrites what is there."""
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[1]
EXAMPLES = ("claude/settings.json", "codex/config.toml", "agy/settings.json", "pi/settings.json", "hook-routes.toml",
            "quiet-host-coverage.toml", "strong-hold-coverage.toml")
OUTPUTS = ("harnesses/claude/settings.json", "harnesses/codex/hooks.json", "harnesses/agy/hooks.json")
CODEX_HOME = "." + "codex"


def env(home, *, path="/usr/bin:/bin"):
    """No tasks or lore on PATH: the default path needs neither."""
    return {"PATH": path, "HOME": str(home), "USER": "test", "LANG": "C.UTF-8",
            "XDG_CONFIG_HOME": str(home / ".config"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid", "PYTHONDONTWRITEBYTECODE": "1"}


def git(repo, home, *args):
    return subprocess.run(["git", "-C", str(repo), *args], env=env(home), check=True, text=True,
                          capture_output=True).stdout


@pytest.fixture(scope="module")
def candidate(tmp_path_factory):
    """The candidate tree, uncommitted changes included: every path git would add."""
    root = tmp_path_factory.mktemp("candidate") / "hq"
    listed = subprocess.run(["git", "-C", str(CHECKOUT), "ls-files", "-co", "--exclude-standard", "-z"],
                            check=True, capture_output=True).stdout.decode().split("\0")
    for rel in filter(None, listed):
        source, dest = CHECKOUT / rel, root / rel
        if not source.is_symlink() and not source.exists():
            continue  # deleted in the working tree
        dest.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            dest.symlink_to(os.readlink(source))
        else:
            shutil.copy2(source, dest)
    return root


@pytest.fixture
def world(tmp_path, candidate):
    """A fresh checkout of the candidate outside HOME, committed under a fixture identity."""
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "elsewhere" / "hq"
    shutil.copytree(candidate, root, symlinks=True)
    git(root, home, "init", "-q", "-b", "main")
    assert Path(git(root, home, "rev-parse", "--show-toplevel").strip()) == root.resolve()
    assert Path(git(root, home, "rev-parse", "--absolute-git-dir").strip()).is_relative_to(root.resolve())
    git(root, home, "add", "-A")
    git(root, home, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture")
    return root, home


def setup(root, home):
    return subprocess.run(["just", "setup"], cwd=root, env=env(home), text=True, capture_output=True)


def just(root, home, *args):
    return subprocess.run(["just", *args], cwd=root, env=env(home), text=True, capture_output=True)


def test_setup_seeds_absent_files_only(world):
    root, home = world
    assert setup(root, home).returncode == 0
    edited = root / "local/harnesses/codex/config.toml"
    edited.write_text('personality = "mine"\n')
    second = setup(root, home)
    assert second.returncode == 0, second.stderr
    assert edited.read_text() == 'personality = "mine"\n'
    for example in EXAMPLES:
        assert (root / "local/harnesses" / example).is_file()


def test_setup_missing_example_fails_naming_it(world):
    root, home = world
    (root / "examples/harnesses/pi/settings.json").unlink()
    result = setup(root, home)
    assert result.returncode == 1
    assert "examples/harnesses/pi/settings.json" in result.stderr


def test_setup_inits_local_repo_with_hook_path(world):
    root, home = world
    assert setup(root, home).returncode == 0
    local = root / "local"
    assert Path(git(local, home, "rev-parse", "--show-toplevel").strip()) == local.resolve()
    assert Path(git(local, home, "rev-parse", "--absolute-git-dir").strip()).is_relative_to(local.resolve())
    assert git(local, home, "config", "--get", "core.hooksPath").strip() == "../.githooks/local"


def test_setup_refuses_parent_repo_discovery(world):
    """local/ is a plain directory inside the parent repository: setup makes it its own repository."""
    root, home = world
    (root / "local").mkdir()
    index = git(root, home, "ls-files", "--stage")
    assert setup(root, home).returncode == 0
    assert (root / "local/.git").is_dir()
    assert git(root, home, "ls-files", "--stage") == index
    assert git(root, home, "status", "--porcelain") == ""


def test_guild_example_is_opt_in(world):
    root, home = world
    assert setup(root, home).returncode == 0
    assert not (root / "local/links.toml").exists()


def test_setup_renders_fresh_outputs(world):
    root, home = world
    result = setup(root, home)
    assert result.returncode == 0, result.stderr
    for output in OUTPUTS:
        assert (root / "local" / output).is_file(), output
    assert "hooks" in json.loads((root / "local/harnesses/claude/settings.json").read_text())
    assert json.loads((root / "local/harnesses/claude/settings.json").read_text())["hooks"]
    record = (root / "local/render.toml").read_text()
    assert json.dumps(str(home)) in record and json.dumps(str(root)) in record


def _preserved(root, home):
    (root / "local/harnesses/codex").mkdir(parents=True)
    (root / "local/harnesses/claude").mkdir(parents=True)
    (root / "local/harnesses/codex/hooks.json").write_text('{"hooks": {"mine": []}}\n')
    (root / "local/harnesses/claude/settings.json").write_text('{"hooks": {}, "theme": "mine"}\n')
    return {path: (root / "local" / path).read_bytes() for path in
            ("harnesses/codex/hooks.json", "harnesses/claude/settings.json")}


def test_setup_preserves_edited_outputs_without_receipt(world):
    root, home = world
    before = _preserved(root, home)
    result = setup(root, home)
    assert result.returncode == 0, result.stderr
    for path, data in before.items():
        assert (root / "local" / path).read_bytes() == data
        assert path in result.stdout
    assert not (root / "local/render.toml").exists()


def test_preserved_output_recovery_reaches_record(world):
    root, home = world
    _preserved(root, home)
    first = setup(root, home)
    command = next(line.split("then run: ", 1)[1] for line in first.stdout.splitlines() if "then run: " in line)
    recovered = subprocess.run(shlex.split(command), cwd=root, env=env(home), text=True, capture_output=True)
    assert recovered.returncode == 0, recovered.stderr
    assert (root / "local/render.toml").is_file()
    snapshot = {path: path.read_bytes() for path in (root / "local").rglob("*")
                if path.is_file() and ".git" not in path.relative_to(root / "local").parts}
    again = setup(root, home)
    assert again.returncode == 0 and "differs" not in again.stdout
    assert snapshot == {path: path.read_bytes() for path in (root / "local").rglob("*")
                        if path.is_file() and ".git" not in path.relative_to(root / "local").parts}
    checked = just(root, home, "check-local")
    assert "ok\trender record" in checked.stdout, checked.stdout + checked.stderr


def test_setup_accepts_outputs_equal_to_render(world):
    root, home = world
    assert setup(root, home).returncode == 0
    (root / "local/render.toml").unlink()
    result = setup(root, home)
    assert result.returncode == 0, result.stderr
    assert "differs" not in result.stdout
    assert (root / "local/render.toml").is_file()


def test_setup_then_apply_with_all_base_homes(world):
    root, home = world
    for path in (".claude", CODEX_HOME, ".gemini/antigravity-cli", ".gemini/config"):
        (home / path).mkdir(parents=True)
    assert setup(root, home).returncode == 0
    applied = just(root, home, "link", "--apply")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    checked = just(root, home, "link-check")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    for link, output in ((".claude/settings.json", "harnesses/claude/settings.json"),
                         (f"{CODEX_HOME}/" + "hooks.json", "harnesses/codex/hooks.json"),
                         (".gemini/config/" + "hooks.json", "harnesses/agy/hooks.json"),
                         (".gemini/antigravity-cli/settings.json", "harnesses/agy/settings.json")):
        assert (home / link).resolve() == (root / "local" / output).resolve(), link


def test_link_check_needs_no_lore(world):
    root, home = world
    (home / ".claude").mkdir()
    assert setup(root, home).returncode == 0
    assert just(root, home, "link", "--apply").returncode == 0
    checked = just(root, home, "link-check")
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_example_hooks_run_from_fresh_checkout(world):
    """Every rendered hook runs through ~/.local/bin/ launchers with only python3, git and just on PATH,
    and survives a checkout move after re-running `just link --apply` without re-rendering."""
    root, home = world
    assert setup(root, home).returncode == 0
    assert just(root, home, "link", "--apply").returncode == 0
    assert (home / ".local/bin/turn-pause").resolve() == (root / "tools/turn-pause").resolve()
    assert (home / ".local/bin/agy-hook").resolve() == (root / "harnesses/agy/hook").resolve()

    def run_all_rendered_hooks(current_root):
        payloads = {"Stop": {"hook_event_name": "Stop", "session_id": "fixture", "cwd": str(home)},
                    "PreToolUse": {"hook_event_name": "PreToolUse", "session_id": "fixture", "cwd": str(home),
                                   "tool_name": "Bash", "tool_input": {"command": "true"}}}
        ran = 0
        for output in OUTPUTS:
            raw = (current_root / "local" / output).read_text()
            assert str(root) not in raw and str(current_root) not in raw and "@HQ@" not in raw
            events = json.loads(raw)
            events = events.get("hooks", events.get("hq", {}))
            for event, groups in events.items():
                if not isinstance(groups, list):
                    continue
                for group in groups:
                    for hook in group.get("hooks", [group]):
                        payload = payloads.get(event, {"hook_event_name": event, "session_id": "fixture",
                                                       "cwd": str(home)})
                        done = subprocess.run(["sh", "-c", hook["command"]], input=json.dumps(payload), cwd=home,
                                              env=env(home), text=True, capture_output=True, timeout=30)
                        assert done.returncode == 0, (output, event, hook["command"], done.stderr)
                        assert "Traceback" not in done.stderr, done.stderr
                        ran += 1
        return ran

    assert run_all_rendered_hooks(root) >= 3

    moved = root.parent / "moved-hq"
    root.rename(moved)
    assert just(moved, home, "link", "--apply").returncode == 0
    assert (home / ".local/bin/turn-pause").resolve() == (moved / "tools/turn-pause").resolve()
    assert (home / ".local/bin/agy-hook").resolve() == (moved / "harnesses/agy/hook").resolve()
    assert run_all_rendered_hooks(moved) >= 3
