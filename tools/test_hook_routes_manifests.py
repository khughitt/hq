"""Describe a route's change from two compositions, and hand the description to relay's tools."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from hook_routes import composition as recorded, manifests
from hook_routes.composition import COMPOSITION, Binding, Composition, Home, Line, Relay, Subscriber
from hook_routes.manifests import Branch, Inexpressible, baseline_at, check_expressible, describe
from hook_routes.render import composition, render_live
from hook_routes.table import load

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tools/fixtures/hook-routes"
TABLE = FIXTURE / "harnesses/hook-routes.toml"
RELAY = Branch("deployed-relay", "deployed-relay")


def sub(name, policy, role, purpose=None):
    return Subscriber(name, policy, role, purpose)


FAMILIAR = sub("familiar", "familiar", "observer")
NOTICES = (
    sub("tasks-halt-notice", "claude-sessionstart", "notice"), sub("lore-stale-notice", "claude-sessionstart", "notice"),
    sub("git-index-repair", "claude-sessionstart", "notice"), sub("lore-profile-notice", "claude-profile", "notice"),
    sub("mindful-capture-notice", "capture-notice", "notice"),
)
CLAIM = sub("tasks-claim-guard", "claim-guard", "guard")
REFRESH = sub("harness-state-refresh", "harness-state-refresh", "observer")
FAMILIAR_AGY = sub("familiar-agy", "familiar", "observer")
ADDRESSED = sub("addressed-delivery", "relay-addressed", "guard", "addressed-delivery")


def native(*policies, command=None):
    return Line(policies, command or f"run {' '.join(policies)}")


def relayed(runtime, event, *subscribers):
    """A relay line and the subscribers it selects, as a render records them."""
    relay = Relay(runtime, "c" * 40, event, runtime.encode().hex().ljust(64, "0"),
                  f"{runtime}-0123456789ab/relay/subscribers.json", 600000, subscribers)
    policies = ("relay-hooks", *dict.fromkeys(subscriber.policy for subscriber in subscribers))
    return Line(policies, f"node relay.js hook --subscribers {runtime} {event}", 600, relay)


def wired(name, harness, *bindings):
    """One home's composition, written by hand: (event, matcher, lines) per group."""
    return Composition({name: Home(harness, f"harnesses/{name}/settings.json", tuple(
        Binding(event, matcher, tuple(lines)) for event, matcher, lines in bindings))})


def claude(runtime, *, start, stop=(FAMILIAR, CLAIM, REFRESH)):
    """The Claude Code SessionStart and Stop routes relay-d61e2f measured: `start` is the matcher
    of the notices line and the relay line, which the cutover widened onto `clear`."""
    return wired(
        "claude", "claude-code",
        ("SessionStart", "startup|resume|clear", [native("checkout-rules")]),
        ("SessionStart", start, [native("tasks-notices")]),
        ("SessionStart", start, [relayed(runtime, "SessionStart", FAMILIAR, *NOTICES)]),
        ("Stop", None, [relayed(runtime, "Stop", *stop)]),
        ("Stop", None, [native("turn-pause")]),
    )


def agy(runtime, *added, refresh="refresh", healing=True):
    """agy's two events: a native refresh line, then the relay line."""
    start = [("SessionStart", None, [native("agy-healing", command=refresh)])] if healing else []
    return wired(
        "agy", "agy", *start,
        ("SessionStart", None, [relayed(runtime, "SessionStart", FAMILIAR_AGY, *NOTICES[3:], *added)]),
        ("Stop", None, [native("agy-healing", "agy-harness-state-refresh", command=refresh)]),
        ("Stop", None, [relayed(runtime, "Stop", FAMILIAR_AGY, CLAIM)]),
    )


def pairs(*subscribers):
    return tuple((f"deployed-relay:{subscriber.name}", subscriber.name) for subscriber in subscribers)


