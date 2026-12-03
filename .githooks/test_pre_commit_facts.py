"""pre-commit validates the staged fact file and harness manifest as staged, not as they sit
in the working tree."""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import pytest

HOOK = Path(__file__).with_name("pre-commit")
CHECKOUT = HOOK.parent.parent


def load_hook():
    loader = importlib.machinery.SourceFileLoader("pre_commit", str(HOOK))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


# The staged example-route check: a stub that accepts only the hook's exact call.
ROUTES_OK = ("#!/usr/bin/env python3\nimport os, sys\nargs = sys.argv[1:]\n"
             "assert args[:3] == ['--table', 'examples/harnesses/hook-routes.toml', '--launch']"
             " and os.path.isabs(args[3]), args\nassert args[4:] == ['validate'], args\n")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A scratch repository holding the fact reader, the probes the shipped fact file names,
    the file, the shipped harnesses.toml, a stub route checker and one tracked note. The
    environment is rebuilt key by key: HOME, XDG_CONFIG_HOME and the global git config under
    tmp_path, and no inherited GIT_* variable."""
    root = tmp_path / "repo"
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "gitconfig").touch()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "PYTHONDONTWRITEBYTECODE": "1"}
    for key in list(os.environ):
        monkeypatch.delenv(key)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    real_run = subprocess.run

    def isolated_run(*args, **kwargs):
        if kwargs.get("env") is None:
            kwargs["env"] = dict(os.environ)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", isolated_run)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.chdir(root)
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], check=True, text=True, capture_output=True)
    git_dir = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], check=True, text=True,
                             capture_output=True)
    assert Path(top.stdout.strip()) == root.resolve()
    assert Path(git_dir.stdout.strip()).is_relative_to(root.resolve())
    facts = tomllib.loads((CHECKOUT / "facts" / "capabilities.toml").read_text())["facts"]
    probes = {fact["probe"] for fact in facts.values() if "probe" in fact}
    for name in ("tools/harness-facts", "facts/capabilities.toml", "harnesses.toml", *sorted(probes)):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(CHECKOUT / name, root / name)
    (root / "tools/hook-routes").write_text(ROUTES_OK)
    (root / "notes.md").write_text("a tracked note\n")
    subprocess.run(["git", "add", "."], check=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "base"], check=True)
    return root


def stage(root, text=None):
    path = root / "facts" / "capabilities.toml"
    if text is not None:
        path.write_text(text)
    subprocess.run(["git", "add", "facts/capabilities.toml"], cwd=root, check=True)
    return path


def portable_hook(monkeypatch):
    hook = load_hook()
    monkeypatch.setattr(hook, "docs_check", lambda: 0)
    monkeypatch.setattr(hook, "hygiene_check", lambda: pytest.fail("CI ran registry-dependent hygiene"))
    return hook


def test_ci_mode_checks_staged_facts_and_manifest(repo, monkeypatch, capsys):
    hook = portable_hook(monkeypatch)
    export, exports = hook.staged_tree, []

    def counted(directory):
        exports.append(directory)
        return export(directory)

    monkeypatch.setattr(hook, "staged_tree", counted)
    assert hook.main(["--ci"]) == 0, capsys.readouterr().err
    assert len(exports) == 1
    good = (repo / "facts/capabilities.toml").read_text()
    stage(repo, good.replace("schema = 1", "schema = 2"))
    (repo / "facts/capabilities.toml").write_text(good)
    assert hook.main(["--ci"]) == 1
    assert "schema must be 1" in capsys.readouterr().err
    stage(repo, good)
    manifest = repo / "harnesses.toml"
    manifest.write_text(manifest.read_text() + "\n[harnesses.retired.live_state]\nconfig = \"x\"\n")
    git("add", "harnesses.toml")
    assert hook.main(["--ci"]) == 1
    assert "unknown key live_state" in capsys.readouterr().err
    assert len(exports) == 3


def test_staged_tree_export_failure_strips_temporary_directory_path(repo, monkeypatch, capsys):
    hook = load_hook()
    real_git = hook.git

    def failing_git(*args, env=None):
        if "checkout-index" in args:
            prefix = next(arg.removeprefix("--prefix=") for arg in args if arg.startswith("--prefix="))
            raise subprocess.CalledProcessError(
                128, ["git", *args], stderr=f"fatal: unable to create file {prefix}facts/capabilities.toml\n"
            )
        return real_git(*args, env=env)

    monkeypatch.setattr(hook, "git", failing_git)
    assert hook.staged_checks() == 1
    err = capsys.readouterr().err
    assert "could not export the staged tree" in err
    assert "checkout-index" in err
    assert "facts/capabilities.toml" in err
    assert "staged-tree-" not in err
    assert "Traceback" not in err


@pytest.mark.parametrize("reader", ["tools/harness-facts", "tools/hook-routes"])
@pytest.mark.parametrize("operation", ["delete", "rename"])
def test_ci_mode_refuses_deleted_or_renamed_reader(repo, monkeypatch, capsys, reader, operation):
    hook = portable_hook(monkeypatch)
    if operation == "delete":
        git("rm", "-q", "--cached", reader)
    else:
        git("mv", reader, reader + "-moved")
    assert hook.main(["--ci"]) == 1
    assert reader + " is not staged" in capsys.readouterr().err


@pytest.mark.parametrize("mode,expected", [([], ["local", "hygiene", "docs", "staged"]),
                                          (["--ci"], ["local", "docs", "staged"])])
def test_mode_order_and_short_circuit(monkeypatch, mode, expected):
    hook, seen = load_hook(), []
    for label, name in (("local", "local_layer"), ("hygiene", "hygiene_check"),
                        ("docs", "docs_check"), ("staged", "staged_checks")):
        monkeypatch.setattr(hook, name, lambda label=label: seen.append(label) or 0)
    assert hook.main(mode) == 0
    assert seen == expected
    seen.clear()
    monkeypatch.setattr(hook, "docs_check", lambda: seen.append("docs") or 1)
    assert hook.main(mode) == 1
    assert seen == expected[:-1]


def test_a_broken_working_file_is_not_checked(repo):
    (repo / "facts" / "capabilities.toml").write_text("not toml at all [")
    assert load_hook().facts_check() == 0


def test_a_valid_staged_file_passes(repo, capsys):
    stage(repo)
    assert load_hook().facts_check() == 0


def test_an_invalid_staged_file_is_refused(repo, capsys):
    stage(repo, (repo / "facts" / "capabilities.toml").read_text().replace("schema = 1", "schema = 2"))
    assert load_hook().facts_check() == 1
    assert "schema must be 1" in capsys.readouterr().err


def test_the_staged_blob_is_what_is_checked(repo, capsys):
    good = (repo / "facts" / "capabilities.toml").read_text()
    stage(repo, good.replace("schema = 1", "schema = 2"))
    (repo / "facts" / "capabilities.toml").write_text(good)        # the working tree is fixed; the index is not
    assert load_hook().facts_check() == 1
    assert "may already be in HEAD" in capsys.readouterr().err


def test_facts_check_and_real_commits_follow_the_committed_index(repo, tmp_path, monkeypatch, capsys):
    good = (repo / "facts" / "capabilities.toml").read_text()
    bad = good.replace("schema = 1", "schema = 2")
    alt = tmp_path / "alternate.index"
    shutil.copyfile(repo / ".git" / "index", alt)
    with monkeypatch.context() as m:
        m.setenv("GIT_INDEX_FILE", str(alt))
        stage(repo, bad)
        (repo / "facts" / "capabilities.toml").write_text(good)
        assert "schema = 1" in subprocess.run(
            ["git", "show", ":facts/capabilities.toml"],
            env={**os.environ, "GIT_INDEX_FILE": str(repo / ".git" / "index")},
            check=True, text=True, capture_output=True,
        ).stdout
        assert load_hook().facts_check() == 1
        assert "schema must be 1" in capsys.readouterr().err

    (repo / ".githooks").mkdir(exist_ok=True)
    shutil.copy(HOOK, repo / ".githooks" / "pre-commit")
    for stub in ("tools/ops-check", "tools/ops-docs"):
        path = repo / stub
        path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
        path.chmod(0o755)
    git("config", "core.hooksPath", ".githooks")
    git("config", "commit.gpgsign", "false")
    head_before = subprocess.run(["git", "rev-parse", "HEAD"], check=True, text=True,
                                 capture_output=True).stdout.strip()

    # git commit -a builds a temporary index in GIT_INDEX_FILE while .git/index stays valid.
    (repo / "facts" / "capabilities.toml").write_text(bad)
    commit_all = subprocess.run(["git", "commit", "-a", "-m", "unstaged invalid facts"],
                                text=True, capture_output=True)
    assert commit_all.returncode != 0
    assert "schema must be 1" in commit_all.stderr
    assert subprocess.run(["git", "rev-parse", "HEAD"], check=True, text=True,
                          capture_output=True).stdout.strip() == head_before

    # git commit <path> builds a temporary index from HEAD + <path> while .git/index holds bad facts.
    stage(repo, bad)
    (repo / "facts" / "capabilities.toml").write_text(good)
    (repo / "notes.md").write_text("a changed note\n")
    partial = subprocess.run(["git", "commit", "notes.md", "-m", "partial commit"],
                             text=True, capture_output=True)
    assert partial.returncode == 0, partial.stderr
    assert "schema = 2" in subprocess.run(["git", "show", ":facts/capabilities.toml"],
                                          check=True, text=True, capture_output=True).stdout


def test_missing_index_file_fails_cleanly_without_traceback(repo, capsys):
    (repo / ".git" / "index").unlink()
    assert load_hook().staged_checks() == 1
    err = capsys.readouterr().err
    assert "no git index file exists yet" in err
    assert "Traceback" not in err


def test_a_valid_value_change_needs_no_consumer_mirror(repo, monkeypatch):
    good = (repo / 'facts/capabilities.toml').read_text()
    stage(repo, good.replace('value = true', 'value = false', 1))
    hook = load_hook()
    def forbidden(candidate):
        raise AssertionError('consumer mirror still ran')
    monkeypatch.setattr(hook, 'mirror', forbidden, raising=False)
    assert hook.facts_check() == 0


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


def point_reader_at(root, name):
    tool = root / "tools" / "harness-facts"
    tool.write_text(tool.read_text().replace('"facts" / "capabilities.toml"', f'"facts" / "{name}"'))
    git("add", "tools/harness-facts")


def test_a_staged_deletion_is_refused(repo, capsys):
    git("rm", "-q", "facts/capabilities.toml")
    assert load_hook().facts_check() == 1
    assert "facts/capabilities.toml: No such file" in capsys.readouterr().err


def test_a_deletion_from_the_index_alone_is_refused(repo, capsys):
    git("rm", "-q", "--cached", "facts/capabilities.toml")    # the working file still reads
    assert load_hook().facts_check() == 1
    assert "facts/capabilities.toml: No such file" in capsys.readouterr().err


def test_a_skip_worktree_entry_is_still_in_the_staged_tree(repo):
    git("update-index", "--skip-worktree", "facts/capabilities.toml")
    assert load_hook().facts_check() == 0


def test_messages_name_staged_paths_under_a_linked_tmpdir(repo, tmp_path, monkeypatch, capsys):
    real = tmp_path / "realtmp"
    real.mkdir()
    (tmp_path / "linktmp").symlink_to(real)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "linktmp"))
    git("rm", "-q", "--cached", "facts/capabilities.toml")
    assert load_hook().facts_check() == 1
    assert "harness-facts: facts/capabilities.toml: No such file" in capsys.readouterr().err
    assert not any(real.iterdir())                             # the export is removed


def test_a_held_index_lock_does_not_stop_the_check(repo):
    (repo / ".git" / "index.lock").write_text("")              # a concurrent `git status`
    assert load_hook().facts_check() == 0


def test_an_intent_to_add_probe_is_not_in_the_staged_tree(repo, capsys):
    text = (repo / "facts" / "capabilities.toml").read_text()
    probe = sorted(fact["probe"] for fact in tomllib.loads(text)["facts"].values() if "probe" in fact)[0]
    (repo / "agents" / "new-probe.sh").write_text("#!/bin/sh\n")
    git("add", "-N", "agents/new-probe.sh")                    # recorded, but the commit leaves it out
    stage(repo, text.replace(f'"{probe}"', '"agents/new-probe.sh"'))
    assert load_hook().facts_check() == 1
    assert "probe agents/new-probe.sh is not a file" in capsys.readouterr().err


def test_a_rename_without_the_reader_is_refused(repo, capsys):
    git("mv", "facts/capabilities.toml", "facts/moved.toml")
    assert load_hook().facts_check() == 1
    assert "facts/capabilities.toml: No such file" in capsys.readouterr().err


def test_a_reader_moved_without_its_file_is_refused(repo, capsys):
    point_reader_at(repo, "moved.toml")
    assert load_hook().facts_check() == 1
    assert "facts/moved.toml: No such file" in capsys.readouterr().err


def test_a_move_with_its_reader_passes(repo):
    git("mv", "facts/capabilities.toml", "facts/moved.toml")
    point_reader_at(repo, "moved.toml")
    assert load_hook().facts_check() == 0


def test_a_staged_reader_deletion_is_refused(repo, capsys):
    git("rm", "-q", "--cached", "tools/harness-facts")
    assert load_hook().facts_check() == 1
    assert "tools/harness-facts is not staged" in capsys.readouterr().err


def test_a_staged_probe_deletion_is_refused(repo, capsys):
    facts = tomllib.loads((repo / "facts" / "capabilities.toml").read_text())["facts"]
    probe = sorted(fact["probe"] for fact in facts.values() if "probe" in fact)[0]
    git("rm", "-q", "--cached", probe)
    assert load_hook().facts_check() == 1
    assert f"probe {probe} is not a file" in capsys.readouterr().err


def test_removed_mirror_command_is_refused(repo, capsys):
    assert load_hook().main(['facts-mirror']) == 1
    assert 'accepts no arguments' in capsys.readouterr().err
