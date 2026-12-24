"""Agy settings are adopted whole into the operator directory and healed after atomic saves."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parent.parent
SETTINGS = "local/harnesses/agy/settings.json"
EXAMPLE = "examples/harnesses/agy/settings.json"
APP_HOME = Path(".gemini") / "antigravity-cli"
CONFIG_HOME = Path(".gemini") / "config"

MANIFEST = f'''
[harness.agy]
home = "~/{APP_HOME}"
adopt = ["settings.json"]
anchors = ["~/{CONFIG_HOME}/skills.json"]
[harness.agy.links]
"settings.json" = "{SETTINGS}"

[harness.agy-config]
home = "~/{CONFIG_HOME}"
[harness.agy-config.links]
"skills.json" = "harnesses/agy/skills.json"
'''


def env(home):
    return {"PATH": f"{home / '.test-bin'}:{os.environ['PATH']}", "HOME": str(home), "USER": "test",
            "LC_ALL": "C.UTF-8", "XDG_CONFIG_HOME": str(home / ".config"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "PYTHONDONTWRITEBYTECODE": "1"}


def git(root, home, *args):
    return subprocess.run(["git", "-C", str(root), *args], env=env(home), check=True, text=True,
                          capture_output=True)


def pgrep(home, *, running):
    """A pgrep that reports agy running (exit 0) or not (exit 1)."""
    script = home / ".test-bin/pgrep"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("#!/bin/sh\necho 4242\nexit 0\n" if running else "#!/bin/sh\nexit 1\n")
    script.chmod(0o755)


@pytest.fixture
def host(tmp_path):
    """A checkout with the Agy groups and an operator copy of the settings, and a home with both Agy homes."""
    root, home = tmp_path / "checkout", tmp_path / "home"
    root.mkdir()
    git(root, tmp_path, "init", "-q")
    assert Path(git(root, tmp_path, "rev-parse", "--show-toplevel").stdout.strip()) == root.resolve()
    assert Path(git(root, tmp_path, "rev-parse", "--absolute-git-dir").stdout.strip()).is_relative_to(root.resolve())
    for path in ("tools/harness-links", "tools/home_links/__init__.py", "tools/home_links/checkouts.py",
                 "tools/home_links/manifest.py",
                 ".githooks/harness-state-refresh", "harnesses/agy/hook", EXAMPLE):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CHECKOUT / path, root / path)
    (root / "links.toml").write_text(MANIFEST)
    (root / "harnesses/agy/skills.json").write_text('{"entries": []}\n')
    (root / ".gitignore").write_text("local/\n")
    git(root, tmp_path, "add", "-A")
    git(root, tmp_path, "commit", "-qm", "init")
    (root / SETTINGS).parent.mkdir(parents=True)
    shutil.copy2(root / EXAMPLE, root / SETTINGS)
    (home / APP_HOME).mkdir(parents=True)
    (home / CONFIG_HOME).mkdir(parents=True)
    pgrep(home, running=False)
    return root, home


def links(root, home, *args):
    return subprocess.run([sys.executable, str(root / "tools/harness-links"), *args], env=env(home),
                          text=True, capture_output=True)


def save_atomically(path, data):
    """Agy's save: write a temporary file, then replace the link with it."""
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(data)
    os.replace(temporary, path)


SAVED = json.dumps({"model": "picked", "showFeedbackSurvey": False}, indent=2) + "\n"