def test_describes_the_claude_cutover_relay_d61e2f_measured():
    before, after = claude("v0.5.0", start="startup|resume"), claude("v0.16.0", start="startup|resume|clear")

    start, clear = describe(before, after, "claude", "SessionStart")
    assert (start.harness, start.event, start.case, start.cases) == ("claude-code", "SessionStart", None, ("startup", "resume"))
    assert start.baseline == (Branch("checkout-rules", "native"), Branch("tasks-notices", "native"), RELAY)
    assert start.paired == pairs(FAMILIAR, *NOTICES)
    assert (start.added, start.notices, start.observers, start.candidate_only) == ((), (), (), None)
    assert (start.deployed.runtime, start.candidate.runtime) == ("v0.5.0", "v0.16.0")

    # `clear` ran no relay before: its relay work is all new, and so is the native line widened onto it.
    assert (clear.case, clear.cases) == ("clear", ("clear",))
    assert clear.baseline == (Branch("checkout-rules", "native"),)
    assert clear.added == (Branch("tasks-notices", "native"),)
    assert clear.paired == () and clear.deployed is None
    assert clear.notices == tuple(notice.name for notice in NOTICES) and clear.observers == ("familiar",)
    # relay reads which cases the replaced deployment relayed from the inventory.
    assert start.relayed_cases == clear.relayed_cases == ("startup", "resume")

    stop, = describe(before, after, "claude", "Stop")
    assert (stop.case, stop.cases, stop.relayed_cases) == (None, ("all",), None)
    assert stop.baseline == (RELAY, Branch("turn-pause", "native"))
    assert stop.paired == pairs(FAMILIAR, CLAIM, REFRESH)
    assert (stop.added, stop.notices, stop.observers, stop.candidate_only) == ((), (), (), None)


def test_describes_the_agy_composition_without_a_bridge():
    # The refresh line's command changes; its policies still run natively, so it is retained.
    before, after = agy("v0.13.0"), agy("v0.16.0", refresh="refresh --quiet")
    start, = describe(before, after, "agy", "SessionStart")
    assert (start.harness, start.case, start.cases) == ("agy", None, ("all",))
    assert start.baseline == (Branch("agy-healing", "native"), RELAY)
    assert start.paired == pairs(FAMILIAR_AGY, *NOTICES[3:])
    stop, = describe(before, after, "agy", "Stop")
    assert stop.baseline == (Branch("agy-healing+agy-harness-state-refresh", "native"), RELAY)
    assert stop.paired == pairs(FAMILIAR_AGY, CLAIM)
    for route in (start, stop):
        assert (route.added, route.notices, route.observers, route.candidate_only) == ((), (), (), None)


def test_a_policy_that_moves_into_relay_is_one_migrating_branch_per_subscriber():
    before = wired("claude", "claude-code",
                   ("SessionStart", None, [native("claude-sessionstart")]),
                   ("SessionStart", None, [native("claude-profile")]),
                   ("SessionStart", None, [relayed("v0.5.0", "SessionStart", FAMILIAR)]))
    after = wired("claude", "claude-code", ("SessionStart", None, [relayed("v0.16.0", "SessionStart", FAMILIAR, *NOTICES[:4])]))
    route, = describe(before, after, "claude", "SessionStart")
    moved = [f"claude-sessionstart.{notice.name}" for notice in NOTICES[:3]] + ["claude-profile.lore-profile-notice"]
    assert route.baseline == (*(Branch(name, "native", migrates=True) for name in moved), RELAY)
    assert route.paired == (*zip(moved, (notice.name for notice in NOTICES[:4])), *pairs(FAMILIAR))
    assert route.notices == ()


def test_a_new_notice_is_declared():
    extra = sub("extra-notice", "capture-notice", "notice")
    route, = describe(agy("v0.16.0"), agy("v0.16.0", extra), "agy", "SessionStart")
    assert route.notices == ("extra-notice",) and route.observers == ()
    assert route.paired == pairs(FAMILIAR_AGY, *NOTICES[3:])


def test_a_new_guard_is_inexpressible():
    with pytest.raises(Inexpressible, match="adds the guard extra-guard"):
        describe(agy("v0.16.0"), agy("v0.16.0", sub("extra-guard", "claim-guard", "guard")), "agy", "SessionStart")


def test_a_new_addressed_stop_guard_is_candidate_only():
    before = claude("v0.16.0", start="startup|resume")
    after = claude("v0.16.0", start="startup|resume", stop=(FAMILIAR, CLAIM, REFRESH, ADDRESSED))
    route, = describe(before, after, "claude", "Stop")
    assert route.candidate_only == "candidate:addressed-delivery"
    assert route.paired == pairs(FAMILIAR, CLAIM, REFRESH) and route.notices == ()


