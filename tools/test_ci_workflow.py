"""Hosted configuration contracts, alongside real wrapper refusal behavior."""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import textwrap

import pytest

from test_test_execution import miniature_suite, world

ROOT = Path(__file__).resolve().parents[1]
RELAY_PIN = json.loads((ROOT / "relay/package.json").read_text())["dependencies"]["relay"].rpartition("#")[2]
TASKS_PIN = "7838de53af433fd367c15c0891d6c8a7e780f330"
DOTFILES_PIN = "2a686c0c4915ba0daae9f6455cfe45233780fc33"
WORK_LINK_SHA256 = "6400d9a8431d3af3777d5038716d4322d283ebd127c574c06d7516dd1a784ff4"
ACTIONS = {
    "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
    "astral-sh/setup-uv": "11f9893b081a58869d3b5fccaea48c9e9e46f990",
    "extractions/setup-just": "53165ef7e734c5c07cb06b3c8e7b647c5aa16db3",
    "actions/setup-node": "820762786026740c76f36085b0efc47a31fe5020",
    "actions/upload-artifact": "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
}


def workflow():
    path = ROOT / ".github/workflows/ci.yml"
    assert path.is_file(), "hosted workflow is missing"
    return path.read_text()


def test_explicit_hosted_force_and_nested_branch_trigger():
    text = workflow()
    assert 'TT_FORCE: "1"' in text
    assert "branches: ['**']" in text
    assert "workflow_dispatch:" in text
    assert not re.search(r"^\s+pull_request(?:_target)?:", text, re.M)
    assert "cancel-in-progress: true" in text
    assert "${{ github.workflow }}-${{ github.ref }}" in text


def test_read_only_standard_runner_and_finite_timeout():
    text = workflow()
    assert text.count("runs-on:") == 1
    assert "runs-on: ubuntu-24.04" in text
    assert "contents: read" in text
    assert "timeout-minutes: 60" in text
    assert 'PYTEST_XDIST_AUTO_NUM_WORKERS: "2"' in text
    assert 'CARGO_BUILD_JOBS: "2"' in text
    assert 'GIT_CONFIG_NOSYSTEM: "1"' in text


def test_pinned_actions_tools_and_public_tasks_source():
    text = workflow()
    for action, revision in ACTIONS.items():
        assert f"uses: {action}@{revision}" in text
    for version in ("0.13.7", "1.59.0", "26.13.0", "1.99.1"):
        assert version in text
    assert "repository: khughitt/tasks" in text and f"ref: {TASKS_PIN}" in text
    assert f'test "$(git -C .ci-tools/tasks-src rev-parse HEAD)" = {TASKS_PIN}' in text
    assert "--locked --release" in text
    assert ".ci-tools/" in text
    assert "package-manager-cache: false" in text
    assert "enable-cache: false" in text
    assert 'UV_PYTHON_DOWNLOADS: "never"' in text
    for tool in ("python3", "just", "uv", "node", "tasks"):
        assert f"/usr/bin/{tool}" in text
    assert "os.pidfd_open" in text
    assert "zsh libatomic1" in text


def test_history_and_checkout_credentials():
    text = workflow()
    assert "fetch-depth: 0" in text
    assert text.count("persist-credentials: false") == 2


def test_workflow_reads_no_old_commits():
    """A fresh-root repository has no history: the workflow fetches and reads no hq commit."""
    text = workflow()
    assert "harness-quarters.git" not in text
    assert not re.search(r"git show \S*[0-9a-f]{7,}\S*:", text)
    assert not re.search(r'git show "\$\{pin', text)
    assert "for lock in relay/locks/*/" in text


def test_public_work_link_is_pinned_verified_and_installed():
    text = workflow()
    assert f"https://raw.githubusercontent.com/khughitt/dotfiles/{DOTFILES_PIN}/bin/work-link" in text
    assert WORK_LINK_SHA256 in text and "sha256sum --check --status" in text
    assert 'sudo install -m 755 "$RUNNER_TEMP/work-link" /usr/bin/work-link' in text
    assert "sha256sum /usr/bin/work-link" in text
    packages = next(line for line in text.splitlines() if "apt-get install" in line)
    versions = next(line for line in text.splitlines() if "dpkg-query -W" in line)
    assert "attr" in packages.split() and "attr" in versions.split()


def test_disposable_config_and_separate_setup_evidence():
    text = workflow()
    job_env = text.split("    env:", 1)[1].split("    steps:", 1)[0]
    assert "runner.temp" not in job_env
    assert "GIT_CONFIG_GLOBAL" in text and '"$GITHUB_ENV"' in text
    assert "mktemp -d" in text and "HQ_TEST_EVIDENCE_DIR" in text
    assert "HQ_TEST_ARTIFACT_DIR" in text
    assert "setup-report.txt" in text
    assert "dpkg-query" in text


