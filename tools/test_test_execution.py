"""Exercise the actual recipe/wrapper boundary and reconcile individual suite identities."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ("agents", "hooks-tools")


def executable(path, text):
    path.write_text("#!/usr/bin/env python3\n" + text)
    path.chmod(0o755)


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "checkout with 'quotes $ and *"
    repo.mkdir()
    home, binaries = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    binaries.mkdir()
    config = home / "gitconfig"
    config.write_text("")
    environment = {
        "PATH": str(binaries) + os.pathsep + os.defpath, "HOME": str(home),
        "USER": "test", "LC_ALL": "C.UTF-8", "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.com",
        "OPENAI_API_KEY": "test-invalid", "ANTHROPIC_API_KEY": "test-invalid",
        "TT_LOG": str(tmp_path / "timing.jsonl"), "MARKERS": str(tmp_path / "markers.jsonl"),
    }

    def command(*args):
        return subprocess.run(args, cwd=repo, env=environment, capture_output=True,
                              text=True, check=True).stdout.strip()

    command("git", "init", "-q")
    assert Path(command("git", "rev-parse", "--show-toplevel")) == repo.resolve()
    assert Path(command("git", "rev-parse", "--absolute-git-dir")).is_relative_to(repo.resolve())
    (repo / "tasks").mkdir()
    (repo / "tasks/.config.toml").write_text('prefix = "hq"\n')
    (repo / "tools").mkdir()
    (repo / "agents/bin").mkdir(parents=True)
    (repo / ".githooks").mkdir()
    (repo / "tests").mkdir()
    shutil.copyfile(ROOT / "justfile", repo / "justfile")
    for name in ("tt", "test-suite", "pytest_evidence.py"):
        if (ROOT / "tools" / name).exists():
            shutil.copy2(ROOT / "tools" / name, repo / "tools" / name)
    if (ROOT / ".githooks/pre-push").exists():
        shutil.copy2(ROOT / ".githooks/pre-push", repo / ".githooks/pre-push")
    executable(repo / "tools/harness-facts", "import os,sys\n"
               "if sys.argv[1:] == ['stale']:\n"
               "    print('fact comparison warning', file=sys.stderr)\n"
               "    raise SystemExit(int(os.environ.get('FACT_STATUS', '0')))\n")
    marker = "with open(os.environ['MARKERS'], 'a') as out: out.write(json.dumps({ROW}) + '\\n')\n"
    executable(repo / ".githooks/pre-commit", "import json,os,sys\n"
               + marker.replace("{ROW}", "{'kind': 'hygiene', 'argv': sys.argv[1:], 'refs_hex': sys.stdin.buffer.read().hex()}")
               + "raise SystemExit(int(os.environ.get('HYGIENE_STATUS', '0')))\n")
    executable(binaries / "host-budget", "import json,os,sys\n"
               + marker.replace("{ROW}", "{'kind': 'budget', 'argv': sys.argv[1:]}")
               + "assert sys.argv[1:3] == ['run', '--']\n"
               + "os.environ['PYTEST_XDIST_AUTO_NUM_WORKERS'] = '2'\n"
               + "os.environ['OPS_WORKERS'] = '2'\n"
               + "os.execvp(sys.argv[3], sys.argv[3:])\n")
    executable(binaries / "uv", "import json,os,sys\n"
               + marker.replace("{ROW}", "{'kind': 'runner', 'argv': sys.argv[1:]}")
               + "if os.environ.get('REAL_PYTEST') == '1':\n"
               + f"    os.execv({sys.executable!r}, [{sys.executable!r}, '-m', 'pytest', *sys.argv[sys.argv.index('pytest')+1:]])\n"
               + "raise SystemExit(int(os.environ.get('CHILD_STATUS', '0')))\n")
    command("git", "add", ".")
    command("git", "commit", "-q", "-m", "fixture")

    class World:
        root = repo
        env = environment

        def policy(self, enabled):
            (repo / ".tt.toml").write_text(
                f'automatic_broad = {str(enabled).lower()}\nbroad_targets = ["test", "ci-test"]\n')

        def run(self, recipe, *args, env=None):
            supplied = dict(environment)
            supplied.update(env or {})
            return subprocess.run([shutil.which("just"), "--justfile", str(repo / "justfile"),
                                   recipe, *args], cwd=repo, env=supplied,
                                  input="", capture_output=True, text=True, timeout=90)

        def rows(self):
            path = Path(environment["TT_LOG"])
            return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

        def markers(self):
            path = Path(environment["MARKERS"])
            return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    return World()


@pytest.mark.parametrize("target", ["test", "ci-test"])
def test_off_never_requests_budget_or_runner(world, target):
    world.policy(False)
    result = world.run(target)
    assert result.returncode == 0
    assert "fact comparison warning" not in result.stderr
    assert world.markers() == []
    row = world.rows()[-1]
    assert row["execution"] == "skipped"
    assert all(row[key] is None for key in ("exit", "tests", "selection", "content", "slowest"))


def test_ci_off_skips_locally_and_refuses_hosted_without_force(world):
    world.policy(False)
    assert world.run("ci-test").returncode == 0
    assert world.rows()[-1]["execution"] == "skipped"
    assert world.run("ci-test", env={"GITHUB_ACTIONS": "true"}).returncode != 0
    assert world.markers() == []


@pytest.mark.parametrize("target", ["test", "ci-test"])
def test_nested_hosted_without_force_refuses(world, target):
    world.policy(False)
    with (world.root / "justfile").open("a") as out:
        out.write(f"\nnested:\n    tools/tt hook-nested -- just {target}\n")
    result = world.run("nested", env={"GITHUB_ACTIONS": "true"})
    assert result.returncode != 0
    assert "hosted verification would be skipped" in result.stderr
    assert world.markers() == []


@pytest.mark.parametrize(("override", "expected_python"), [
    (None, "/usr/bin/python3"),
    ("", "/usr/bin/python3"),
    ("/alternate Python with 'quotes' $ and */bin/python", "/alternate Python with 'quotes' $ and */bin/python"),
])
def test_focused_args_are_literal(world, override, expected_python):
    world.policy(False)
    args = ["a file 'with quotes' $ and *.py", "-k", 'a or "b"', "$HOME"]
    env = {"UV_PYTHON": "ambient-python"}
    if override is not None:
        env["HQ_TEST_PYTHON"] = override
    result = world.run("test-one", *args, env=env)
    assert result.returncode == 0, result.stderr
    assert [m["kind"] for m in world.markers()] == ["budget", "runner"]
    runner_argv = world.markers()[-1]["argv"]
    assert runner_argv[runner_argv.index("--python") + 1] == expected_python
    assert "--no-python-downloads" in runner_argv[:runner_argv.index("pytest")]
    assert runner_argv[runner_argv.index("pytest") + 1:runner_argv.index("pytest") + 3] == ["-p", "no:httpbin"]
    assert runner_argv[-len(args):] == args
    assert world.rows()[-1]["target"] == "test-one"
    assert world.rows()[-1]["execution"] == "ran"


def test_focused_requires_arguments(world):
    assert world.run("test-one").returncode != 0
    assert world.markers() == []


def test_full_alias_preserves_child_failure(world, tmp_path):
    world.policy(False)
    evidence = tmp_path / "failure evidence"
    result = world.run("test-full", env={"CHILD_STATUS": "17", "HQ_TEST_EVIDENCE_DIR": str(evidence)})
    assert result.returncode == 17, result.stderr
    assert "fact comparison warning" in result.stderr
    assert [r["target"] for r in world.rows()] == ["test"]
    assert world.rows()[0]["exit"] == 17
    assert world.rows()[0]["execution_reason"] == "forced"
    assert world.markers()[0]["kind"] == "budget"


def test_local_test_retains_invalid_fact_failure_before_collection(world, tmp_path):
    world.policy(True)
    evidence = tmp_path / "invalid fact evidence"
    result = world.run("test", env={"FACT_STATUS": "2", "HQ_TEST_EVIDENCE_DIR": str(evidence)})
    assert result.returncode == 2, result.stderr
    assert [marker["kind"] for marker in world.markers()] == ["budget"]
    report = json.loads((evidence / "coverage.json").read_text())
    assert report["collected"] == report["executed"] == 0
    assert report["problems"]


@pytest.mark.parametrize("workers", ["", "0", "-1", "auto", "1.5"])
def test_ci_requires_explicit_positive_workers(world, workers):
    world.policy(True)
    result = world.run("ci-test", env={"PYTEST_XDIST_AUTO_NUM_WORKERS": workers})
    assert result.returncode != 0
    assert world.markers() == []


def suite_module():
    path = ROOT / "tools/test-suite"
    assert path.is_file(), "suite driver is missing"
    return runpy.run_path(str(path))


def write_evidence(directory):
    directory.mkdir(exist_ok=True)
    ids = ["agents/bin/test_a.py::test_a", ".githooks/test_b.py::test_b"]
    (directory / "inventory.json").write_text(json.dumps({
        "nodeids": ids, "collection_problems": [], "modules": [n.split("::")[0] for n in ids]}))
    for name, nodeid in zip(REPORTS, ids):
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite")
        case = ET.SubElement(suite, "testcase", name=nodeid.split("::")[-1], classname=name, time="0.01")
        ET.SubElement(ET.SubElement(case, "properties"), "property", name="nodeid", value=nodeid)
        ET.ElementTree(root).write(directory / f"pytest-{name}.xml")
    return ids


def test_two_partitions_cover_inventory(tmp_path):
    ids = write_evidence(tmp_path)
    result = suite_module()["verify_evidence"](tmp_path)
    assert result["collected"] == result["reported"] == len(ids)
    assert result["excluded_modules"] == []
    assert result["skipped_modules"] == 0
    assert result["problems"] == []
    tt = runpy.run_path(str(ROOT / "tools/tt"))
    warnings = []
    assert len(tt["read_junit_dir"](tmp_path, ROOT, warnings.append)) == 2
    assert warnings == []


def test_equal_count_replacement_is_rejected(tmp_path):
    write_evidence(tmp_path)
    path = tmp_path / "pytest-agents.xml"
    tree = ET.parse(path)
    tree.find(".//property").set("value", "agents/bin/test_a.py::replacement")
    tree.write(path)
    with pytest.raises(ValueError, match="identit|missing|unexpected"):
        suite_module()["verify_evidence"](tmp_path)


def test_collection_skip_is_visible(tmp_path):
    write_evidence(tmp_path)
    path = tmp_path / "inventory.json"
    inventory = json.loads(path.read_text())
    inventory["collection_problems"] = [{"nodeid": "tools/test_missing.py", "outcome": "skipped", "reason": "missing zsh"}]
    path.write_text(json.dumps(inventory))
    with pytest.raises(ValueError, match="collection|missing zsh"):
        suite_module()["verify_evidence"](tmp_path)


def test_phase_errors_are_one_identity(tmp_path):
    write_evidence(tmp_path)
    path = tmp_path / "pytest-agents.xml"
    tree = ET.parse(path)
    case = tree.find(".//testcase")
    tree.find("testsuite").append(ET.fromstring(ET.tostring(case)))
    tree.write(path)
    assert suite_module()["verify_evidence"](tmp_path)["reported"] == 2


@pytest.mark.parametrize("damage", ["missing", "overlap", "empty", "malformed", "encoding"])
def test_incomplete_evidence_is_rejected(tmp_path, damage):
    write_evidence(tmp_path)
    if damage == "missing":
        (tmp_path / "pytest-hooks-tools.xml").unlink()
    elif damage == "overlap":
        shutil.copyfile(tmp_path / "pytest-agents.xml", tmp_path / "pytest-hooks-tools.xml")
    elif damage == "empty":
        (tmp_path / "inventory.json").write_text('{"nodeids": [], "collection_problems": [], "modules": []}')
    elif damage == "encoding":
        (tmp_path / "pytest-agents.xml").write_text('<?xml version="1.0" encoding="unknown-codec"?><testsuites/>')
    else:
        (tmp_path / "pytest-agents.xml").write_text("interrupted XML")
    with pytest.raises(ValueError):
        suite_module()["verify_evidence"](tmp_path)


def miniature_suite(world, failure=False):
    (world.root / "agents/bin/test_agent.py").write_text(
        "import pytest\n@pytest.mark.parametrize('x', [1], ids=[\"quotes ' $ * and space\"])\ndef test_agent(x): assert x == 1\n")
    (world.root / ".githooks/test_hook.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='intentional fixture skip')\ndef test_hook(): pass\n")
    if failure:
        (world.root / "agents/bin/test_agent.py").write_text(
            "import pytest\n@pytest.fixture\ndef broken():\n    yield\n    assert False, 'teardown failure'\n"
            "def test_agent(broken): assert False, 'call failure'\n")


@pytest.mark.parametrize("failure", [False, True])
def test_reports_survive_wrapper_exit_on_failure(world, tmp_path, failure):
    miniature_suite(world, failure)
    evidence = tmp_path / "caller-owned evidence"
    result = world.run("ci-test", env={"TT_FORCE": "1", "PYTEST_XDIST_AUTO_NUM_WORKERS": "2",
                                        "REAL_PYTEST": "1", "HQ_TEST_EVIDENCE_DIR": str(evidence)})
    assert (result.returncode != 0) == failure, result.stdout + result.stderr
    assert (evidence / "pytest-agents.xml").is_file()
    assert (evidence / "coverage.json").is_file()
    assert all(m["kind"] != "budget" for m in world.markers())
    assert "unknown runner" not in result.stderr
    if failure:
        assert not (evidence / "pytest-hooks-tools.xml").exists()
        cases = ET.parse(evidence / "pytest-agents.xml").findall(".//testcase")
        assert len(cases) == 2
        assert len({p.get("value") for c in cases for p in c.findall("properties/property") if p.get("name") == "nodeid"}) == 1
    else:
        coverage = json.loads((evidence / "coverage.json").read_text())
        assert coverage["collected"] == coverage["reported"] == 2
        assert coverage["skips"] == [{"nodeid": ".githooks/test_hook.py::test_hook", "reason": "intentional fixture skip"}]
        assert world.rows()[-1]["slowest"]
        for name in REPORTS:
            assert (evidence / f"pytest-{name}.xml").is_file()
    # A second run must not overwrite an earlier attempt.
    old = (evidence / "pytest-agents.xml").read_bytes()
    assert world.run("ci-test", env={"PYTEST_XDIST_AUTO_NUM_WORKERS": "2", "REAL_PYTEST": "1",
                                     "HQ_TEST_EVIDENCE_DIR": str(evidence)}).returncode != 0
    assert (evidence / "pytest-agents.xml").read_bytes() == old


def test_evidence_write_failure_is_not_success(world, tmp_path):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("keep")
    result = world.run("ci-test", env={"PYTEST_XDIST_AUTO_NUM_WORKERS": "2",
                                       "HQ_TEST_EVIDENCE_DIR": str(blocked)})
    assert result.returncode != 0
    assert world.markers() == []
    assert blocked.read_text() == "keep"


def test_fixed_suite_ignores_ambient_selection(world, tmp_path):
    miniature_suite(world)
    (world.root / "tests/test_compact.py").write_text("def test_compact(): pass\n")
    evidence = tmp_path / "ambient selection evidence"
    result = world.run("ci-test", env={
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "2", "REAL_PYTEST": "1",
        "HQ_TEST_EVIDENCE_DIR": str(evidence),
        "PYTEST_ADDOPTS": "--deselect=.githooks/test_hook.py::test_hook",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    inventory = json.loads((evidence / "inventory.json").read_text())
    assert ".githooks/test_hook.py::test_hook" in inventory["nodeids"]
    assert "tests/test_compact.py::test_compact" in inventory["nodeids"]
    assert "tests/test_compact.py" in inventory["modules"]
    coverage = json.loads((evidence / "coverage.json").read_text())
    assert coverage["collected"] == coverage["reported"] == 3


@pytest.mark.parametrize("mode,outcome", [("skip", "skipped"), ("error", "error")])
def test_plugin_records_collection_problems(world, tmp_path, mode, outcome):
    miniature_suite(world)
    source = ("import pytest\npytest.skip('fixture collection omission', allow_module_level=True)\n"
              if mode == "skip" else "raise RuntimeError('fixture collection error')\n")
    (world.root / "tools/test_missing.py").write_text(source)
    evidence = tmp_path / "collection evidence"
    result = world.run("ci-test", env={"PYTEST_XDIST_AUTO_NUM_WORKERS": "2", "REAL_PYTEST": "1",
                                        "HQ_TEST_EVIDENCE_DIR": str(evidence)})
    assert result.returncode != 0
    inventory = json.loads((evidence / "inventory.json").read_text())
    problem, = inventory["collection_problems"]
    assert problem["nodeid"] == "tools/test_missing.py"
    assert problem["outcome"] == outcome
    assert "fixture collection" in problem["reason"]
    assert json.loads((evidence / "coverage.json").read_text())["problems"]


def test_copy_failure_preserves_existing_runner_failure(tmp_path, monkeypatch):
    module = suite_module()
    evidence, timing = tmp_path / "evidence", tmp_path / "timing"
    timing.mkdir()
    monkeypatch.setenv("HQ_TEST_EVIDENCE_DIR", str(evidence))
    monkeypatch.setenv("TT_JUNIT_DIR", str(timing))
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "2")

    def fail_suite(root, destination, *, warn_stale_facts):
        assert not warn_stale_facts
        write_evidence(destination)
        return 17

    def fail_copy(*args):
        raise OSError("fixture copy failure")

    monkeypatch.setitem(module["main"].__globals__, "run_suite", fail_suite)
    monkeypatch.setattr(module["shutil"], "copyfile", fail_copy)
    assert module["main"]([]) == 17
    assert (evidence / "pytest-agents.xml").is_file()


@pytest.mark.parametrize("recipe,target,args", [("check-hygiene", "check-hygiene", []),
                                                ("ci-hygiene", "hook-ci-hygiene", ["--ci"])])
def test_hygiene_routes_remain_protected(world, recipe, target, args):
    world.policy(False)
    result = world.run(recipe)
    assert result.returncode == 0, result.stderr
    marker, = world.markers()
    assert marker["kind"] == "hygiene" and marker["argv"] == args
    row, = world.rows()
    assert row["target"] == target and row["execution"] == "ran"


@pytest.mark.parametrize("recipe", ["hook-pre-push", "hook-pre-push-fast"])
@pytest.mark.parametrize("failure", [False, True])
def test_push_routes_always_check_hygiene_before_suite(world, recipe, failure):
    world.policy(False)
    result = world.run(recipe, env={"HYGIENE_STATUS": "9" if failure else "0"})
    assert result.returncode == (9 if failure else 0), result.stderr
    assert [m["kind"] for m in world.markers()] == ["hygiene"]
    assert [r["target"] for r in world.rows()] == (["check-hygiene"] if failure else ["check-hygiene", "test"])
    if not failure:
        assert world.rows()[-1]["execution"] == "skipped"


def push_spy(world):
    real_just = shutil.which("just")
    executable(Path(world.env["PATH"].split(os.pathsep)[0]) / "just", "import json,os,sys\n"
               + "if sys.argv[1:2] != ['--evaluate']:\n"
               + "    row={'kind':'gate','target':sys.argv[1], 'git_vars':[k for k in ('GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','GIT_PREFIX') if k in os.environ]}\n"
               + "    with open(os.environ['MARKERS'],'a') as out: out.write(json.dumps(row)+'\\n')\n"
               + f"os.execv({real_just!r}, [{real_just!r}, *sys.argv[1:]])\n")


def push(world, remote, data, url="https://example.invalid/repo.git"):
    hook = world.root / ".githooks/pre-push"
    assert hook.is_file(), "shared push hook is missing"
    environment = dict(world.env)
    environment.update({"GIT_DIR": str(world.root / ".git"), "GIT_WORK_TREE": str(world.root),
                        "GIT_INDEX_FILE": str(world.root / "unused-index"), "GIT_PREFIX": "fake/"})
    return subprocess.run([str(hook), remote, url], cwd=world.root, env=environment,
                          input=data.encode(), capture_output=True, timeout=30)


def ref_line(remote_ref, deletion=False):
    return f"refs/heads/local {('0' if deletion else '1') * 40} {remote_ref} {'2' * 40}\n"


@pytest.mark.parametrize("remote,data,target,warn", [
    ("origin", ref_line("refs/heads/feature/x"), "hook-pre-push-fast", False),
    ("origin", ref_line("refs/heads/feature/x") + ref_line("refs/tags/v1"), "hook-pre-push", True),
    ("origin", ref_line("refs/tags/v1"), "hook-pre-push", True),
    ("elsewhere", ref_line("refs/heads/feature/x"), "hook-pre-push", True),
    ("origin", "malformed refs\n\n", "hook-pre-push", True),
    ("origin", ref_line("refs/heads/feature/x", deletion=True), "hook-pre-push-fast", False),
])
def test_pre_push_ref_routing_bytes_and_git_isolation(world, remote, data, target, warn):
    world.policy(False)
    push_spy(world)
    result = push(world, remote, data)
    assert result.returncode == 0, result.stderr.decode()
    gate, hygiene = world.markers()
    assert gate == {"kind": "gate", "target": target, "git_vars": []}
    assert hygiene["kind"] == "hygiene" and hygiene["refs_hex"] == data.encode().hex()
    assert (b"remote full-suite coverage is not declared" in result.stderr) == warn
    assert [r["target"] for r in world.rows()] == ["check-hygiene", "test"]
    assert world.rows()[-1]["execution"] == "skipped"


def test_pre_push_refuses_zero_ssh_keepalive(world):
    world.policy(False)
    push_spy(world)
    executable(Path(world.env["PATH"].split(os.pathsep)[0]) / "ssh", "print('serveraliveinterval 0')\n")
    result = push(world, "origin", ref_line("refs/heads/feature/x"), "git@example.invalid:repo.git")
    assert result.returncode != 0
    assert b"no SSH keepalive" in result.stderr
    assert world.markers() == [] and world.rows() == []