def test_a_dropped_policy_is_inexpressible():
    with pytest.raises(Inexpressible, match="the baseline runs agy-healing"):
        describe(agy("v0.16.0"), agy("v0.16.0", healing=False), "agy", "SessionStart")
    # A subscriber the candidate no longer runs is dropped work too.
    after = claude("v0.16.0", start="startup|resume", stop=(FAMILIAR, REFRESH))
    with pytest.raises(Inexpressible, match="the baseline runs tasks-claim-guard"):
        describe(claude("v0.5.0", start="startup|resume"), after, "claude", "Stop")
    unrelayed = wired("claude", "claude-code", ("Stop", None, [native("turn-pause")]))
    with pytest.raises(Inexpressible, match="the candidate does not relay"):
        describe(claude("v0.5.0", start="startup|resume"), unrelayed, "claude", "Stop")


def test_a_native_line_is_one_command_on_both_sides():
    def stop(*lines, relay=(FAMILIAR_AGY, CLAIM)):
        return wired("agy", "agy", *(("Stop", None, [line]) for line in lines),
                     ("Stop", None, [relayed("v0.16.0", "Stop", *relay)]))
    joined = stop(native("harness-state-refresh", "agy-healing"))
    split = stop(native("agy-healing"), native("harness-state-refresh"))
    # One command that becomes two, or two that become one, would be timed as the command count it was.
    with pytest.raises(Inexpressible, match="Stop: the baseline runs the native lines harness-state-refresh\\+agy-healing "
                                            "and the candidate agy-healing, harness-state-refresh"):
        describe(joined, split, "agy", "Stop")
    with pytest.raises(Inexpressible, match="the candidate harness-state-refresh\\+agy-healing"):
        describe(split, joined, "agy", "Stop")
    # New work on a line that stays would be timed as a command of its own.
    widened = stop(native("harness-state-refresh", "agy-healing", "agy-extra"))
    with pytest.raises(Inexpressible, match="Stop: the candidate adds agy-extra to the native line "
                                            "harness-state-refresh\\+agy-healing"):
        describe(joined, widened, "agy", "Stop")

    # The same policies in another order are the same command.
    route, = describe(joined, stop(native("agy-healing", "harness-state-refresh")), "agy", "Stop")
    assert route.baseline == (Branch("harness-state-refresh+agy-healing", "native"), RELAY) and route.added == ()
    # A line that partly moves into relay stays one command, beside the branch that migrates.
    route, = describe(joined, stop(native("agy-healing"), relay=(FAMILIAR_AGY, CLAIM, REFRESH)), "agy", "Stop")
    assert route.baseline == (Branch("agy-healing", "native"),
                              Branch("harness-state-refresh.harness-state-refresh", "native", migrates=True), RELAY)


def test_an_event_neither_side_relays_is_no_route():
    with pytest.raises(ValueError, match="relays nothing on PreCompact"):
        describe(agy("v0.13.0"), agy("v0.16.0"), "agy", "PreCompact")
    with pytest.raises(ValueError, match="no home codex"):
        describe(agy("v0.13.0"), agy("v0.16.0"), "codex", "Stop")


def test_a_named_route_key_describes_its_own_matcher_value():
    wiring = wired("claude", "claude-code",
                   ("Notification", "idle_prompt", [relayed("v0.16.0", "Notification:idle_prompt", FAMILIAR)]),
                   ("Notification", "permission_prompt", [relayed("v0.16.0", "Notification:permission_prompt", FAMILIAR)]))
    route, = describe(wiring, wiring, "claude", "Notification:idle_prompt")
    assert (route.event, route.case, route.cases) == ("Notification:idle_prompt", None, ("idle_prompt",))
    assert route.paired == pairs(FAMILIAR) and route.candidate.event == "Notification:idle_prompt"
    # The native event names neither relay line.
    with pytest.raises(ValueError, match="Notification: the baseline runs relay lines this route key does not name once"):
        describe(wiring, wiring, "claude", "Notification")


