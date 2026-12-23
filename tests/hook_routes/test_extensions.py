"""The pi extension's route: one declaration that renders its pins and is checked as six relay lines."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from hook_routes.deploy import live_files
from hook_routes.preflight import run as preflight
from hook_routes.render import check_live, render_live
from hook_routes.rules import route_status, validate
from hook_routes.table import load, load_candidate
from hook_routes.verify import verify_live
from test_hook_routes_relay import PIN, installed_relay_package

ROOT = Path(__file__).resolve().parents[2]
COMMIT = json.loads((ROOT / "relay/package-lock.json").read_text())[
    "packages"]["node_modules/relay"]["resolved"].rpartition("#")[2]
OUTPUT = "harnesses/pi/relay.json"
WRAPPER = "harnesses/pi/extensions/relay.ts"
EVENTS = ["session_start", "agent_start", "agent_settled", "agent_settled:aborted", "agent_settled:error",
          "session_shutdown"]
PI_KINDS = ["session-start", "activity", "idle", "turn-end", "turn-error", "session-end"]
SECOND = '''
[subscribers.second-pi]
policy = "familiar"
role = "observer"
registry = "snapshot"
argv = ["familiar", "observe"]
timeoutMs = 100
'''


def table_text(*, timeout_ms=584, second=False, extension="", name="pi", **fields):
    fields = {"runtime": PIN, "subscriber_file": "pi-file", "output": OUTPUT,
              "owner": "fx-00000a", "grant": "fx-00000a:pi-activation"} | fields
    declared = "\n".join(f"{key} = {json.dumps(value)}" for key, value in fields.items() if value is not None)
    kinds = json.dumps(PI_KINDS)
    also = f', {{ name = "second-pi", harnesses = ["pi"], kinds = {kinds} }}' if second else ""
    return f'''
reconciliation_file = "reconcile"
search_path = ["~/bin"]

[runtimes."{PIN}"]
command = "/usr/bin/node"
script = "~/.local/share/relay/{PIN}/node_modules/relay/bin/relay.js"
commit = "{COMMIT}"
subscriber_schema = 3

[runtimes."v0.0.1"]
command = "/usr/bin/node"
script = "~/.local/share/relay/v0.0.1/node_modules/relay/bin/relay.js"
commit = "0000000000000000000000000000000000000000"
subscriber_schema = 2

[states.relay-hooks]
state = "existing"
owner = "fx-000008"
grant = "fx-000002"

[states.familiar]
state = "existing"
owner = "fx-000008"
grant = "fx-000002"

[subscribers.familiar-pi]
policy = "familiar"
role = "observer"
registry = "snapshot"
argv = ["familiar", "observe"]
timeoutMs = {timeout_ms}
{SECOND if second else ""}
[subscriber_files.pi-file]
runtime = "{PIN}"
output = "relay/subscribers.pi.template.json"
subscribers = [{{ name = "familiar-pi", harnesses = ["pi"], kinds = {kinds} }}{also}]

[subscriber_files.reconcile]
runtime = "{PIN}"
output = "relay/subscribers.reconcile.template.json"
subscribers = []

[subscriber_files.by-path]
path = "~/.config/relay/subscribers.json"
output = "relay/subscribers.by-path.template.json"
subscribers = []

[homes]

[extensions.{name}]
{declared}
{extension}'''


def table_at(tmp_path, **options):
    path = tmp_path / "local/harnesses/hook-routes.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(table_text(**options))
    return load(path)


def write_live(table, home):
    for output, data in render_live(table, home).items():
        (table.root / output).parent.mkdir(parents=True, exist_ok=True)
        (table.root / output).write_bytes(data)


def deployed_home(tmp_path):
    """A home with the pinned relay, the familiar command and nothing deployed."""
    package = installed_relay_package()
    home = tmp_path / "home"
    (home / ".local/share").mkdir(parents=True)
    (home / ".local/share/relay").symlink_to(package.parents[2])
    (home / "bin").mkdir()
    (home / "bin/familiar").write_text("#!/bin/sh\n")
    (home / "bin/familiar").chmod(0o755)
    return home


def test_render_names_the_node_package_and_deployed_file_of_one_release(tmp_path):
    home = Path("/h")
    table = table_at(tmp_path)
    [address] = [name for name in live_files(table, home)
                 if json.loads(live_files(table, home)[name])["subscribers"]]
    assert address.startswith(f"{PIN}-")
    assert json.loads(render_live(table, home)[OUTPUT]) == {
        "node": "/usr/bin/node",
        "package": f"/h/.local/share/relay/{PIN}/node_modules/relay",
        "subscribersPath": f"/h/.config/relay/{address}",
    }


def test_check_reports_a_changed_or_missing_render(tmp_path):
    table = table_at(tmp_path)
    write_live(table, tmp_path)
    assert check_live(table, tmp_path) == []
    (table.root / OUTPUT).write_text("{}\n")
    assert [(f.code, f.where) for f in check_live(table, tmp_path)] == [("hook-drift", OUTPUT)]
    (table.root / OUTPUT).unlink()
    assert [(f.code, f.where) for f in check_live(table, tmp_path)] == [("settings-read", OUTPUT)]


def test_a_table_without_extensions_renders_no_pins(tmp_path):
    path = tmp_path / "local/harnesses/hook-routes.toml"
    path.parent.mkdir(parents=True)
    path.write_text(table_text().partition("[extensions.pi]")[0])
    table = load(path)
    assert OUTPUT not in render_live(table, tmp_path)
    assert list(table.bindings()) == []


@pytest.mark.parametrize("options, message", [
    ({"name": "omp"}, "only pi"),
    ({"runtime": "v9.9.9"}, "unknown runtime"),
    ({"runtime": "v0.0.1"}, "differs"),
    ({"subscriber_file": "absent"}, "unknown subscriber file"),
    ({"subscriber_file": "by-path"}, "differs"),
    ({"output": "relay/subscribers.pi.template.json"}, "repeat an output path"),
    ({"output": "../relay.json"}, "outside the checkout"),
])
def test_the_table_refuses_a_malformed_extension(tmp_path, options, message):
    with pytest.raises(ValueError, match=message):
        table_at(tmp_path, **options)


@pytest.mark.parametrize("options", [{"grant": None}, {"extension": "timeout = 5"}])
def test_the_table_refuses_missing_and_unknown_extension_fields(tmp_path, options):
    with pytest.raises((TypeError, ValueError), match="grant|timeout"):
        table_at(tmp_path, **options)


def test_an_unknown_subscriber_in_the_extension_file_is_named(tmp_path):
    path = tmp_path / "local/harnesses/hook-routes.toml"
    path.parent.mkdir(parents=True)
    path.write_text(table_text().replace('{ name = "familiar-pi"', '{ name = "absent-pi"'))
    with pytest.raises(ValueError, match="unknown subscriber 'absent-pi'"):
        load(path)


def test_pi_is_an_extension_and_never_a_home(tmp_path):
    path = tmp_path / "local/harnesses/hook-routes.toml"
    path.parent.mkdir(parents=True)
    path.write_text(table_text().replace("[homes]", '[homes.pi]\nharness = "pi"\npath = "x.json"\nbindings = []'))
    with pytest.raises(ValueError, match="unknown harness 'pi'"):
        load(path)


@pytest.mark.parametrize("field", ["owner", "grant"])
def test_validate_needs_an_owner_and_a_grant(tmp_path, field):
    assert validate(table_at(tmp_path), home=tmp_path) == []
    findings = validate(table_at(tmp_path, **{field: " "}), home=tmp_path)
    assert {f.code for f in findings} == {"route-state"}
    assert {f.where.partition("[")[0] for f in findings} == {f"extensions.pi:{event}" for event in EVENTS}


def test_status_lists_each_forwarded_event_under_the_extension_grant(tmp_path):
    rows = route_status(table_at(tmp_path))
    assert {(row.home, row.event) for row in rows} == {("extensions.pi", event) for event in EVENTS}
    assert {row.policy for row in rows} == {"relay-hooks", "familiar"}
    assert {(row.state.kind, row.state.owner, row.state.grant) for row in rows} == {
        ("existing", "fx-00000a", "fx-00000a:pi-activation")}


def test_a_candidate_leaves_the_extension_alone(tmp_path):
    table = table_at(tmp_path)
    slice_ = tmp_path / "slice.toml"
    slice_.write_text("")
    assert load_candidate(table, slice_).extensions == table.extensions
    slice_.write_text('[extensions.pi]\nruntime = "x"\n')
    with pytest.raises(ValueError, match="unknown candidate fields: extensions"):
        load_candidate(table, slice_)


def preflight_findings(tmp_path, monkeypatch, **options):
    home = deployed_home(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("RELAY_INSTALL_ROOT", raising=False)
    table = table_at(tmp_path, **options)
    from hook_routes.deploy import deploy
    deploy(live_files(table, home), home)
    return preflight(table, home=home, path_env=os.defpath, next_dir=None), table, home


def test_preflight_admits_one_584_ms_observer_on_every_event(tmp_path, monkeypatch):
    findings, _, _ = preflight_findings(tmp_path, monkeypatch)
    assert findings == []


@pytest.mark.parametrize("options", [{"timeout_ms": 585}, {"second": True}])
def test_preflight_refuses_what_pi_hooks_cannot_fit(tmp_path, monkeypatch, options):
    findings, _, _ = preflight_findings(tmp_path, monkeypatch, **options)
    assert {f.code for f in findings} == {"relay-budget"}
    assert [f.where.partition("[")[0] for f in findings] == [f"extensions.pi:{event}" for event in EVENTS]
    assert all("inside 5000 ms" in f.message for f in findings)


def test_preflight_needs_the_deployed_file(tmp_path, monkeypatch):
    _, table, home = preflight_findings(tmp_path, monkeypatch)
    shutil.rmtree(home / ".config/relay")
    findings = preflight(table, home=home, path_env=os.defpath, next_dir=None)
    assert ("deployed-file", "pi-file") in {(f.code, f.where) for f in findings}


def test_verify_live_reads_both_home_links(tmp_path):
    from hook_routes.deploy import deploy
    home = tmp_path / "home"
    table = table_at(tmp_path)
    write_live(table, home)
    home.mkdir()
    deploy(live_files(table, home), home)

    def found(links):
        return {(f.code, f.where) for f in verify_live(table, home, links)}

    assert found({}) == {("unlinked", OUTPUT), ("unlinked", WRAPPER)}
    pins, wrapper = home / "relay.json", home / "relay.ts"
    links = {OUTPUT: pins, WRAPPER: wrapper}
    assert found(links) == {("settings-read", OUTPUT), ("settings-read", WRAPPER)}
    pins.symlink_to(table.root / OUTPUT)
    wrapper.symlink_to(ROOT / "harnesses/pi/extensions/absent.ts")
    assert found(links) == {("settings-read", WRAPPER)}
    wrapper.unlink()
    wrapper.symlink_to(ROOT / "harnesses/pi/extensions/harness-state.ts")
    assert found(links) == {("wrapper-drift", WRAPPER)}
    wrapper.unlink()
    wrapper.symlink_to(ROOT / WRAPPER)
    assert found(links) == set()


def test_the_command_line_finds_both_links_in_the_operator_overlay(tmp_path):
    checkout, home = tmp_path / "checkout", tmp_path / "home"
    for name in ("hook_routes", "home_links"):
        shutil.copytree(ROOT / "tools" / name, checkout / "tools" / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "tools/hook-routes", checkout / "tools")
    (checkout / WRAPPER).parent.mkdir(parents=True)
    shutil.copy(ROOT / WRAPPER, checkout / WRAPPER)
    (checkout / "links.toml").write_text('[harness.pi]\nhome = "~/.pi/agent"\n[harness.pi.links]\n')
    (checkout / "local/harnesses").mkdir(parents=True)
    (checkout / "local/harnesses/hook-routes.toml").write_text(table_text())
    (home / ".pi/agent/extensions").mkdir(parents=True)

    def tool(*args):
        return subprocess.run([sys.executable, str(checkout / "tools/hook-routes"), "--launch", str(checkout), *args],
                              env={"PATH": os.defpath, "HOME": str(home), "LANG": "C.UTF-8"},
                              capture_output=True, text=True)

    for command in (["render"], ["check"], ["deploy", "live"], ["status"]):
        done = tool(*command)
        assert done.returncode == 0, done.stderr
    done = tool("verify-live")
    assert done.returncode == 1 and f"{OUTPUT}: unlinked" in done.stderr and f"{WRAPPER}: unlinked" in done.stderr
    (checkout / "local/links.toml").write_text(
        f'[harness.pi.links]\n"relay.json" = "local/{OUTPUT}"\n"extensions/relay.ts" = "{WRAPPER}"\n')
    (home / ".pi/agent/relay.json").symlink_to(checkout / "local" / OUTPUT)
    done = tool("verify-live")
    assert done.returncode == 1 and f"{WRAPPER}: settings-read" in done.stderr and OUTPUT not in done.stderr
    (home / ".pi/agent/extensions/relay.ts").symlink_to(checkout / WRAPPER)
    done = tool("verify-live")
    assert done.returncode == 0, done.stderr
