"""Exercise the public API of the pinned relay installation."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import pytest

from hook_routes.table import Binding, Line, RouteState, Subscriber, load

CHECKOUT = Path(__file__).resolve().parents[1]
TABLE = CHECKOUT / "tools/fixtures/hook-routes/harnesses/hook-routes.toml"
# The standalone pin: the relay hq calls for admission and the host contract store.
PIN = json.loads((CHECKOUT / "relay/package.json").read_text())["dependencies"]["relay"].rpartition("#")[2]
# The file every live hook line but the donor-2 ones runs.
SHARED = "shared-v0.5.0-retired-guard"
RECORD = "claude-code.json"
BUILD = "claude-code.build.json"
CONTRACT_CHECKS = ("selection", "decode", "nativeReply", "liveDelivery", "retryFlag", "outerFailure")
OBSERVED = "2026-12-01"


def shared_table():
    """The live table reconciling through the shared hook file, whose runtime reads schema 2."""
    return replace(load(TABLE), reconciliation_file=SHARED)


def installed_relay_package(version=PIN, *, installs=None):
    """Return the installed relay package directory for `version`, failing in CI or skipping locally."""
    root = os.environ.get("HQ_TEST_RELAY_ROOT")
    base = Path(installs) if installs is not None else (Path(root) if root else Path.home() / ".local/share/relay")
    package = base / version / "node_modules/relay"
    if not (package / "package.json").is_file() or not (package / "bin/relay.js").is_file():
        if root:
            pytest.fail(f"missing required pinned relay test installation: {package}")
        pytest.skip(f"relay {version} is not installed")
    return package


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    package = installed_relay_package("v0.5.0")
    monkeypatch.setenv("HOME", str(tmp_path))
    # Admission runs on the standalone pin installed beside the hook runtimes, and reads a
    # contract store of the test's own, never the host's.
    monkeypatch.setenv("RELAY_INSTALL_ROOT", str(package.parents[2]))
    monkeypatch.setenv("RELAY_STATE_DIR", str(tmp_path / "relay-state"))
    return package


def cell(status="passed", at=OBSERVED):
    """One contract observation."""
    return {"status": status, "at": at, "evidence": [] if status == "not-applicable" else ["test fixture"]}


def contract_block(version, mode, commit, *, at=OBSERVED, drift=None):
    """Every check of both SessionStart routes observed at this version and relay session mode;
    `drift` names a (role, check) observed to fail."""
    routes = []
    for role in ("notice", "observer"):
        cells = {check: cell("not-applicable" if check == "retryFlag" else "passed", at) for check in CONTRACT_CHECKS}
        if drift and drift[0] == role:
            cells[drift[1]] = cell("drift", at)
        routes.append({"event": "SessionStart", "role": role, "cases": ["all"], "contextLimit": 10000, **cells})
    return {"version": version, "sessionMode": mode, "platform": sys.platform, "relayCommit": commit, "routes": routes}


def rewrite_record(directory, change, name=RECORD):
    path = directory / name
    path.write_text(json.dumps(change(json.loads(path.read_text()))))


def write_records(tmp_path, build, contract):
    """hq's build file holding this entry, beside the record copied from relay with this contract."""
    directory = tmp_path / "harnesses/qualification"
    directory.mkdir(parents=True)
    (directory / BUILD).write_text(json.dumps({"schema": 1, "harness": "claude-code", "entries": [
        {"source": {"relay": build["relayCommit"]}, "entry": build}]}))
    (directory / RECORD).write_text(json.dumps(
        {"schema": 2, "harness": "claude-code", "build": [], "contract": contract}))
    return directory


def write_store(*blocks, at):
    """The test's host contract store, holding these observations (0600 file in a 0700 directory)."""
    directory = Path(os.environ["RELAY_STATE_DIR"]) / "qualification"
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = directory / "claude-code.json"
    observations = [{"attempt": f"test-{i}", "at": at, "block": block} for i, block in enumerate(blocks)]
    path.write_text(json.dumps({"schema": 1, "harness": "claude-code", "observations": observations,
                                "attempts": {}, "resets": [], "alarms": [], "cutovers": []}))
    path.chmod(0o600)