def test_portable_hygiene_then_shared_ci_suite():
    text = workflow()
    assert text.index("just setup") < text.index("just ci-hygiene") < text.index("just ci-test")
    assert "just check-hygiene" not in text
    assert "host-budget" not in text


def test_all_available_evidence_is_always_uploaded():
    text = workflow()
    upload = text.split("name: Retain verification evidence", 1)[1]
    assert "if: always()" in upload
    assert "${{ github.sha }}-${{ github.run_attempt }}" in upload
    assert "path: ${{ env.HQ_TEST_ARTIFACT_DIR }}" in upload
    assert "retention-days: 7" in upload
    assert "if-no-files-found: error" in upload


def test_missing_job_force_refuses_real_ci_entry(world):
    workflow()
    world.policy(False)
    result = world.run("ci-test", env={"GITHUB_ACTIONS": "true"})
    assert result.returncode != 0
    assert "hosted verification would be skipped" in result.stderr
    assert world.markers() == []


def step_script(name):
    step = workflow().split(f"      - name: {name}\n", 1)[1]
    step = step.split("\n      - name:", 1)[0]
    return textwrap.dedent(step.split("        run: |\n", 1)[1])


@pytest.mark.parametrize("failure", [False, True])
def test_preparation_pilot(world, tmp_path, failure):
    for relative in ("README.md", "AGENTS.md", "identity.toml", ".gitignore", "docs/test-execution.md",
                     "docs/architecture.md", "docs/runbooks/relay-runtime.md",
                     "docs/runbooks/adding-a-harness.md", "tools/ops-docs", "tools/family.toml",
                     "tools/code-organization.md", "tools/harness-facts",
                     ".githooks/pre-commit"):
        destination = world.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)
    # just setup seeds local/ through tools/setup-local from examples/harnesses.
    for relative in ("tools/setup-local", "tools/hook-routes"):
        shutil.copy2(ROOT / relative, world.root / relative)
    for relative in ("tools/hook_routes", "tools/home_links", "examples/harnesses"):
        shutil.copytree(ROOT / relative, world.root / relative, ignore=shutil.ignore_patterns("__pycache__"))
    (world.root / "harnesses.toml").write_text('schema = 1\n[harnesses.codex]\n')
    (world.root / "facts").mkdir()
    (world.root / "facts/capabilities.toml").write_text(
        'schema = 1\n[facts.pilot]\ntype = "boolean"\ndescription = "Pilot fixture only"\n'
        'probe = "agents/bin/pilot-probe"\n[facts.pilot.harness.codex]\nstatus = "unknown"\nnote = "Fixture"\n')
    (world.root / "agents/bin/pilot-probe").write_text("fixture only\n")
    miniature_suite(world, failure)
    (world.root / "tools/test_tasks.py").write_text(textwrap.dedent('''
        import json,os,subprocess
        from pathlib import Path

        def test_real_tasks_registry(tmp_path):
            home, project = tmp_path / "home", tmp_path / "project"
            home.mkdir(); project.mkdir()
            env = {"PATH": os.defpath, "HOME": str(home), "USER": "test", "LC_ALL": "C.UTF-8",
                   "XDG_CONFIG_HOME": str(home / ".config"), "XDG_STATE_HOME": str(home / ".local/state"),
                   "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
            def run(*args):
                return subprocess.run(args, cwd=project, env=env, check=True, text=True,
                                      capture_output=True).stdout.strip()
            run("git", "init", "-q")
            assert Path(run("git", "rev-parse", "--show-toplevel")) == project.resolve()
            assert Path(run("git", "rev-parse", "--absolute-git-dir")).is_relative_to(project.resolve())
            binary = os.environ["HQ_PILOT_TASKS_BINARY"]
            run(binary, "init", "--prefix", "pilot")
            answer = json.loads(run(binary, "where", str(project), "--json"))["project"]
            assert answer["prefix"] == "pilot" and Path(answer["root"]) == project
    '''))
    for args in (("git", "add", "."), ("git", "commit", "-q", "-m", "pilot inputs")):
        subprocess.run(args, cwd=world.root, env=world.env, check=True, capture_output=True)
    tasks = shutil.which("tasks")
    assert tasks, "the preparation pilot needs a real tasks executable"
    version = subprocess.run([tasks, "--version"], env=world.env, check=True,
                             capture_output=True, text=True).stdout.strip()
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    github_env = tmp_path / "github-env"
    github_env.touch()
    preparation_env = dict(world.env)
    preparation_env.update({"RUNNER_TEMP": str(runner_temp), "GITHUB_ENV": str(github_env),
                            "GITHUB_SHA": "1" * 40})
    subprocess.run(["bash", "-c", step_script("Prepare isolated configuration and evidence")], cwd=world.root, env=preparation_env,
                   check=True, text=True, capture_output=True)
    exported = dict(line.split("=", 1) for line in github_env.read_text().splitlines())
    assert set(exported) == {"HQ_TEST_ARTIFACT_DIR", "HQ_TEST_EVIDENCE_DIR", "GIT_CONFIG_GLOBAL"}
    assert all(Path(value).is_absolute() and Path(value).is_relative_to(runner_temp)
               for value in exported.values())
    artifact, evidence = Path(exported["HQ_TEST_ARTIFACT_DIR"]), Path(exported["HQ_TEST_EVIDENCE_DIR"])
    assert evidence.is_dir() and not any(evidence.iterdir())
    with (artifact / "setup-report.txt").open("a") as report:
        report.write(version + "\n")
    environment = {**exported, "TT_FORCE": "1", "GITHUB_ACTIONS": "true",
                   "PYTEST_XDIST_AUTO_NUM_WORKERS": "2", "REAL_PYTEST": "1",
                   "HQ_PILOT_TASKS_BINARY": tasks}
    for recipe in ("setup", "ci-hygiene"):
        result = world.run(recipe, env=environment)
        assert result.returncode == 0, result.stdout + result.stderr
    assert not any(evidence.iterdir())
    result = world.run("ci-test", env=environment)
    assert (result.returncode != 0) == failure, result.stdout + result.stderr
    coverage = json.loads((evidence / "coverage.json").read_text())
    assert (evidence / "pytest-agents.xml").is_file()
    assert (artifact / "setup-report.txt").is_file()
    if failure:
        assert coverage["problems"] and not (evidence / "pytest-hooks-tools.xml").exists()
    else:
        assert coverage["collected"] == coverage["reported"] == 3
        assert coverage["executed"] == 2 and coverage["problems"] == []
        assert world.rows()[-1]["slowest"]
        assert len(list(evidence.glob("pytest-*.xml"))) == 2
    assert all(row["kind"] != "budget" for row in world.markers())
    print(json.dumps({"tasks": version, "expected_failure": failure, "collected": coverage["collected"],
                      "reported": coverage["reported"], "artifact": str(artifact)}))