def test_an_unrelayed_group_names_each_of_its_values():
    # Only `clear` was relayed. A description that names no value would be read as relayed.
    before = wired("claude", "claude-code",
                   ("SessionStart", "clear", [relayed("v0.5.0", "SessionStart", FAMILIAR)]),
                   ("SessionStart", "startup|resume", [native("tasks-notices")]))
    after = wired("claude", "claude-code",
                  ("SessionStart", "startup|resume|clear", [relayed("v0.16.0", "SessionStart", FAMILIAR)]),
                  ("SessionStart", "startup|resume", [native("tasks-notices")]))
    routes = describe(before, after, "claude", "SessionStart")
    assert [(route.case, route.cases, route.deployed is not None) for route in routes] == [
        ("clear", ("clear",), True), ("startup", ("startup",), False), ("resume", ("resume",), False)]
    assert {route.relayed_cases for route in routes} == {("clear",)}

    # The invocations no group names have no value to list, so their unrelayed baseline cannot be said.
    before = wired("claude", "claude-code", ("PreToolUse", "Bash", [relayed("v0.5.0", "PreToolUse", FAMILIAR)]))
    after = wired("claude", "claude-code", ("PreToolUse", "*", [relayed("v0.16.0", "PreToolUse", FAMILIAR)]))
    with pytest.raises(Inexpressible, match="the baseline relays Bash and not the invocations that name no matcher value"):
        describe(before, after, "claude", "PreToolUse")
    # With every invocation relayed on both sides there is one description, for all of them.
    route, = describe(after, after, "claude", "PreToolUse")
    assert (route.case, route.cases) == (None, ("all",))


def test_what_two_compositions_cannot_describe_is_refused():
    other = wired("agy", "codex", ("Stop", None, [relayed("v0.16.0", "Stop", FAMILIAR_AGY, CLAIM)]))
    with pytest.raises(ValueError, match="agy: the baseline is agy and the candidate codex"):
        describe(agy("v0.16.0"), other, "agy", "Stop")
    pattern = wired("claude", "claude-code", ("PreToolUse", "mcp__.*", [relayed("v0.16.0", "PreToolUse", FAMILIAR)]))
    with pytest.raises(ValueError, match="is not a list of literal values"):
        describe(pattern, pattern, "claude", "PreToolUse")
    twice = wired("claude", "claude-code", ("Stop", None, [native("turn-pause")]), ("Stop", None, [native("turn-pause")]),
                  ("Stop", None, [relayed("v0.16.0", "Stop", FAMILIAR)]))
    with pytest.raises(ValueError, match="the branch name 'turn-pause' is repeated"):
        describe(twice, twice, "claude", "Stop")


def test_lines_record_only_the_subscribers_they_select(tmp_path):
    homes = composition(load(TABLE), tmp_path).homes

    def selected(home, event):
        relay, = (line.relay for binding in homes[home].bindings if binding.event == event
                  for line in binding.lines if line.relay is not None)
        return [subscriber.name for subscriber in relay.subscribers]

    # Claude Code and Codex share one subscriber file, and each line records its own selection.
    assert selected("claude", "SessionEnd") == ["familiar-teardown"]
    assert selected("codex", "SubagentStop") == ["familiar-codex-workers"]
    assert selected("codex", "SessionEnd") == []
    # File order is kept.
    assert selected("claude", "SessionStart") == [
        "familiar", "tasks-halt-notice", "lore-stale-notice", "git-index-repair", "lore-profile-notice",
        "notes-capture-notice"]
    start, = (line for binding in homes["claude"].bindings if binding.event == "SessionStart"
              for line in binding.lines if line.relay is not None)
    assert start.relay.subscribers[1] == Subscriber("tasks-halt-notice", "claude-sessionstart", "notice")
    assert (start.relay.runtime, start.relay.event, start.relay.outerMs) == ("v0.5.0", "SessionStart", 600000)
    assert start.relay.address.startswith(f"v0.5.0-{start.relay.configDigest[:12]}/")
    assert start.command.endswith(f"/.config/relay/{start.relay.address}' SessionStart")