def linked(root, home):
    applied = links(root, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    return home / APP_HOME / "settings.json"


def test_heal_after_atomic_save(host):
    root, home = host
    link = linked(root, home)
    save_atomically(link, SAVED)
    assert not link.is_symlink()
    done = subprocess.run([str(root / "harnesses/agy/hook"), "PreToolUse"], input="{}", env=env(home),
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stderr
    assert link.is_symlink() and link.resolve() == (root / SETTINGS).resolve()
    assert (root / SETTINGS).read_text() == SAVED


@pytest.mark.parametrize("anchor_state", ["absent", "foreign"])
def test_heal_without_anchor_into_this_checkout_leaves_file(host, tmp_path, anchor_state):
    root, home = host
    link = linked(root, home)
    anchor = home / CONFIG_HOME / "skills.json"
    anchor.unlink()
    if anchor_state == "foreign":
        foreign = tmp_path / "other-checkout/skills.json"
        foreign.parent.mkdir()
        foreign.write_text("{}\n")
        anchor.symlink_to(foreign)
    before = (root / SETTINGS).read_bytes()
    save_atomically(link, SAVED)
    healed = links(root, home, "--heal")
    assert healed.returncode == 0, healed.stderr
    assert "no anchor" in healed.stderr
    assert not link.is_symlink() and link.read_text() == SAVED
    assert (root / SETTINGS).read_bytes() == before


def test_heal_refuses_an_unparsable_file(host):
    root, home = host
    link = linked(root, home)
    before = (root / SETTINGS).read_bytes()
    save_atomically(link, "{corrupt\n")
    healed = links(root, home, "--heal")
    assert healed.returncode == 1
    assert "does not parse" in healed.stderr
    assert link.read_text() == "{corrupt\n" and (root / SETTINGS).read_bytes() == before


@pytest.mark.parametrize("target", ["absent", "example"])
def test_first_run_adopts_into_absent_or_example_target(host, target):
    root, home = host
    if target == "absent":
        (root / SETTINGS).unlink()
    first = home / APP_HOME / "settings.json"
    first.write_text(SAVED)
    applied = links(root, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert first.is_symlink() and (root / SETTINGS).read_text() == SAVED
    assert (home / CONFIG_HOME / "skills.json").is_symlink()


def test_first_run_refuses_divergent_target(host):
    root, home = host
    (root / SETTINGS).write_text('{"theme": "mine"}\n')
    first = home / APP_HOME / "settings.json"
    first.write_text(SAVED)
    applied = links(root, home, "--apply")
    assert applied.returncode == 1
    assert "already holds other settings" in applied.stderr
    assert first.read_text() == SAVED and (root / SETTINGS).read_text() == '{"theme": "mine"}\n'
    assert not (home / CONFIG_HOME / "skills.json").exists()


def test_first_run_refuses_existing_anchor_path(host):
    root, home = host
    (home / CONFIG_HOME / "skills.json").write_text("{}\n")
    first = home / APP_HOME / "settings.json"
    first.write_text(SAVED)
    before = (root / SETTINGS).read_bytes()
    applied = links(root, home, "--apply")
    assert applied.returncode == 1
    assert first.read_text() == SAVED and (root / SETTINGS).read_bytes() == before


def test_first_run_refuses_running_agy(host):
    root, home = host
    pgrep(home, running=True)
    first = home / APP_HOME / "settings.json"
    first.write_text(SAVED)
    before = (root / SETTINGS).read_bytes()
    applied = links(root, home, "--apply")
    assert applied.returncode == 1
    assert "agy is running" in applied.stderr
    assert first.read_text() == SAVED and (root / SETTINGS).read_bytes() == before
    assert not (home / CONFIG_HOME / "skills.json").exists()


def test_refresh_is_heal_only(host):
    root, home = host
    linked(root, home)
    (root / "harnesses/agy/skills.json").write_text('{"entries": [1]}\n')
    index = git(root, home, "ls-files", "--stage").stdout
    done = subprocess.run([str(root / ".githooks/harness-state-refresh")], input='{"hook_event_name":"Stop"}',
                          env=env(home), cwd=home, text=True, capture_output=True)
    assert done.returncode == 0, done.stderr
    assert git(root, home, "ls-files", "--stage").stdout == index
    assert git(root, home, "diff", "--cached", "--name-only").stdout == ""


def test_refresh_never_exits_2_on_a_broken_overlay(host):
    """Claude Code reads exit 2 from a Stop hook as 'do not stop': the refresh reports, never blocks."""
    root, home = host
    linked(root, home)
    (root / "local/links.toml").write_text("not = [valid toml\n")
    done = subprocess.run([str(root / ".githooks/harness-state-refresh")], input="{}", env=env(home),
                          cwd=home, text=True, capture_output=True)
    assert done.returncode == 1, (done.returncode, done.stderr)
    assert "harness-links" in done.stderr


def test_heal_reads_no_project_registry(host):
    """The heal touches only adopted links into this checkout: a project target elsewhere is not resolved."""
    root, home = host
    link = linked(root, home)
    (root / "local/links.toml").write_text('[required]\n"~/.extra" = "someproject:file"\n')
    tasks = home / ".test-bin/tasks"
    tasks.write_text("#!/bin/sh\nexit 3\n")
    tasks.chmod(0o755)
    save_atomically(link, SAVED)
    healed = links(root, home, "--heal")
    assert healed.returncode == 0, healed.stderr
    assert link.is_symlink() and (root / SETTINGS).read_text() == SAVED