def qualified_table(tmp_path, runtime):
    """A Claude Code SessionStart notice and observer binding on v0.5.0, with a schema-2 record
    that admits it at Claude Code 1.2.3 in both session modes."""
    table = shared_table()
    pin = "v0.5.0"
    table.runtimes[pin] = replace(table.runtimes[pin], script=str(runtime / "bin/relay.js"))
    selection = table.subscriber_files[table.reconciliation_file].subscribers[0]
    entries = tuple(replace(selection, name=name, kinds=["session-start"], tools=None,
                            harnesses=["claude-code"], nativeEvents=["SessionStart"])
                    for name in ("profile", "observer"))
    source = replace(table.subscriber_files[table.reconciliation_file], subscribers=entries)
    line = Line(("profile", "observer"), runtime=pin, subscriber_file="file", outer_ms=600000,
                timeout=600, relay_kind="session-start")
    binding = Binding("SessionStart", None, (line,))
    home = replace(table.homes["claude"], bindings=(binding,))
    table = replace(table, root=tmp_path, reconciliation_file="file", homes={"claude": home},
                    states={"profile": RouteState("relay", records=(RECORD,)),
                            "observer": RouteState("existing", owner="owner-123abc", grant="prior")},
                    subscribers={"profile": Subscriber("profile", "notice", ("true",), 500),
                                 "observer": Subscriber("observer", "observer", ("true",), 500, "occurrence")},
                    subscriber_files={"file": source})
    from hook_routes.render import subscriber_bytes
    digest = sha256(subscriber_bytes(table, source, tmp_path)).hexdigest()
    commit = table.runtimes[pin].commit
    passed = {"status": "passed", "evidence": ["test fixture"]}
    build = {"relayCommit": commit, "configDigest": digest, "platform": sys.platform,
             "routes": [{"event": "SessionStart", "role": role, "outerMs": 600000, "cases": ["all"],
                         "failure": passed, "cleanup": passed, "policyEquivalence": passed,
                         "latency": {"status": "passed", "evidence": ["host=a outerMs=600000"]}}
                        for role in ("notice", "observer")]}
    contract = [contract_block("1.2.3", mode, commit) for mode in ("interactive", "print")]
    return table, binding, write_records(tmp_path, build, contract)


@pytest.fixture
def schema_3_relay(tmp_path, runtime):
    """The live table and the installed relay that reads schema 3."""
    package = installed_relay_package(PIN, installs=runtime.parents[2])
    table = load(TABLE)
    table.runtimes[PIN] = replace(table.runtimes[PIN], script=str(package / "bin/relay.js"))
    return table, package


def on_pin(source):
    """The file as the pinned relay takes it: its schema, without the OpenCode selector it refuses."""
    return replace(source, runtime=PIN,
                   subscribers=tuple(entry for entry in source.subscribers if entry.harnesses != ["opencode"]))


def test_schema_3_package_passes_the_pin_checks(schema_3_relay, tmp_path):
    from hook_routes.relay_runtime import package_for
    table, package = schema_3_relay
    assert package_for(table, PIN, tmp_path) == package


def test_schema_3_relay_loads_the_rendered_file(schema_3_relay, tmp_path):
    from hook_routes.relay_runtime import call
    from hook_routes.render import subscriber_bytes
    table, package = schema_3_relay
    for name, source in table.subscriber_files.items():
        data = subscriber_bytes(table, on_pin(source), tmp_path)
        config = json.loads(data)
        assert config["schema"] == 3 and config["searchPath"][0] == f"{tmp_path}/.local/bin"
        path = tmp_path / name / "relay/subscribers.json"
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_bytes(data)
        path.chmod(0o600)
        call(package, "load", {"path": str(path)})
        # The same bytes with a list relay refuses do not load, so the check above is the list's too.
        path.write_bytes(json.dumps(dict(config, searchPath=["~/bin"])).encode())
        with pytest.raises(ValueError, match=r"searchPath\[0\]"):
            call(package, "load", {"path": str(path)})


def test_schema_3_relay_admits_todays_bindings(schema_3_relay, tmp_path):
    from hook_routes.qualification import admit_binding
    from hook_routes.render import subscriber_bytes
    table, package = schema_3_relay
    files = {name: on_pin(source) for name, source in table.subscriber_files.items()}
    bindings = set()
    for _, home, _, binding in table.bindings():
        for line in binding.lines:
            if line.kind == "relay":
                data = subscriber_bytes(table, files[line.subscriber_file], tmp_path)
                admit_binding(table, home, binding, replace(line, runtime=PIN), files, data, package)
                bindings.add((home.harness, line.relay_event or binding.event, line.outer_ms))
    assert len(bindings) >= 15