def test_a_composition_reads_back_as_written(tmp_path):
    wiring = composition(load(TABLE), tmp_path)
    assert recorded.decode(recorded.encode(wiring)) == wiring
    document = json.loads(recorded.encode(wiring))
    assert document["schema"] == 1 and document["homes"]["agy"]["settings"] == "harnesses/agy/hooks.json"
    with pytest.raises(ValueError, match="schema 1"):
        recorded.decode(json.dumps(document | {"schema": 2}).encode())
    document["homes"]["agy"]["bindings"][0]["lines"][0]["cmd"] = "x"
    with pytest.raises(ValueError, match="cmd"):
        recorded.decode(json.dumps(document).encode())


def git(repo, *args):
    """git on a fixture repository, off the host's configuration."""
    env = {"PATH": os.defpath, "HOME": str(repo.parent), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def operator(tmp_path):
    """A fixture operator repository whose first commit holds the table's render."""
    repo, home = tmp_path / "operator", tmp_path / "home"
    home.mkdir()
    shutil.copytree(FIXTURE, repo)
    for path, data in render_live(load(repo / "harnesses/hook-routes.toml"), home).items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(data)
    git(repo, "init", "--quiet", "--initial-branch=main")
    assert Path(git(repo, "rev-parse", "--show-toplevel")) == repo.resolve()
    assert Path(git(repo, "rev-parse", "--absolute-git-dir")).is_relative_to(repo.resolve())
    assert Path(git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index")).is_relative_to(repo.resolve())
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "--message", "render")
    return repo, home


def test_a_baseline_is_read_from_its_commit(operator):
    repo, home = operator
    (repo / COMPOSITION).write_text("{}")  # the working tree is not the commit
    wiring, settings = baseline_at(repo, "HEAD", "codex")
    assert wiring == composition(load(repo / "harnesses/hook-routes.toml"), home)
    assert settings.commit == git(repo, "rev-parse", "HEAD")
    assert settings.blob == git(repo, "rev-parse", "HEAD:harnesses/codex/hooks.json")
    assert settings.data == (repo / "harnesses/codex/hooks.json").read_bytes()


def test_baseline_settings_that_differ_from_their_composition_are_refused(operator):
    repo, _ = operator
    path = repo / "harnesses/codex/hooks.json"
    settings = json.loads(path.read_bytes())
    settings["hooks"]["Stop"][0]["hooks"][0]["command"] = "another-command"
    path.write_text(json.dumps(settings))
    git(repo, "commit", "--quiet", "--all", "--message", "settings edited by hand")
    with pytest.raises(ValueError, match="harnesses/codex/hooks.json .* differs from the composition"):
        baseline_at(repo, "HEAD", "codex")
    # The same commit's Claude Code settings still match, and the commit before it is whole.
    baseline_at(repo, "HEAD", "claude")
    baseline_at(repo, "HEAD~1", "codex")
    with pytest.raises(ValueError, match="no home pi"):
        baseline_at(repo, "HEAD", "pi")


def test_a_baseline_commit_without_a_composition_is_refused(operator):
    repo, _ = operator
    git(repo, "rm", "--quiet", COMPOSITION)
    git(repo, "commit", "--quiet", "--message", "before render wrote a composition")
    with pytest.raises(ValueError, match=f"has no {COMPOSITION}"):
        recorded.composition_at(repo, "HEAD")
    with pytest.raises(ValueError, match="no commit"):
        recorded.composition_at(repo, "0" * 40)
    # A directory that is not the top of its own repository would be read from the one around it.
    with pytest.raises(ValueError, match="top level"):
        recorded.composition_at(repo / "harnesses", "HEAD~1")
    with pytest.raises(ValueError, match="harnesses at commit .* is not a file"):
        recorded.recorded(repo, "HEAD", "harnesses")


FAKE_TOOLS = """
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
const seen = [];
const note = (name, manifest) => { seen.push(name); writeFileSync(join(import.meta.dirname, 'seen.json'), JSON.stringify({ seen, manifest, home: process.env.HOME })); };
export function validateManifest(manifest, target) {
  note('validateManifest', manifest);
  if (manifest.harness !== target.harness || manifest.event !== target.event) throw new Error('wrong target');
  if (manifest.candidateBranches) throw Object.assign(new Error('relay refuses this one'), { code: 'BASELINE_INVALID' });
  if (manifest.candidateOnly) throw new Error('a fault of the tool');
}
export function checkDeployedBranch(manifest) { note('checkDeployedBranch', manifest); }
"""


@pytest.fixture
def fake_tools(tmp_path):
    """A stand-in for relay's checkout that records the manifest its validator was given. Its
    bundle tools hold just enough to reach the recorded settings, which it refuses as relay refuses."""
    scripts = tmp_path / "relay/scripts/hook-qualification"
    scripts.mkdir(parents=True)
    (scripts / "baseline.mjs").write_text(FAKE_TOOLS)
    for name in ("deployment", "hook-settings", "agy-hooks", "candidate-config"):
        (scripts / f"{name}.mjs").write_text("export {};\n")
    (scripts / "settings-root.mjs").write_text(
        "export function recordedSettings() { throw Object.assign(new Error('relay refuses these settings'), "
        "{ code: 'BASELINE_INVALID' }); }\n")
    (scripts / "run.mjs").write_text(
        "import { mkdirSync, writeFileSync } from 'node:fs';\nimport { join } from 'node:path';\n"
        "const out = process.argv[process.argv.indexOf('--output') + 1];\n"
        "mkdirSync(join(out, 'fixture/config'), { recursive: true });\nwriteFileSync(join(out, 'fixture/programs.json'), '{}');\n")
    (scripts / "workload.json").write_text(json.dumps({"qualification": {"outerMs": 20000, "schedules": {"codex": {"kind": "parallel"}}}}))
    (scripts / "codex-decode-inputs.json").write_text(json.dumps({"manifests": []}))
    candidate = tmp_path / "candidate/src"
    candidate.mkdir(parents=True)
    (candidate / "index.js").write_text("export function adapterFor() { return { hookEvents: {}, outerTimeouts: {} }; }\n")
    (candidate.parent / "package.json").write_text(json.dumps({"type": "module"}))
    return scripts.parents[1], scripts / "seen.json"


def test_check_gives_relay_the_manifest_it_would_time(fake_tools):
    tools, seen = fake_tools
    extra = sub("extra-notice", "capture-notice", "notice")
    route, = describe(agy("v0.13.0"), agy("v0.16.0", extra), "agy", "Stop")
    check_expressible(tools, route)
    given = json.loads(seen.read_text())
    assert given["seen"] == ["validateManifest", "checkDeployedBranch"]
    # The tool ran in a home of its own, which went with it.
    assert given["home"] != str(Path.home()) and not Path(given["home"]).exists()
    manifest = given["manifest"]
    assert (manifest["schema"], manifest["harness"], manifest["event"]) == (1, "agy", "Stop")
    assert manifest["baselineKind"] == "deployed-relay-plus-native" and "case" not in manifest
    retained, relay = manifest["branches"]
    assert retained == {"name": "agy-healing+agy-harness-state-refresh", "role": "native", "migrates": False,
                        "settingsEntry": "agy-healing+agy-harness-state-refresh", "fixture": "relay-fixture-native",
                        "argv": ["@FIXTURE@/bin/relay-fixture-native"]}
    assert (relay["name"], relay["role"]) == ("deployed-relay", "deployed-relay")
    assert relay["argv"][3:] == ["relay", "@NODE@", "@DEPLOYED@", "hook", "--harness", "agy", "--outer-ms", "600000",
                                 "--subscribers", f"@CONFIG@/{manifest['deployed']['config']}", "Stop"]
    assert manifest["replacementMap"] == [
        {"invocation": name, "baseline": f"deployed-relay:{name}", "candidate": f"candidate:{name}"}
        for name in ("familiar-agy", "tasks-claim-guard")]
    assert manifest["inventory"] == {"relayedEvents": ["Stop"]}
    assert not {"candidateNotices", "candidateObservers", "candidateOnly", "candidateBranches"} & manifest.keys()

    start, = describe(agy("v0.13.0"), agy("v0.16.0", extra), "agy", "SessionStart")
    check_expressible(tools, start)
    assert json.loads(seen.read_text())["manifest"]["candidateNotices"] == ["candidate:extra-notice"]


def test_check_declares_a_case_and_what_only_the_candidate_runs(fake_tools):
    tools, seen = fake_tools
    _, clear = describe(claude("v0.5.0", start="startup|resume"), claude("v0.16.0", start="startup|resume|clear"),
                        "claude", "SessionStart")
    # The stand-in refuses candidateBranches as relay refuses a manifest, and its words are the error.
    with pytest.raises(Inexpressible, match="^claude-code SessionStart clear: relay refuses this one$"):
        check_expressible(tools, clear)
    manifest = json.loads(seen.read_text())["manifest"]
    assert (manifest["case"], manifest["baselineKind"], manifest["replacementMap"]) == ("clear", "native-only", [])
    assert "deployed" not in manifest and manifest["noSubscriber"].keys() == {"candidate"}
    assert manifest["candidateBranches"] == [{"name": "tasks-notices", "role": "native", "settingsEntry": "tasks-notices",
                                              "fixture": "relay-fixture-native",
                                              "argv": ["/bin/sh", "-c", "'@FIXTURE@/bin/relay-fixture-native'"]}]
    assert manifest["candidateObservers"] == ["candidate:familiar"]
    assert manifest["candidateNotices"] == [f"candidate:{notice.name}" for notice in NOTICES]
    assert manifest["inventory"] == {"relayedEvents": ["SessionStart"], "relayedCases": {"SessionStart": ["startup", "resume"]}}

    # Any other failure is the tool's, never a statement about the route.
    stop, = describe(claude("v0.16.0", start="startup|resume"),
                     claude("v0.16.0", start="startup|resume", stop=(FAMILIAR, CLAIM, REFRESH, ADDRESSED)), "claude", "Stop")
    with pytest.raises(ValueError, match="a fault of the tool") as refusal:
        check_expressible(tools, stop)
    assert not isinstance(refusal.value, Inexpressible)
    assert json.loads(seen.read_text())["manifest"]["candidateOnly"] == "candidate:addressed-delivery"


def command(repo, home, *args):
    """`hook-routes manifests` for Codex Stop on the fixture operator repository, as its home's user."""
    return subprocess.run(
        [sys.executable, str(ROOT / "tools/hook-routes"), "--table", str(repo / "harnesses/hook-routes.toml"),
         "--launch", str(ROOT), "manifests", "--home", "codex", "--event", "Stop", "--version", "1.0.0", *args],
        cwd=repo, env={"PATH": os.environ["PATH"], "HOME": str(home)}, capture_output=True, text=True)


def test_the_command_describes_the_candidate_it_is_given(operator, fake_tools, tmp_path):
    repo, home = operator
    tools, seen = fake_tools
    out = tmp_path / "bundle"
    given = ("--tools", str(tools), "--relay", str(tools.with_name("candidate")), "--out", str(out))
    table = repo / "harnesses/hook-routes.toml"
    stop = next(index for index, binding in enumerate(load(table).homes["codex"].bindings)
                if binding.event == "Stop" and binding.lines[0].policies == ("turn-pause",))
    state = '{ another-policy = { state = "native", owner = "hq-000000", reason = "fixture" } }'
    lines = (f'[{{ policies = ["another-policy"], command = "another-command", states = {state} }}, '
             '{ policies = ["turn-pause"], command = "pause" }]')
    added = tmp_path / "slice.toml"
    added.write_text(f'[[moves]]\nhome = "codex"\nbinding = {stop}\nlines = {lines}\n')

    def refused_as_new_work(*chosen):
        """The stand-in refuses a native line only the candidate runs, as relay refuses a manifest."""
        seen.unlink(missing_ok=True)
        result = command(repo, home, "--baseline", "HEAD", *chosen, *given)
        assert (result.returncode, result.stderr.strip()) == (1, "hook-routes: codex Stop: relay refuses this one")
        assert [branch["name"] for branch in json.loads(seen.read_text())["manifest"]["candidateBranches"]] == ["another-policy"]

    def reaches_the_writer():
        """Nothing is new, so the description passes the stand-in's validator; its bundle tools then
        refuse the recorded settings, and nothing is written."""
        seen.unlink(missing_ok=True)
        result = command(repo, home, "--baseline", "HEAD", *given)
        assert (result.returncode, result.stderr.strip()) == (1, "hook-routes: relay refuses these settings")
        assert "candidateBranches" not in json.loads(seen.read_text())["manifest"]
        assert not out.exists()

    refused_as_new_work("--candidate", str(added))
    reaches_the_writer()
    # A relay checkout the writer cannot load is the tool's fault, and is not put in relay's words.
    result = command(repo, home, "--baseline", "HEAD", *given[:2], "--relay", str(tools), *given[4:])
    assert result.returncode == 1 and result.stderr.startswith("hook-routes: write_bundle.mjs: "), result.stderr
    assert command(repo, home, "--baseline", "HEAD", "--next", "--candidate", str(added), *given).returncode == 2

    # The same change as the table's proposed cutover: measured with --next, and not without it.
    live = next(line.strip().removesuffix(",") for line in table.read_text().splitlines()
                if 'event = "Stop"' in line and "--harness codex Stop" in line)
    table.write_text(table.read_text().replace(live, f"{live[:-2]}, next = {lines} }}", 1))
    refused_as_new_work("--next")
    reaches_the_writer()

    # relay's refusal of one route while the bundle is written names that route, and nothing is left.
    (tools / "scripts/hook-qualification/settings-root.mjs").write_text("export function recordedSettings() { return '{}'; }\n")
    (tools.with_name("candidate") / "src/index.js").write_text(
        "export function adapterFor() { return { get hookEvents() { throw Object.assign(new Error('relay refuses this route'), "
        "{ code: 'BASELINE_INVALID' }); } }; }\n")
    result = command(repo, home, "--baseline", "HEAD", *given)
    assert (result.returncode, result.stderr.strip()) == (1, "hook-routes: codex Stop: relay refuses this route")
    assert not out.exists()

    # A live table with a finding is reported, and relay is not asked about it.
    seen.unlink()
    table.write_text('removals = [{ subscriber = "undeclared", owner = "hq-000000" }]\n' + table.read_text())
    result = command(repo, home, "--baseline", "HEAD", *given)
    assert result.returncode == 1 and "undeclared: removal-subscriber: " in result.stderr and not seen.exists()


def relay_tools():
    """A relay checkout that holds its qualification tools, which no installed package does."""
    root = os.environ.get("HQ_TEST_RELAY_TOOLS")
    if not root:
        pytest.skip("HQ_TEST_RELAY_TOOLS names no relay checkout with the qualification tools")
    tools = Path(root)
    assert (tools / "scripts/hook-qualification/baseline.mjs").is_file(), f"{tools} holds no qualification tools"
    return tools


def test_relay_admits_the_addressed_stop_guard_on_claude_code_only():
    tools = relay_tools()
    stop = (FAMILIAR, CLAIM, REFRESH, ADDRESSED)
    route, = describe(claude("v0.16.0", start="startup|resume"), claude("v0.16.0", start="startup|resume", stop=stop),
                      "claude", "Stop")
    check_expressible(tools, route)

    def codex(*subscribers):
        return wired("codex", "codex", ("Stop", None, [relayed("v0.16.0", "Stop", *subscribers)]))
    route, = describe(codex(FAMILIAR, CLAIM), codex(FAMILIAR, CLAIM, ADDRESSED), "codex", "Stop")
    with pytest.raises(Inexpressible, match="applies only to the Claude Code Stop route"):
        check_expressible(tools, route)


def test_a_registry_only_route_is_inexpressible():
    tools = relay_tools()
    # Codex SessionEnd: relay keeps its registry and starts no subscriber, beside a retained native line.
    wiring = wired("codex", "codex",
                   ("SessionEnd", None, [relayed("v0.16.0", "SessionEnd")]),
                   ("SessionEnd", None, [native("turn-pause")]))
    route, = describe(wiring, wiring, "codex", "SessionEnd")
    assert route.baseline == (RELAY, Branch("turn-pause", "native")) and route.paired == ()
    with pytest.raises(Inexpressible, match="needs a replacement map"):
        check_expressible(tools, route)


def test_no_hook_command_is_named_in_the_module():
    for name in ("composition.py", "manifests.py", "write_bundle.mjs"):
        text = (ROOT / "tools/hook_routes" / name).read_text()
        for command in ("turn-pause", "claim-guard", "claude-profile", "capture-notice", "lore", "mindful"):
            assert command not in text, f"{name} names {command}"
    assert manifests.__all__ and recorded.__all__ and sys.modules[describe.__module__] is manifests