def test_relay_installs_use_ci_selected_npm(tmp_path):
    home, binaries, artifact = (tmp_path / name for name in ("home", "bin", "artifact"))
    for directory in (home, binaries, artifact):
        directory.mkdir()
    for name in ("just", "bash", "cp", "dirname", "basename", "readlink", "mkdir", "mktemp"):
        (binaries / name).symlink_to(Path("/usr/bin") / name)
    for relative in ("justfile", "relay/package.json", "relay/package-lock.json", "relay/bin/relay"):
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)
    # The frozen locks are vendored; no git is on PATH, so the step cannot read history.
    shutil.copytree(ROOT / "relay/locks", tmp_path / "relay/locks")
    # The runner need not have any system npm. Prevent a regression from contacting a registry.
    bootstrap = tmp_path / "no-system-npm.bash"
    bootstrap.write_text("function /usr/bin/npm { echo 'unexpected system npm' >&2; return 127; }\n")
    npm = tmp_path / "selected npm"
    npm.write_text("""#!/usr/bin/python3
from pathlib import Path
import sys
assert sys.argv[1] == "ci" and "--allow-git=root" in sys.argv and "--ignore-scripts" in sys.argv
prefix = Path(sys.argv[sys.argv.index("--prefix") + 1])
assert (prefix / "package-lock.json").is_file() and (prefix / "package.json").is_file()
launcher = prefix / "node_modules/relay/bin/relay.js"
launcher.parent.mkdir(parents=True)
launcher.write_text(f"console.log('fixture {prefix.name}')")
""")
    npm.chmod(0o700)
    result = subprocess.run(["/usr/bin/bash", "-c", step_script("Prepare the pinned relay runtimes for hook tests")],
                            cwd=tmp_path, env={"HOME": str(home), "PATH": str(binaries), "BASH_ENV": str(bootstrap),
                                               "RELAY_NPM": str(npm), "RUNNER_TEMP": str(tmp_path),
                                               "GITHUB_ENV": str(tmp_path / "github-env"),
                                               "HQ_TEST_ARTIFACT_DIR": str(artifact)},
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert (artifact / "setup-report.txt").read_text().splitlines() == [
        "fixture v0.5.0", "fixture v0.6.0", "fixture v0.7.0", f"fixture {RELAY_PIN}"]
