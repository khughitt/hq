"""Replay native and candidate hooks against separate, disposable fixture state."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

import pytest

from hook_routes import equivalence
from hook_routes.table import load
from test_hook_routes_relay import PIN, installed_relay_package

ROOT = Path(__file__).resolve().parents[1]
TABLE = load(ROOT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml")
CASES = ROOT / "tools/fixtures/hook-equivalence"
# The tracked table, launched from this checkout (hook-routes defaults to local/).
TRACKED_CLI = ["--table", str(ROOT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml"), "--launch", str(ROOT)]
OPS_DONOR_FIXTURES = (
    "hooks/claude-sessionstart",
    "bin/git-index-health",
    "bin/linked.py",
    "hooks/capture-notice",
    "bin/mindful-op",
)
LORE_DONOR_FILES = ("bin/lore", "hooks/claude-profile")
LORE_DONOR_DIRS = ("src/lore", "profiles")


def _has_bwrap():
    try:
        result = subprocess.run(
            ["/usr/bin/bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr",
             "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
             "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--", "/usr/bin/true"],
            env={"PATH": os.defpath}, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _has_lore_donor(home=None):
    lore = (Path.home() if home is None else home) / "d/lore"
    return (all((lore / relative).is_file() for relative in LORE_DONOR_FILES)
            and all((lore / relative).is_dir() for relative in LORE_DONOR_DIRS))


@pytest.fixture(autouse=True)

def pinned_runtime(monkeypatch):
    if install := os.environ.get("HQ_TEST_RELAY_ROOT"):
        script = Path(install) / "v0.5.0/node_modules/relay/bin/relay.js"
        assert script.is_file(), "missing CI relay installation"
        pin = TABLE.runtimes["v0.5.0"]
        monkeypatch.setitem(TABLE.runtimes, "v0.5.0", replace(pin, script=str(script)))


def executable(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/python3\n" + source)
    path.chmod(0o755)


@pytest.fixture
def schema_3_runtime(monkeypatch):
    """The installed relay that reads schema 3."""
    package = installed_relay_package(PIN)
    monkeypatch.setitem(TABLE.runtimes, PIN, replace(TABLE.runtimes[PIN], script=str(package / "bin/relay.js")))


def candidate(root, subscribers, event="SessionStart", version="v0.5.0", search_path=None, home_key="claude"):
    config = {"schema": 2, "subscribers": subscribers}
    if search_path is not None:
        config = {"schema": 3, "searchPath": search_path, "subscribers": subscribers}
    data = (json.dumps(config) + "\n").encode()
    address = version + "-" + sha256(data).hexdigest()[:12] + "/relay/subscribers.json"
    config = root / address
    config.parent.mkdir(parents=True)
    config.write_bytes(data)
    command, script = TABLE.runtimes[version].argv(Path.home())
    harness = TABLE.homes[home_key].harness
    settings = {"hooks": {event: [{"hooks": [{"type": "command", "timeout": 60,
        "command": f"'{command}' '{script}' hook --harness {harness} --outer-ms 60000 "
                   f"--subscribers '{Path.home() / '.config/relay' / address}' {event}"}]}]}}
    name = TABLE.homes[home_key].path
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(json.dumps(settings))
    (root / "manifest.json").write_text(json.dumps({"kind": "candidate", "files": {
        key: sha256((root / key).read_bytes()).hexdigest() for key in (name, address)}}))
    return root


def notice(argv, name="lore-profile", harnesses=("claude-code",)):
    return {"name": name, "role": "notice", "argv": argv, "harnesses": list(harnesses),
            "kinds": ["session-start"], "timeoutMs": 6000}


def cases(tmp, names, event="SessionStart", harness="claude-code", version="2.1.325", mode="interactive", start="startup"):
    dest = tmp / "cases.json"
    begins = {"start": start} if event == "SessionStart" else {}
    dest.write_text(json.dumps([{"case": name, "harness": harness, "event": event,
        "version": version, "sessionMode": mode, "source": "unit-fixture", **begins} for name in names]))
    return dest


@pytest.fixture
def portable_replay(tmp_path, monkeypatch):
    """Exercise the runner with explicit transport observations and no real hook process."""
    original = equivalence._sandbox
    pin = TABLE.runtimes["v0.5.0"]
    script = pin.argv(Path.home())[1]
    monkeypatch.setitem(TABLE.runtimes, "v0.5.0", replace(pin, script=script))
    home = tmp_path / "deployed-home"
    lore = home / "d/lore"
    (lore / "src/lore").mkdir(parents=True)
    (lore / "profiles").mkdir()
    executable(lore / "hooks/claude-profile", "print('profile: fixture')")
    executable(lore / "bin/lore", "raise SystemExit('deployed owner was not selected')")
    binaries = tmp_path / "commands"
    for name in ("tasks", "lore"):
        executable(binaries / name, "raise SystemExit('unexpected call during synthetic replay')")
    monkeypatch.setenv("PATH", str(binaries) + os.pathsep + os.defpath)
    monkeypatch.setenv("HOME", str(home))
    package = tmp_path / "fixture-runtime"
    (package / "bin").mkdir(parents=True)
    (package / "bin/relay.js").write_text("""