def test_helper_refuses_unexported_path(runtime):
    from hook_routes.relay_runtime import call
    with pytest.raises(ValueError, match="unsupported operation"):
        call(runtime, "./src/index.js", {})


def test_budget_admits_today_bindings(runtime, tmp_path):
    from hook_routes.qualification import admit_binding
    from hook_routes.render import subscriber_bytes
    table = load(TABLE)
    bindings = set()
    for _, home, _, binding in table.bindings():
        for line in binding.lines:
            if line.kind == "relay":
                source = table.subscriber_files[line.subscriber_file]
                admit_binding(table, home, binding, line, table.subscriber_files,
                              subscriber_bytes(table, source, tmp_path), runtime)
                bindings.add((home.harness, line.relay_event or binding.event, line.outer_ms))
    assert len(bindings) >= 15


def test_qualify_accepts_matching_record(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    assert check_binding(table, binding, directory) == []


def _build(field, value):
    def change(directory):
        def rewrite(document):
            document["entries"][0]["entry"][field] = value
            return document
        rewrite_record(directory, rewrite, BUILD)
    return change


def _without_print(directory):
    rewrite_record(directory, lambda record: dict(
        record, contract=[block for block in record["contract"] if block["sessionMode"] != "print"]))


@pytest.mark.parametrize(("change", "expected"), [
    (_build("relayCommit", "e" * 40), "no build result at the installation's relayCommit"),
    (_build("configDigest", "f" * 64), "no build result for the installation's configDigest"),
    (_build("platform", "other"), "no build result on the installation's platform"),
    (_without_print, "non-interactive: relay qualify: unqualified route (claude-code,SessionStart,notice,600000): "
                     "selection is unknown at 1.2.3 print")],
    ids=["commit_mismatch", "digest_mismatch", "platform", "single_session_mode"])
def test_qualify_refuses_identity_mismatch(tmp_path, runtime, change, expected):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    change(directory)
    findings = check_binding(table, binding, directory)
    assert findings and all(f.code == "qualification" for f in findings)
    assert expected in str(findings)


def test_qualify_refuses_a_schema_1_record(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    rewrite_record(directory, lambda record: dict(record, schema=1))
    assert "schema 1 is no longer read" in str(check_binding(table, binding, directory))


def test_qualify_needs_one_record_per_harness(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    table = replace(table, states={**table.states, "profile": RouteState("relay", records=(RECORD, "other.json"))})
    assert "one qualification record, not 2" in str(check_binding(table, binding, directory))


def test_qualify_needs_the_harness_own_record(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    table = replace(table, states={**table.states, "profile": RouteState("relay", records=("codex.json",))})
    assert f"cites {RECORD}, not codex.json" in str(check_binding(table, binding, directory))


def test_a_release_entry_in_the_copied_record_changes_no_verdict(tmp_path, runtime):
    # The pinned relay cannot parse one: it needs policy equivalence for every entry.
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    passed, exempt = {"status": "passed", "evidence": ["x"]}, {"status": "not-applicable", "evidence": []}
    release = {"relayCommit": "e" * 40, "configDigest": None, "platform": sys.platform,
               "routes": [{"event": "SessionStart", "role": "notice", "outerMs": 600000, "cases": [], "failure": passed,
                           "cleanup": passed, "latency": exempt, "policyEquivalence": exempt}]}
    rewrite_record(directory, lambda record: dict(record, build=[release]))
    assert check_binding(table, binding, directory) == []


def test_qualify_refuses_missing_observer_row(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)

    def drop_observer(record):
        for block in record["contract"]:
            block["routes"] = [route for route in block["routes"] if route["role"] != "observer"]
        return record
    rewrite_record(directory, drop_observer)
    assert "(claude-code,SessionStart,observer,600000)" in str(check_binding(table, binding, directory))


def test_print_mode_drift_is_a_finding(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    commit = table.runtimes["v0.5.0"].commit

    def drift_in_print(record):
        record["contract"] = [contract_block("1.2.3", "interactive", commit),
                              contract_block("1.2.3", "print", commit, drift=("notice", "liveDelivery"))]
        return record
    rewrite_record(directory, drift_in_print)
    finding, = check_binding(table, binding, directory, versions={"claude-code": "1.2.3"})
    assert finding.code == "qualification" and finding.blocking
    assert f"{RECORD} non-interactive:" in finding.message
    assert "liveDelivery drifted at 1.2.3" in finding.message


def test_earlier_version_evidence_is_carried_with_warnings(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    findings = check_binding(table, binding, directory, versions={"claude-code": "1.2.4"})
    assert findings and {f.code for f in findings} == {"qualification-carried"}
    assert not any(f.blocking for f in findings)
    for mode, relay_mode in (("interactive", "interactive"), ("non-interactive", "print")):
        warnings = [f.message for f in findings if f.message.startswith(f"{RECORD} {mode}:")]
        assert {role for role in ("notice", "observer") if any(f",SessionStart,{role}," in w for w in warnings)} == {
            "notice", "observer"}
        assert all(f"claude-code 1.2.4 {relay_mode} is admitted on carried evidence" in w and "from 1.2.3" in w
                   for w in warnings)


def test_host_store_drift_refuses_the_same_record(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    write_store(at="2026-12-02T00:00:00Z")
    assert check_binding(table, binding, directory, versions={"claude-code": "1.2.3"}) == []
    block = contract_block("1.2.3", "print", table.runtimes["v0.5.0"].commit, at="2026-12-02T00:00:00Z",
                           drift=("observer", "decode"))
    write_store(block, at="2026-12-02T00:00:00Z")
    finding, = check_binding(table, binding, directory, versions={"claude-code": "1.2.3"})
    assert finding.code == "qualification"
    assert f"{RECORD} non-interactive:" in finding.message and "decode drifted at 1.2.3" in finding.message


def test_qualify_refuses_false_selector_coverage(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    changed = replace(binding, lines=(replace(binding.lines[0], relay_kind="idle"),))
    table = replace(table, homes={"claude": replace(table.homes["claude"], bindings=(changed,))})
    assert "session-start" in str(check_binding(table, changed, directory))


def test_qualify_refuses_legacy_address(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    table.subscriber_files["file"] = replace(table.subscriber_files["file"],
                                            path="~/.config/relay/v0.5.0/relay/subscribers.json", runtime=None)
    assert "digest-addressed" in str(check_binding(table, binding, directory))


# Design revision 9: admission reads the committed record, the probing host's shared
# observations file beside it, then the host contract store.
SHARED_OBSERVATIONS = "claude-code.observations.json"


def write_shared(directory, *blocks, at="2026-12-04T00:00:00Z"):
    """The shared observations file the probing host promotes into, beside the record."""
    observations = [{"attempt": f"shared-{i}", "at": at, "block": block} for i, block in enumerate(blocks)]
    (directory / SHARED_OBSERVATIONS).write_text(json.dumps({"schema": 1, "harness": "claude-code",
                                                             "observations": observations}))


def unknown_block(version, mode, commit, *, at="2026-12-04"):
    """A block whose every applicable cell the run could not establish (SessionStart has no retryFlag)."""
    block = contract_block(version, mode, commit, at=at)
    for route in block["routes"]:
        for check in CONTRACT_CHECKS:
            if check != "retryFlag":
                route[check] = {"status": "unknown", "at": at, "evidence": ["the run could not start the harness"]}
    return block


def stop_block(version, mode, commit, *, at=OBSERVED, drift=None):
    cells = {check: cell("passed", at) for check in CONTRACT_CHECKS}
    if drift:
        cells[drift] = cell("drift", at)
    return {"version": version, "sessionMode": mode, "platform": sys.platform, "relayCommit": commit,
            "routes": [{"event": "Stop", "role": "observer", "cases": ["all"], "contextLimit": None, **cells}]}


def stop_table(tmp_path, runtime):
    """A Claude Code Stop observer binding on v0.5.0. Stop fails closed on relay's own failure,
    so admission needs retryFlag observed at the installed version; the record observed 1.2.3."""
    table = shared_table()
    pin = "v0.5.0"
    table.runtimes[pin] = replace(table.runtimes[pin], script=str(runtime / "bin/relay.js"))
    selection = table.subscriber_files[table.reconciliation_file].subscribers[0]
    entry = replace(selection, name="watcher", kinds=["turn-end"], tools=None, harnesses=["claude-code"],
                    nativeEvents=["Stop"])
    source = replace(table.subscriber_files[table.reconciliation_file], subscribers=(entry,))
    line = Line(("watcher",), runtime=pin, subscriber_file="file", outer_ms=600000, timeout=600,
                relay_kind="turn-end")
    binding = Binding("Stop", None, (line,))
    home = replace(table.homes["claude"], bindings=(binding,))
    table = replace(table, root=tmp_path, reconciliation_file="file", homes={"claude": home},
                    states={"watcher": RouteState("relay", records=(RECORD,))},
                    subscribers={"watcher": Subscriber("watcher", "observer", ("true",), 500, "occurrence")},
                    subscriber_files={"file": source})
    from hook_routes.render import subscriber_bytes
    digest = sha256(subscriber_bytes(table, source, tmp_path)).hexdigest()
    commit = table.runtimes[pin].commit
    passed = {"status": "passed", "evidence": ["test fixture"]}
    build = {"relayCommit": commit, "configDigest": digest, "platform": sys.platform,
             "routes": [{"event": "Stop", "role": "observer", "outerMs": 600000, "cases": ["all"],
                         "failure": passed, "cleanup": passed, "policyEquivalence": passed,
                         "latency": {"status": "passed", "evidence": ["host=a outerMs=600000"]}}]}
    contract = [stop_block("1.2.3", mode, commit) for mode in ("interactive", "print")]
    return table, binding, write_records(tmp_path, build, contract)


def test_shared_file_pass_admits_a_fail_closed_stop_route_with_an_empty_store(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = stop_table(tmp_path, runtime)
    versions = {"claude-code": "1.2.4"}
    waiting = check_binding(table, binding, directory, versions=versions)
    assert {f.code for f in waiting} == {"qualification"} and all(f.blocking for f in waiting)
    assert all("needs retryFlag passed, observed at 1.2.4" in f.message for f in waiting)
    commit = table.runtimes["v0.5.0"].commit
    write_shared(directory, *(stop_block("1.2.4", mode, commit, at="2026-12-04") for mode in ("interactive", "print")))
    assert check_binding(table, binding, directory, versions=versions) == []


def test_shared_file_drift_refuses(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = stop_table(tmp_path, runtime)
    commit = table.runtimes["v0.5.0"].commit
    write_shared(directory, stop_block("1.2.4", "interactive", commit, at="2026-12-04"),
                 stop_block("1.2.4", "print", commit, at="2026-12-04", drift="decode"))
    finding, = check_binding(table, binding, directory, versions={"claude-code": "1.2.4"})
    assert finding.code == "qualification" and finding.blocking
    assert f"{RECORD} non-interactive:" in finding.message and "decode drifted at 1.2.4" in finding.message


def test_shared_file_unknown_leaves_carried_findings_non_blocking(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    commit = table.runtimes["v0.5.0"].commit
    write_shared(directory, *(unknown_block("1.2.4", mode, commit) for mode in ("interactive", "print")))
    findings = check_binding(table, binding, directory, versions={"claude-code": "1.2.4"})
    assert findings and {f.code for f in findings} == {"qualification-carried"}
    assert not any(f.blocking for f in findings)


def test_static_check_takes_the_newest_conclusive_version_across_sources(tmp_path, runtime):
    from hook_routes.qualification import check_binding
    table, binding, directory = qualified_table(tmp_path, runtime)
    commit = table.runtimes["v0.5.0"].commit

    def add_unknown_newer(record):
        record["contract"] += [unknown_block("1.2.5", mode, commit) for mode in ("interactive", "print")]
        return record
    rewrite_record(directory, add_unknown_newer)
    write_shared(directory, *(contract_block("1.2.4", mode, commit, at="2026-12-04") for mode in ("interactive", "print")))
    # No installed version observed: the static check admits at 1.2.4, the newest version with a
    # conclusive observation, observed in the shared file, not at the unknown-only 1.2.5.
    assert check_binding(table, binding, directory) == []