const fs = require('node:fs');
const {dirname,join} = require('node:path');
const root = dirname(process.env.HOME);
const answer = JSON.parse(fs.readFileSync(join(root, 'answer.json')));
fs.writeFileSync(join(root, 'received-input.json'), fs.readFileSync(0));
fs.writeFileSync(join(root, 'observations.jsonl'), answer.receipts.map(x => JSON.stringify(x)).join('\\n'));
process.stderr.write(answer.stderr);
process.stdout.write(answer.stdout);
process.exitCode = answer.code;
""")
    answer = {"receipts": [{"subscriber": "lore-profile", "status": 0,
                             "stdout": json.dumps({"context": "profile: fixture\n"})}],
              "stdout": json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                           "additionalContext": "profile: fixture\n"}}),
              "stderr": "", "code": 0}

    def synthetic(tree, binds, action, payload=None):
        if action == "budget":
            return original(tree, binds, action, payload)
        if action == "relay":
            (tree / "answer.json").write_text(json.dumps(answer))
        home = tree / "home"
        env = {"HOME": str(home), "PATH": f"{tree}/fixture-bin:/usr/bin", "LANG": "C.UTF-8",
               "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
               "XDG_STATE_HOME": str(home / ".local/state"), "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
               "GIT_CONFIG_NOSYSTEM": "1"}
        runner = "import json,runpy,sys; print(json.dumps(runpy.run_path(sys.argv[3])['main'](sys.argv[1])))"
        result = subprocess.run(["/usr/bin/python3", "-c", runner, action, package, CASES / "exercise.py"], env=env,
                                capture_output=True, text=True, check=True)
        if action == "relay":
            answer["received"] = (tree / "received-input.json").read_text()
        return json.loads(result.stdout)

    monkeypatch.setattr(equivalence, "_sandbox", synthetic)
    return answer


def fake_profile(tmp):
    return equivalence.run(TABLE, candidate(tmp / "candidate", [notice(["lore", "hook", "profile-notice"])]),
                           cases(tmp, ["clean-checkout"]), scratch=tmp / "scratch", path_env=os.environ["PATH"])


def test_matching_context_passes(portable_replay, tmp_path):
    row, = fake_profile(tmp_path)
    assert row.status == "passed", row.line
    assert all(word in row.line for word in ("2.1.325", "interactive", "unit-fixture",
                                              TABLE.runtimes["v0.5.0"].commit))


def test_differing_context_fails_with_both_outputs_named(portable_replay, tmp_path):
    portable_replay["receipts"][0]["stdout"] = '{"context":"profile: DIFFERENT"}'
    portable_replay["stdout"] = portable_replay["stdout"].replace("fixture", "DIFFERENT").replace("\\n", "")
    row, = fake_profile(tmp_path)
    assert row.status == "failed"
    assert "profile: fixture" in row.line and "profile: DIFFERENT" in row.line


def test_relay_failure_is_failed_not_skipped(portable_replay, tmp_path):
    portable_replay.update(receipts=[], stdout="", stderr="NOTICE_FAILED: lore-profile SessionStart EXIT_4\n")
    row, = fake_profile(tmp_path)
    assert row.status == "failed"
    assert "NOTICE_FAILED" in row.line


def test_scratch_state_never_touches_home(portable_replay, tmp_path, monkeypatch):
    host_state = tmp_path / "outside-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(host_state))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "wrong-git-dir"))
    monkeypatch.setenv("TASKS_MODEL", "host-value")
    row, = fake_profile(tmp_path)
    assert row.status == "passed", row.line
    assert not host_state.exists()


def test_unknown_fixture_and_unknown_candidate_are_refused(tmp_path):
    config = candidate(tmp_path / "candidate", [notice(["unknown-owner"])])
    for name, message in (("absent-case", "case"), ("clean-checkout", "unknown-owner")):
        with pytest.raises(ValueError, match=message):
            equivalence.run(TABLE, config, cases(tmp_path, [name]), scratch=tmp_path / "scratch",
                            path_env=os.defpath)


def test_real_replay_leaves_host_untouched(tmp_path, monkeypatch):
    if not (Path(TABLE.runtimes["v0.5.0"].argv(Path.home())[1]).is_file()
            and shutil.which("git-index-health") and shutil.which("harness-state-refresh")
            and shutil.which("tasks") and _has_lore_donor() and _has_bwrap()):
        pytest.skip("relay, an owner command, a lore donor source, or bwrap namespace is absent")
    repo = ROOT
    # Include the main checkout when pytest runs in the task worktree.
    admin = repo / ".git"
    if admin.is_file():
        admin = (repo / admin.read_text().strip().removeprefix("gitdir: ")).resolve()
        repo = (admin / (admin / "commondir").read_text().strip()).resolve().parent

    def snapshot():
        env = {"PATH": os.defpath, "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig")}
        status = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "status", "--porcelain"],
                                env=env, capture_output=True, check=True).stdout
        home = Path.home()
        paths = [repo / ".git/index", home / ".claude/settings.json", home / ".claude-work/settings.json",
                 home / ".codex/config.toml", home / ".codex-work/config.toml", home / ".codex/hooks.json",
                 home / ".codex-work/hooks.json", home / ".pi/agent/settings.json",
                 home / ".gemini/config/hooks.json", home / ".gemini/antigravity-cli/settings.json",
                 Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")) / "tasks/projects.toml"]
        return status, [(p, sha256(p.read_bytes()).hexdigest() if p.is_file() else None) for p in paths]

    before = snapshot()
    try:
        for name, event, sub in [
            ("index-needing-repair", "SessionStart", notice(["git-index-health", "--session-start"], "git-index-repair")),
            ("harness-state-refresh", "Stop", {"name": "harness-state-refresh", "role": "observer",
             "registry": "occurrence", "argv": ["harness-state-refresh"], "kinds": ["turn-end"], "timeoutMs": 6000}),
        ]:
            root = tmp_path / name
            root.mkdir()
            rows = equivalence.run(TABLE, candidate(root / "candidate", [sub], event), cases(root, [name], event),
                                   scratch=root / "scratch", path_env=os.environ["PATH"])
            assert [row.status for row in rows] == ["passed"], "\n".join(row.line for row in rows)
        # One actual notice fails while the other delivers the deployed oracle's text.
        root = tmp_path / "mixed"
        source = Path.home() / "d/lore"
        replacement = root / "replacement"
        for relative in ("src/lore", "profiles"):
            shutil.copytree(source / relative, replacement / relative)
        executable(replacement / "bin/lore", """import json, os, sys
from pathlib import Path
if sys.argv[-1] == 'stale-notice':
    sys.exit(4)
state = Path.home() / '.local/state/relay'
children = [json.loads(p.read_bytes())['session'] for p in (state / 'children').glob('*.json')]
(Path.home() / 'ancestry.json').write_text(json.dumps([os.readlink('/proc/self/ns/pid'), children]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from lore.cli import main
sys.exit(main(sys.argv[1:], os.environ, os.getcwd()))
""")
        observations = {}
        original = equivalence._sandbox

        def inspect(tree, binds, action, payload=None):
            result = original(tree, binds, action, payload)
            if action == "relay":
                observations["ancestry"] = json.loads((tree / "home/ancestry.json").read_bytes())
                registry = json.loads((tree / "home/.local/state/relay/agents.json").read_bytes())
                observations["process"] = registry["agents"]["claude-code:fixture-session"]["process"]
            return result

        monkeypatch.setattr(equivalence, "_sandbox", inspect)
        review = candidate(root / "candidate", [notice(["lore", "hook", "profile-notice"]),
                                               notice(["lore", "hook", "stale-notice"], "stale")])
        rows = equivalence.run(TABLE, review, cases(root, ["clean-checkout"]), scratch=root / "scratch",
                               path_env=str(replacement / "bin") + os.pathsep + os.environ["PATH"])
        assert {r.policy: r.status for r in rows} == {"profile": "passed", "stale": "failed"}, rows
        assert any("EXIT_4" in row.line for row in rows if row.policy == "stale")
        namespace, sessions = observations["ancestry"]
        assert namespace != os.readlink("/proc/self/ns/pid")
        assert sessions == [None] and observations["process"] is None
    finally:
        assert snapshot() == before


def test_cli_writes_evidence_without_replacing_existing_output(portable_replay, tmp_path, monkeypatch):
    from hook_routes import cli
    root = candidate(tmp_path / "review", [notice(["lore", "hook", "profile-notice"])])
    out = tmp_path / "evidence.txt"
    monkeypatch.setattr(cli, "load", lambda path, **_: TABLE)
    monkeypatch.setattr(equivalence, "DEFAULT_CASES", cases(tmp_path, ["clean-checkout"]))
    assert cli.main([*TRACKED_CLI, "equivalence", "--next", str(root), "--out", str(out)]) == 0
    evidence = out.read_bytes()
    assert b"policyEquivalence passed" in evidence
    assert cli.main([*TRACKED_CLI, "equivalence", "--next", str(root), "--out", str(out)]) == 1
    assert out.read_bytes() == evidence


def test_unrecorded_harness_version_cannot_receive_fixture_evidence(tmp_path):
    selected = cases(tmp_path, ["clean-checkout"])
    rows = json.loads(selected.read_bytes())
    rows[0]["version"] = "99.0.0"
    selected.write_text(json.dumps(rows))
    review = candidate(tmp_path / "review", [notice(["lore", "hook", "profile-notice"])])
    with pytest.raises(ValueError, match="fixture identity"):
        equivalence.run(TABLE, review, selected, scratch=tmp_path / "scratch", path_env=os.defpath)


def test_malformed_owner_reply_has_failed_evidence(portable_replay, tmp_path):
    portable_replay.update(receipts=[{"subscriber": "lore-profile", "status": 0, "stdout": "unexpected output"}],
                           stdout="", stderr="NOTICE_FAILED: lore-profile SessionStart INVALID_REPLY\n")
    row, = fake_profile(tmp_path)
    assert row.status == "failed"
    assert "INVALID_REPLY" in row.line

def test_dispatch_requires_private_process_namespace(tmp_path, monkeypatch):
    calls = []
    def inspect(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")
    monkeypatch.setattr(subprocess, "run", inspect)
    equivalence._sandbox(tmp_path, [(tmp_path / "package", Path("/packages/relay"))], "relay")
    command, = calls
    assert command[0] == "/usr/bin/bwrap"
    assert "--unshare-all" in command and command[command.index("--proc") + 1] == "/proc"


@pytest.mark.parametrize("target, flags", [
    ("/h/.local/bin", ["--ro-bind", "{source}", "/h/.local/bin"]),
    ("/usr/bin", ["--overlay-src", "/usr/bin", "--overlay-src", "{source}", "--ro-overlay", "/usr/bin"]),
])
def test_sandbox_keeps_its_toolchain_beside_bound_commands(tmp_path, monkeypatch, target, flags):
    calls = []
    def inspect(command, **kwargs):
        calls.append([str(word) for word in command])
        return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")
    monkeypatch.setattr(subprocess, "run", inspect)
    source = tmp_path / "listed-bin"
    binds = [(tmp_path / "package", Path("/packages/relay")), (source, Path(target))]
    equivalence._sandbox(tmp_path, binds, "relay")
    command, = calls
    expected = [word.format(source=source) for word in flags]
    assert any(command[i:i + len(expected)] == expected for i in range(len(command)))


@pytest.mark.parametrize("search_path, target", [
    (["/h/.local/bin", "/usr/bin"], "/h/.local/bin"),
    (["/usr/bin", "/h/bin"], "/usr/bin"),
    (["/bin"], "/usr/bin"),
    # relay passes over a listed directory that is absent, and the read-only toolchain cannot grow one.
    (["/usr/no-such-directory", "/h/bin"], "/h/bin"),
])
def test_owner_commands_come_first_in_a_schema_3_list(tmp_path, search_path, target):
    (source, where), = equivalence._listed(tmp_path, search_path)
    assert where == Path(target)
    names = {path.name for path in source.iterdir()}
    assert {"lore", "mindful", "tasks", "git-index-health", "harness-state-refresh"} <= names
    # owner.py runs /usr/bin/env, so the sandbox's own must stay there.
    assert ("env" in names) == (target != "/usr/bin")
    # relay's own presenters run the package under replay.
    assert os.readlink(source / "relay") == "/packages/relay/bin/relay.js"
    assert {os.readlink(path) for path in source.iterdir() if path.name != "relay"} == {"/fixture/owner.py"}


def test_a_list_the_replay_cannot_use_is_refused(tmp_path):
    with pytest.raises(ValueError, match="search path"):
        equivalence._listed(tmp_path, ["/usr/no-such-directory"])


@pytest.mark.parametrize("search_path", [None, ["/listed/one", "/usr/bin"]])
def test_owner_expects_the_files_list_as_a_subscribers_path(tmp_path, search_path):
    root = tmp_path / "fixture"
    inherited = f"{root}/fixture-bin:/usr/bin"
    listed = inherited if search_path is None else ":".join(search_path)
    env = {"HOME": str(root / "home"), "PATH": inherited, "LANG": "C.UTF-8"}
    for name in ("home", "owners", "candidate", "fixture-bin"):
        (root / name).mkdir(parents=True)
    executable(root / "owners/tasks", "print('owner ran')")
    shutil.copy2(CASES / "owner.py", root / "owner.py")
    (root / "fixture-bin/tasks").symlink_to("../owner.py")
    (root / "request.json").write_text(json.dumps({"harness": "codex", "selected": {}}))
    (root / "environment.json").write_text(json.dumps(env))
    config = {"schema": 2, "subscribers": []} if search_path is None else {"schema": 3, "searchPath": search_path, "subscribers": []}
    (root / "candidate/subscribers.json").write_text(json.dumps(config))

    def run(path):
        return subprocess.run([root / "fixture-bin/tasks"], env=dict(env, PATH=path), input=b"", capture_output=True).returncode
    assert run(inherited) == 0, "before relay starts, the native side's PATH"
    (root / "relay-started").touch()
    assert run(listed) == 0
    assert run(inherited if search_path else "/usr/bin") == 3


@pytest.mark.parametrize("start", ["hq", "system"])
def test_schema_3_file_replays_a_notice_through_its_search_path(schema_3_runtime, tmp_path, start):
    if not (shutil.which("git-index-health") and shutil.which("tasks") and _has_bwrap()):
        pytest.skip("an owner command or bwrap namespace is absent")
    search_path = TABLE.search_directories(Path.home()) if start == "hq" else ["/usr/bin", "/bin"]
    review = candidate(tmp_path / "candidate", [notice(["git-index-health", "--session-start"], "git-index-repair")],
                       version=PIN, search_path=search_path)
    row, = equivalence.run(TABLE, review, cases(tmp_path, ["index-needing-repair"]), scratch=tmp_path / "scratch",
                           path_env=os.environ["PATH"])
    assert row.status == "passed", row.line


def presenter(**purpose):
    return {"name": "addressed-delivery", "role": "guard", **purpose, "argv": ["relay", "addressed", "stop", "--include-notices"],
            "harnesses": ["claude-code"], "kinds": ["turn-end"], "nativeEvents": ["Stop"], "timeoutMs": 750}


def test_a_presenter_runs_beside_a_replayed_policy(schema_3_runtime, tmp_path):
    if not _has_bwrap():
        pytest.skip("the bwrap namespace is absent")
    refresh = {"name": "harness-state-refresh", "role": "observer", "registry": "occurrence", "argv": ["harness-state-refresh"],
               "harnesses": ["claude-code"], "kinds": ["turn-end"], "timeoutMs": 6000}
    review = candidate(tmp_path / "candidate", [refresh, presenter(purpose="addressed-delivery")], event="Stop", version=PIN,
                       search_path=TABLE.search_directories(Path.home()))
    policy, composition = equivalence.run(TABLE, review, cases(tmp_path, ["harness-state-refresh"], event="Stop"),
                                          scratch=tmp_path / "scratch", path_env=os.environ["PATH"])
    assert (policy.policy, policy.status) == ("refresh", "passed"), policy.line
    # relay ran its own presenter, which found no session here to present to: the replay has no harness ancestor.
    assert composition.status == "failed" and "addressed-delivery Stop UNCONFIRMED" in composition.line


def test_relays_presenter_command_is_known_only_by_its_purpose(tmp_path):
    review = candidate(tmp_path / "candidate", [presenter()], event="Stop")
    with pytest.raises(ValueError, match="unknown candidate subscriber argv"):
        equivalence.run(TABLE, review, cases(tmp_path, ["harness-state-refresh"], event="Stop"),
                        scratch=tmp_path / "scratch", path_env=os.environ["PATH"])


def test_sibling_failure_preserves_delivered_notice(portable_replay, tmp_path):
    portable_replay["stderr"] = "NOTICE_FAILED: stale SessionStart EXIT_4\n"
    review = candidate(tmp_path / "candidate", [notice(["lore", "hook", "profile-notice"]),
                                                notice(["lore", "hook", "stale-notice"], "stale")])
    rows = equivalence.run(TABLE, review, cases(tmp_path, ["clean-checkout"]), scratch=tmp_path / "scratch",
                           path_env=os.environ["PATH"])
    assert {r.policy: r.status for r in rows} == {"profile": "passed", "stale": "failed"}


def test_unchecked_subscriber_failure_keeps_case_result_and_fails_composition(portable_replay, tmp_path):
    portable_replay["stderr"] = "NOTICE_FAILED: stale SessionStart EXIT_4\n"
    context = "profile: unresolved — fixture\n"
    executable(Path.home() / "d/lore/hooks/claude-profile", "print('profile: unresolved — fixture')")
    portable_replay["receipts"][0]["stdout"] = json.dumps({"context": context})
    portable_replay["stdout"] = json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                                   "additionalContext": context}})
    review = candidate(tmp_path / "candidate", [notice(["lore", "hook", "profile-notice"]),
                                                notice(["lore", "hook", "stale-notice"], "stale")])
    rows = equivalence.run(TABLE, review, cases(tmp_path, ["profile-unresolved", "stale-lore-fragment"]),
                           scratch=tmp_path / "scratch", path_env=os.environ["PATH"])
    profile_case = [row for row in rows if "case=profile-unresolved " in row.line]
    assert [(r.policy, r.status) for r in profile_case] == [("profile", "passed"), ("composition", "failed")]
    assert "NOTICE_FAILED: stale" in profile_case[-1].line


def test_observer_programs_ignore_env_wrapped_ops_guard(tmp_path):
    observer = TABLE.subscribers["familiar"]
    guard = replace(observer, policy="ops-guard", role="guard",
                    argv=("env", "/usr/bin/python3", str(tmp_path / "relay-guard")))
    table = replace(TABLE, subscribers={"familiar": observer, "ops-guard": guard})

    assert equivalence._observer_programs(table, tmp_path) == {"env": tmp_path / "d/peer-c/bin/familiar"}


def test_an_observer_named_by_a_selection_is_found_through_the_host_list(tmp_path):
    """`familiar observe` names no package, so the replay binds the one the host's list runs."""
    program = tmp_path / "packages/peer-c/bin/familiar"
    executable(program, "")
    (tmp_path / "listed").mkdir()
    (tmp_path / "listed/familiar").symlink_to(program)
    name = TABLE.reconciliation_file
    source = TABLE.subscriber_files[name]
    entries = tuple(replace(e, argv=("familiar", "observe")) for e in source.subscribers if e.name == "familiar")
    chosen = replace(TABLE, subscriber_files={name: replace(source, subscribers=entries)},
                     subscribers={"familiar": TABLE.subscribers["familiar"]}, search_path=("~/absent", "~/listed"))
    config = {"subscribers": [{"name": "familiar", "role": "observer", "argv": ["familiar", "observe"]}]}
    assert equivalence._policies(chosen, config, tmp_path) == {"familiar": "existing"}
    assert equivalence._observer_programs(chosen, tmp_path) == {
        "env": tmp_path / "d/peer-c/bin/familiar", "familiar": program}
    with pytest.raises(ValueError, match="missing fixture owner command: familiar"):
        equivalence._observer_programs(replace(chosen, search_path=("~/absent",)), tmp_path)


def test_ops_donor_fixtures_match_manifest():
    ops_dir = CASES / "ops"
    manifest = json.loads((ops_dir / "manifest.json").read_bytes())
    assert manifest["kind"] == "ops-donors"
    assert set(manifest["files"]) == set(OPS_DONOR_FIXTURES)
    for relative in OPS_DONOR_FIXTURES:
        entry = manifest["files"][relative]
        path = ops_dir / relative
        assert not path.is_symlink() and path.is_file()
        assert entry["source"] == "ops"
        assert len(entry["commit"]) == 40
        assert sha256(path.read_bytes()).hexdigest() == entry["sha256"]
        assert bool(stat.S_IMODE(path.stat().st_mode) & 0o111) is entry["executable"]


def test_assets_copies_local_ops_donors_without_ops_checkout(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    binaries = tmp_path / "commands" / "bin"
    for name in ("mindful", "tasks"):
        executable(binaries / name, "pass")
    fixture = tmp_path / "fixture"
    equivalence._assets(TABLE, fixture, str(binaries),
                        {"halt": "halt", "mindful": "capture"}, home)

    ops_dir = CASES / "ops"
    manifest = json.loads((ops_dir / "manifest.json").read_bytes())["files"]
    for relative in OPS_DONOR_FIXTURES:
        replay = fixture / "home" / "d" / "ops" / relative
        assert replay.read_bytes() == (ops_dir / relative).read_bytes()
        expected_mode = 0o755 if manifest[relative]["executable"] else 0o644
        assert stat.S_IMODE(replay.stat().st_mode) == expected_mode
    assert not (home / "d" / "ops").exists()


def test_ops_donor_manifest_rejects_digest_mismatch(tmp_path, monkeypatch):
    donor_copy = tmp_path / "ops"
    shutil.copytree(CASES / "ops", donor_copy)
    target = donor_copy / "hooks/claude-sessionstart"
    target.write_bytes(target.read_bytes() + b"\n")
    monkeypatch.setattr(equivalence, "OPS_DONORS", donor_copy)
    with pytest.raises(ValueError, match="digest mismatch: hooks/claude-sessionstart"):
        equivalence._copy_ops_donors(("hooks/claude-sessionstart",), tmp_path / "dest")


@pytest.mark.parametrize(("mutation", "match"), [
    ("wrong-kind", "ops donor fixture manifest"),
    ("extra-key", "ops donor fixture manifest"),
    ("missing-entry", "missing ops donor fixture entry"),
    ("wrong-source", "invalid ops donor fixture metadata"),
    ("bad-commit", "invalid ops donor fixture metadata"),
    ("bad-sha256", "invalid ops donor fixture metadata"),
    ("string-exec", "invalid ops donor fixture metadata"),
    ("int-exec", "invalid ops donor fixture metadata"),
])
def test_ops_donor_manifest_rejects_missing_and_malformed_entries(tmp_path, monkeypatch, mutation, match):
    donor_copy = tmp_path / "ops"
    shutil.copytree(CASES / "ops", donor_copy)
    manifest_path = donor_copy / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    entry = manifest["files"]["hooks/claude-sessionstart"]
    if mutation == "wrong-kind":
        manifest["kind"] = "wrong"
    elif mutation == "extra-key":
        manifest["extra"] = True
    elif mutation == "missing-entry":
        del manifest["files"]["hooks/claude-sessionstart"]
    elif mutation == "wrong-source":
        entry["source"] = "lore"
    elif mutation == "bad-commit":
        entry["commit"] = "short"
    elif mutation == "bad-sha256":
        entry["sha256"] = "not-a-digest"
    elif mutation == "string-exec":
        entry["executable"] = "true"
    elif mutation == "int-exec":
        entry["executable"] = 1
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(equivalence, "OPS_DONORS", donor_copy)
    with pytest.raises(ValueError, match=match):
        equivalence._copy_ops_donors(("hooks/claude-sessionstart",), tmp_path / "dest")


@pytest.mark.parametrize("case", [
    "absolute",
    "parent-traversal",
    "leaf-symlink-inside",
    "leaf-symlink-outside",
    "dir-symlink-outside",
    "missing-file",
    "directory",
])
def test_ops_donor_manifest_rejects_unsafe_paths_and_symlinks(tmp_path, monkeypatch, case):
    donor_copy = tmp_path / "ops"
    shutil.copytree(CASES / "ops", donor_copy)
    manifest_path = donor_copy / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside\n")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "escaped").write_bytes(b"escaped\n")

    def entry_for(data):
        return {"source": "ops", "commit": "0" * 40, "sha256": sha256(data).hexdigest(), "executable": True}

    if case == "absolute":
        name = str(outside)
        manifest["files"][name] = entry_for(outside.read_bytes())
    elif case == "parent-traversal":
        name = "../outside"
        manifest["files"][name] = entry_for(outside.read_bytes())
    elif case == "leaf-symlink-inside":
        name = "hooks/claude-sessionstart"
        target = donor_copy / name
        target.unlink()
        target.symlink_to("capture-notice")
        manifest["files"][name] = entry_for((donor_copy / "hooks/capture-notice").read_bytes())
    elif case == "leaf-symlink-outside":
        name = "hooks/claude-sessionstart"
        target = donor_copy / name
        target.unlink()
        target.symlink_to(outside)
        manifest["files"][name] = entry_for(outside.read_bytes())
    elif case == "dir-symlink-outside":
        name = "linked/escaped"
        (donor_copy / "linked").symlink_to(outside_dir)
        manifest["files"][name] = entry_for(b"escaped\n")
    elif case == "missing-file":
        name = "hooks/claude-sessionstart"
        (donor_copy / name).unlink()
    elif case == "directory":
        name = "hooks/claude-sessionstart"
        target = donor_copy / name
        target.unlink()
        target.mkdir()
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(equivalence, "OPS_DONORS", donor_copy)
    with pytest.raises(ValueError, match="unsafe or missing ops donor fixture"):
        equivalence._copy_ops_donors((name,), tmp_path / "dest")


def test_native_profile_uses_deployed_checkout(tmp_path):
    deployed = tmp_path / "home" / "d" / "lore"
    replacement = tmp_path / "alternate"
    for tree, value in ((deployed, "native"), (replacement, "alternate")):
        (tree / "src/lore").mkdir(parents=True)
        (tree / "profiles").mkdir()
        (tree / "src/lore/identity").write_text(value)
        executable(tree / "hooks/claude-profile", "from pathlib import Path\nprint((Path(__file__).resolve().parents[1]/'src/lore/identity').read_text())")
        executable(tree / "bin/lore", "print('{}')")
    fixture = tmp_path / "fixture"
    equivalence._assets(TABLE, fixture, str(replacement / "bin") + os.pathsep + os.environ["PATH"],
                        {"profile": "profile"}, tmp_path / "home")
    output = subprocess.run([fixture / "home/d/lore/hooks/claude-profile"], text=True, capture_output=True,
                            env={"HOME": str(fixture / "home"), "PATH": os.defpath}, check=True)
    assert output.stdout == "native\n"
    assert (fixture / "replacement-lore/src/lore/identity").read_text() == "alternate"


def test_evidence_identifies_local_event_and_synthetic_changes(portable_replay, tmp_path):
    row, = fake_profile(tmp_path)
    assert "template=tools/fixtures/hook-equivalence/events.json" in row.line
    assert f"templateSha256={sha256((CASES / 'events.json').read_bytes()).hexdigest()}" in row.line
    assert "upstream=relay" in row.line and "model omitted" in row.line
    received = portable_replay["received"]
    assert f"payloadSha256={sha256(received.encode()).hexdigest()}" in row.line
    assert "model" not in json.loads(received)
    templates = json.loads((CASES / "events.json").read_bytes())
    stops = {(t["harness"], t["version"], t["sessionMode"]): t for t in templates if t["event"] == "Stop"}
    assert stops["codex", "0.168.0", "interactive"]["payload"]["stop_hook_active"] is False
    assert "stop_hook_active changed from true to false" in stops["codex", "0.168.0", "interactive"]["changes"]
    assert stops["claude-code", "2.1.325", "interactive"]["payload"]["background_tasks"] == []
    assert "session_crons omitted" in stops["claude-code", "2.1.325", "interactive"]["changes"]
    for mode in ("interactive", "non-interactive"):
        current = stops["claude-code", "2.1.331", mode]
        assert current["payload"]["prompt_id"] == "fixture-prompt"
        assert "prompt_id replaced with fixture-prompt" in current["changes"]
        assert "sha256=" in current["upstream"]


@pytest.mark.parametrize("diagnostics, delivered, code, profile_status", [
    (["registry: DEADLINE_EXCEEDED registry publication did not finish before the deadline",
      "SUBSCRIBER_SKIPPED: familiar skipped after registry failure"], True, 0, "passed"),
    (["SUBSCRIBER_FAILED: familiar exited exit 4", "familiar: fixture observer write failed"], True, 0, "passed"),
    (["registry: DEADLINE_EXCEEDED registry publication did not finish before the deadline",
      "SUBSCRIBER_SKIPPED: familiar skipped after registry failure"], False, 0, "failed"),
    (["registry: DEADLINE_EXCEEDED registry publication did not finish before the deadline",
      "SUBSCRIBER_SKIPPED: familiar skipped after registry failure"], True, 2, "failed"),
], ids=["publication", "observer-stderr", "undelivered", "unsuccessful-exit"])
def test_observer_failure_preserves_independent_delivery(portable_replay, tmp_path, monkeypatch,
                                                         diagnostics, delivered, code, profile_status):
    from hook_routes import cli
    familiar = Path.home() / "d/peer-c"          # the fixture observer's package
    for directory in ("src", "bin", "node_modules"):
        (familiar / directory).mkdir(parents=True)
    (familiar / "package.json").write_text("{}")
    observer = {"name": "familiar", "role": "observer", "registry": "snapshot",
                "argv": ["env", str(familiar / "bin/familiar"), "observe"],
                "kinds": ["session-start"], "harnesses": ["claude-code"], "timeoutMs": 2000}
    review = candidate(tmp_path / "review", [notice(["lore", "hook", "profile-notice"]), observer])
    monkeypatch.setattr(cli, "load", lambda path, **_: TABLE)
    monkeypatch.setattr(equivalence, "DEFAULT_CASES", cases(tmp_path, ["clean-checkout"]))
    portable_replay.update(stderr="\n".join(diagnostics) + "\n", code=code)
    if not delivered:
        portable_replay["stdout"] = ""
    evidence = tmp_path / "evidence.txt"
    assert cli.main([*TRACKED_CLI, "equivalence", "--next", str(review), "--out", str(evidence)]) == 1
    lines = evidence.read_text().splitlines()
    assert any(s.startswith(f"policyEquivalence {profile_status} ") and "policy=profile " in s for s in lines), lines
    if code == 0:
        composition, = [s for s in lines if s.startswith("composition failed ")]
        assert all(message in composition for message in diagnostics)
        # Another policy's native/relay observations never ride on the composition line.
        assert " native={" not in composition and " relay={" not in composition


def _referencing(root, address, event="SessionStart"):
    """A candidate whose only relay line names `address` on `event` without carrying its bytes."""
    command, script = TABLE.runtimes["v0.5.0"].argv(Path.home())
    settings = {"hooks": {event: [{"hooks": [{"type": "command", "timeout": 600,
        "command": f"'{command}' '{script}' hook --harness claude-code --outer-ms 600000 "
                   f"--subscribers '{Path.home() / '.config/relay' / address}' {event}"}]}]}}
    name = TABLE.homes["claude"].path
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(json.dumps(settings))
    (root / "manifest.json").write_text(json.dumps({"kind": "candidate", "files": {
        name: sha256((root / name).read_bytes()).hexdigest()}}))
    return root


def test_unchanged_live_composition_is_not_replayed(tmp_path):
    from hook_routes.render import subscriber_address, subscriber_bytes

    home = Path.home()
    live = TABLE.subscriber_files["donor-2-shared"]
    address = subscriber_address(live, subscriber_bytes(TABLE, live, home), home)
    files = equivalence._reviewed(_referencing(tmp_path / "candidate", address))
    assert list(equivalence._bindings(TABLE, files, home, tmp_path / "scratch")) == []


def test_live_composition_moved_to_another_event_is_refused(tmp_path):
    from hook_routes.render import subscriber_address, subscriber_bytes

    home = Path.home()
    live = TABLE.subscriber_files["donor-2-shared"]
    address = subscriber_address(live, subscriber_bytes(TABLE, live, home), home)
    files = equivalence._reviewed(_referencing(tmp_path / "candidate", address, "UserPromptSubmit"))
    with pytest.raises(ValueError, match="unknown candidate address"):
        list(equivalence._bindings(TABLE, files, home, tmp_path / "scratch"))


def test_address_neither_live_nor_in_the_candidate_is_refused(tmp_path):
    files = equivalence._reviewed(_referencing(tmp_path / "candidate", f"v0.5.0-{'0' * 12}/relay/subscribers.json"))
    with pytest.raises(ValueError, match="unknown candidate address"):
        list(equivalence._bindings(TABLE, files, Path.home(), tmp_path / "scratch"))


def test_cli_replays_against_the_candidate_slice_runtimes(tmp_path, monkeypatch):
    from hook_routes import cli

    slice_file = tmp_path / "candidate.toml"
    slice_file.write_text("""
        [runtimes."v9.9.9"]
        command = "/usr/bin/node"
        script = "~/.local/share/relay/v9.9.9/node_modules/relay/bin/relay.js"
        commit = "0000000000000000000000000000000000000000"
        subscriber_schema = 3
        """)
    seen = []
    monkeypatch.setattr(cli, "load", lambda path, **_: TABLE)
    monkeypatch.setattr(equivalence, "run", lambda table, *args, **kwargs: seen.append(table) or [])
    args = [*TRACKED_CLI, "equivalence", "--next", str(tmp_path), "--out"]
    assert cli.main([*args, str(tmp_path / "plain.txt")]) == 0
    assert cli.main([*args, str(tmp_path / "slice.txt"), "--candidate", str(slice_file)]) == 0
    assert ["v9.9.9" in table.runtimes for table in seen] == [False, True]


CLAIM = {"name": "tasks-claim-guard", "role": "guard", "argv": ["tasks", "hook", "claim-guard"],
         "harnesses": ["claude-code"], "kinds": ["turn-end"], "timeoutMs": 6000}


def test_a_policy_its_owner_replayed_is_reported_as_external(tmp_path):
    """tasks replays its own claim guard, so the command names that record instead of a fixture result."""
    review = candidate(tmp_path / "stop", [CLAIM], event="Stop")
    corpus = cases(tmp_path, ["harness-state-refresh"], event="Stop")

    def replay(evidence):
        return equivalence.run(TABLE, review, corpus, scratch=tmp_path / "scratch", path_env=os.environ["PATH"],
                               owner_evidence=evidence)

    row, = replay({"claim": "fx-00000b:guard-report.md"})
    assert (row.binding, row.policy, row.status) == ("claude/Stop", "claim", "external")
    assert row.line.startswith("policyEquivalence external claude/Stop claude-code policy=claim ")
    assert "evidence=fx-00000b:guard-report.md" in row.line and TABLE.runtimes["v0.5.0"].commit in row.line
    assert "configDigest=" in row.line
    with pytest.raises(ValueError, match="missing fixture coverage"):
        replay({})


@pytest.mark.parametrize("evidence, problem", [
    ({"profile": "fx-00000b:report.md"}, "fixture cases replay profile"),
    ({"other": "fx-00000b:report.md"}, "no candidate binding selects other"),
    ({"claim": "fx-00000b:report.md"}, "no candidate binding selects claim"),
])
def test_owner_evidence_stands_in_only_for_a_selected_policy_without_cases(portable_replay, tmp_path, evidence, problem):
    review = candidate(tmp_path / "candidate", [notice(["lore", "hook", "profile-notice"])])
    with pytest.raises(ValueError, match=problem):
        equivalence.run(TABLE, review, cases(tmp_path, ["clean-checkout"]), scratch=tmp_path / "scratch",
                        path_env=os.environ["PATH"], owner_evidence=evidence)


def test_cli_takes_owner_evidence_by_policy(tmp_path, monkeypatch, capsys):
    from hook_routes import cli
    seen = []
    row = equivalence.EvidenceLine("claude/Stop", "claim", "external", "policyEquivalence external")
    monkeypatch.setattr(cli, "load", lambda path, **_: TABLE)
    monkeypatch.setattr(equivalence, "run", lambda *_, owner_evidence, **__: seen.append(owner_evidence) or [row])
    args = [*TRACKED_CLI, "equivalence", "--next", str(tmp_path), "--out", str(tmp_path / "out.txt")]
    assert cli.main([*args, "--owner-evidence", "claim=fx-00000b:guard-report.md"]) == 0
    assert seen == [{"claim": "fx-00000b:guard-report.md"}]
    for wrong in ("claim", "claim=report.md", "claim=fx-00000b:", "claim=../x:report.md"):
        with pytest.raises(SystemExit):
            cli.main([*args[:-1], str(tmp_path / "other.txt"), "--owner-evidence", wrong])
        assert "policy=TASK:ATTACHMENT" in capsys.readouterr().err


def test_mapped_policy_without_case_is_refused(portable_replay, tmp_path):
    refresh = {"name": "harness-state-refresh", "role": "observer", "registry": "occurrence",
               "argv": ["harness-state-refresh"], "harnesses": ["claude-code"],
               "kinds": ["turn-end"], "timeoutMs": 6000}
    review = candidate(tmp_path / "stop", [CLAIM, refresh], event="Stop")
    with pytest.raises(ValueError, match=r"missing fixture coverage.*\['claim'\]"):
        equivalence.run(TABLE, review, cases(tmp_path, ["harness-state-refresh"], event="Stop"),
                        scratch=tmp_path / "scratch-stop", path_env=os.environ["PATH"])
    halt_review = candidate(tmp_path / "halt", [notice(["tasks", "hook", "halt-notice"], "tasks-halt-notice")])
    with pytest.raises(ValueError, match=r"missing fixture coverage.*\['halt'\]"):
        equivalence.run(TABLE, halt_review, cases(tmp_path, ["profile-unresolved"]),
                        scratch=tmp_path / "scratch-halt", path_env=os.environ["PATH"])


def test_default_cases_cover_halt_for_every_session_start_target():
    events = json.loads((CASES / "events.json").read_bytes())
    default_rows = json.loads((CASES / "cases.json").read_bytes())
    targets = {(e["harness"], e["version"], e["sessionMode"], e["payload"]["source"])
               for e in events if e["event"] == "SessionStart"}
    for harness, version, mode, start in sorted(targets):
        found = {r["case"] for r in default_rows if r["event"] == "SessionStart"
                 and (r["harness"], r["version"], r["sessionMode"], r["start"]) == (harness, version, mode, start)}
        assert found == set(equivalence.CASES) - {"harness-state-refresh"}, (harness, version, mode, start)


def test_clear_is_a_recorded_start_of_its_own(portable_replay, tmp_path):
    """/clear starts a session too, with its own payload; a corpus must say which start it replays."""
    review = candidate(tmp_path / "candidate", [notice(["lore", "hook", "profile-notice"])])

    def replay(**row):
        return equivalence.run(TABLE, review, cases(tmp_path, ["clean-checkout"], **row),
                               scratch=tmp_path / "scratch", path_env=os.environ["PATH"])

    line, = replay(version="2.1.353", start="clear")
    assert line.status == "passed" and " start=clear " in line.line
    sent = json.loads(portable_replay["received"])
    assert sent["source"] == "clear" and "model" not in sent
    for unrecorded in (dict(version="2.1.353"), dict(version="2.1.331", start="clear"),
                       dict(version="2.1.353", mode="non-interactive", start="clear")):
        with pytest.raises(ValueError, match="unrecorded fixture identity"):
            replay(**unrecorded)
    unnamed = cases(tmp_path, ["clean-checkout"])
    rows = json.loads(unnamed.read_bytes())
    del rows[0]["start"]
    unnamed.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="invalid fixture descriptor"):
        equivalence.run(TABLE, review, unnamed, scratch=tmp_path / "scratch", path_env=os.environ["PATH"])


def test_real_halt_replay_passes_for_clean_and_halted_project(schema_3_runtime, tmp_path, monkeypatch):
    if not (shutil.which("tasks") and _has_bwrap()):
        pytest.skip("tasks or bwrap namespace is absent")
    home = tmp_path / "home"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    sub = notice(["tasks", "hook", "halt-notice"], "tasks-halt-notice", harnesses=("codex",))
    review = candidate(tmp_path / "candidate", [sub], version=PIN,
                       search_path=TABLE.search_directories(home), home_key="codex")
    selected = cases(tmp_path, ["clean-checkout", "project-halted"],
                     harness="codex", version="0.177.4", mode="interactive")
    rows = equivalence.run(TABLE, review, selected, scratch=tmp_path / "scratch", path_env=os.environ["PATH"])
    assert [(r.policy, r.status) for r in rows] == [("halt", "passed"), ("halt", "passed")], rows
    assert any("case=clean-checkout " in r.line for r in rows)
    assert any("case=project-halted " in r.line for r in rows)
    assert not (home / "d" / "ops").exists()


@pytest.mark.parametrize("missing", ["tasks", "bwrap"])
def test_real_halt_replay_skips_when_tasks_or_bwrap_is_absent(tmp_path, monkeypatch, missing):
    home = tmp_path / "home"
    home.mkdir()
    bins = tmp_path / "bin"
    bins.mkdir()
    if missing != "tasks":
        executable(bins / "tasks", "pass")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bins))
    monkeypatch.setattr(
        "test_hook_routes_equivalence._has_bwrap",
        lambda: missing != "bwrap",
    )
    with pytest.raises(pytest.skip.Exception):
        test_real_halt_replay_passes_for_clean_and_halted_project(None, tmp_path / "run", monkeypatch)


def test_real_halt_replay_runs_without_ops_checkout_when_tasks_and_bwrap_are_present(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    bins = tmp_path / "bin"
    executable(bins / "tasks", "pass")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bins))
    monkeypatch.setattr("test_hook_routes_equivalence._has_bwrap", lambda: True)
    seen = []

    def stub_run(table, review, selected, *, scratch, path_env):
        seen.append((review, selected, path_env))
        return [
            equivalence.EvidenceLine("codex/SessionStart", "halt", "passed", "case=clean-checkout "),
            equivalence.EvidenceLine("codex/SessionStart", "halt", "passed", "case=project-halted "),
        ]

    monkeypatch.setattr(equivalence, "run", stub_run)
    test_real_halt_replay_passes_for_clean_and_halted_project(None, tmp_path / "run", monkeypatch)
    assert len(seen) == 1 and seen[0][2] == str(bins)
    assert not (home / "d" / "ops").exists()
