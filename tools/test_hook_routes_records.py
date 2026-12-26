"""hq's own build entries: composed with relay's copied record, and written from judged results."""
from dataclasses import replace
import json
from pathlib import Path
import sys

import pytest

from hook_routes import cli
from hook_routes.build_entry import build_entry
from hook_routes.records import compose_record, release_checks, unsatisfied, write_entry
from hook_routes.table import Binding, Line
from test_hook_routes_relay import RECORD, qualified_table, runtime  # noqa: F401  (runtime is a pytest fixture)

COMMIT, OTHER = "a" * 40, "b" * 40
DIGEST = "d" * 64
TOOLS = "c" * 40
PASSED = {"status": "passed", "evidence": ["test fixture"]}
EXEMPT = {"status": "not-applicable", "evidence": []}
UNKNOWN = {"status": "unknown", "evidence": ["no probe has run"], "owner": "relay-123abc"}


def entry(commit=COMMIT, digest=DIGEST, platform="linux", *, failure=PASSED, cleanup=PASSED, routes=None):
    """One of relay's build entries; a null digest makes it a release entry, which names no composition."""
    policy = EXEMPT if digest is None else PASSED
    route = {"event": "SessionStart", "role": "notice", "outerMs": 600000, "cases": [] if digest is None else ["all"],
             "failure": failure, "cleanup": cleanup, "latency": policy, "policyEquivalence": policy}
    return {"relayCommit": commit, "configDigest": digest, "platform": platform, "routes": routes or [route]}


def records(directory, *, own=(), copied=(), harness="agy"):
    """A records directory holding hq's build file and the record copied from relay."""
    directory.mkdir(parents=True, exist_ok=True)
    entries = [{"source": {"relay": OTHER}, "entry": item} for item in own]
    (directory / f"{harness}.build.json").write_text(json.dumps({"schema": 1, "harness": harness, "entries": entries}))
    (directory / f"{harness}.json").write_text(json.dumps(
        {"schema": 2, "harness": harness, "note": "relay's", "build": list(copied), "contract": [{"version": "1"}]}))
    return directory


def build_of(directory, harness="agy"):
    return json.loads(compose_record(directory, harness))["build"]


def test_compose_uses_hq_entries_and_the_copied_contract(tmp_path):
    directory = records(tmp_path, own=[entry()])
    assert json.loads(compose_record(directory, "agy")) == {
        "schema": 2, "harness": "agy", "note": "relay's", "build": [entry()], "contract": [{"version": "1"}]}


def test_compose_drops_entries_that_name_no_composition(tmp_path):
    # hq's pin cannot parse a release entry's not-applicable policy equivalence.
    directory = records(tmp_path, own=[entry()], copied=[entry(digest=None), entry(OTHER, None)])
    assert build_of(directory) == [entry()]


def test_compose_keeps_a_relay_entry_that_hq_does_not_hold(tmp_path):
    directory = records(tmp_path, own=[entry()], copied=[entry(OTHER), entry(platform="darwin")])
    assert build_of(directory) == [entry(), entry(OTHER), entry(platform="darwin")]


def test_compose_uses_an_identical_duplicate_once(tmp_path):
    reordered = dict(reversed(entry().items()))
    assert build_of(records(tmp_path, own=[entry()], copied=[reordered])) == [entry()]


@pytest.mark.parametrize("own, copied", [([entry()], [entry(failure=UNKNOWN)]), ([entry(), entry(failure=UNKNOWN)], [])])
def test_compose_refuses_a_differing_duplicate(tmp_path, own, copied):
    with pytest.raises(ValueError) as refused:
        compose_record(records(tmp_path, own=own, copied=copied), "agy")
    assert all(name in str(refused.value) for name in (COMMIT, DIGEST, "linux"))


def test_missing_build_file_is_an_error(tmp_path):
    directory = records(tmp_path, copied=[entry()])
    (directory / "agy.build.json").unlink()
    with pytest.raises(ValueError, match=r"agy\.build\.json"):
        compose_record(directory, "agy")


@pytest.mark.parametrize("change, message", [
    (lambda doc: doc.update(schema=2), "schema 1"),
    (lambda doc: doc.update(harness="codex"), "harness agy"),
    (lambda doc: doc.update(entries={}), "entries"),
    (lambda doc: doc["entries"][0].pop("source"), "source and entry"),
    (lambda doc: doc["entries"][0].update(source={"relay": "main"}), "source"),
    (lambda doc: doc["entries"][0].update(source={"task": "hq-123abc"}), "source"),
    (lambda doc: doc["entries"][0]["entry"].update(configDigest=None), "names no composition"),
    (lambda doc: doc["entries"][0]["entry"].pop("platform"), "platform"),
    (lambda doc: doc["entries"][0]["entry"].update(platform=["linux"]), "platform"),
])
def test_a_malformed_build_file_is_refused(tmp_path, change, message):
    directory = records(tmp_path, own=[entry()])
    path = directory / "agy.build.json"
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match=message) as refused:
        compose_record(directory, "agy")
    assert "agy.build.json" in str(refused.value)


@pytest.mark.parametrize("text, message", [
    ("[]", "expected a JSON object"), ("{", "agy.json"), ('{"schema": 1}', "build list"),
    ('{"build": [{"relayCommit": "a", "platform": "linux"}]}', r"agy\.json: build\[0\].*configDigest"),
    ('{"build": ["x"]}', r"agy\.json: build\[0\]")])
def test_a_malformed_copied_record_is_refused(tmp_path, text, message):
    directory = records(tmp_path, own=[entry()])
    (directory / "agy.json").write_text(text)
    with pytest.raises(ValueError, match=message):
        compose_record(directory, "agy")


def test_a_build_file_linked_from_elsewhere_is_refused(tmp_path):
    directory = records(tmp_path / "records", own=[entry()])
    path = directory / "agy.build.json"
    path.rename(tmp_path / "elsewhere.json")
    path.symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(ValueError, match="outside"):
        compose_record(directory, "agy")


def release(**changes):
    return {"build": [entry(), entry(digest=None, **changes)]}


def test_release_checks_come_from_the_entry_that_names_no_composition():
    assert release_checks(release(cleanup=UNKNOWN), COMMIT, "linux", "SessionStart", "notice") == {
        "failure": PASSED, "cleanup": UNKNOWN}


@pytest.mark.parametrize("asked", [
    (OTHER, "linux", "SessionStart", "notice"), (COMMIT, "darwin", "SessionStart", "notice"),
    (COMMIT, "linux", "Stop", "notice"), (COMMIT, "linux", "SessionStart", "observer")])
def test_release_checks_are_absent_for_another_commit_platform_or_route(asked):
    assert release_checks(release(), *asked) is None


def test_release_entries_that_disagree_are_refused():
    record = {"build": [entry(digest=None), entry(digest=None), entry(digest=None, cleanup=UNKNOWN)]}
    with pytest.raises(ValueError, match="differing"):
        release_checks(record, COMMIT, "linux", "SessionStart", "notice")
    assert release_checks({"build": record["build"][:2]}, COMMIT, "linux", "SessionStart", "notice")


def test_only_a_registry_route_is_satisfied_without_cleanup():
    checks = {"failure": PASSED, "cleanup": EXEMPT}
    assert unsatisfied(checks, "registry") == []
    assert unsatisfied(checks, "observer") == ["cleanup"]
    assert unsatisfied({"failure": EXEMPT, "cleanup": UNKNOWN}, "registry") == ["failure", "cleanup"]


SOURCE = {"task": "hq-123abc", "tools": TOOLS}


def test_write_entry_appends_and_repeats_without_change(tmp_path):
    directory = records(tmp_path, own=[entry()])
    write_entry(directory, "agy", SOURCE, entry(OTHER))
    path = directory / "agy.build.json"
    written = path.read_bytes()
    assert json.loads(written)["entries"] == [{"source": {"relay": OTHER}, "entry": entry()},
                                              {"source": SOURCE, "entry": entry(OTHER)}]
    write_entry(directory, "agy", SOURCE, entry(OTHER))
    assert path.read_bytes() == written


@pytest.mark.parametrize("held", ["own", "copied"])
def test_write_entry_refuses_what_the_composed_record_would(tmp_path, held):
    directory = records(tmp_path, **{held: [entry()]})
    before = (directory / "agy.build.json").read_bytes()
    with pytest.raises(ValueError, match=COMMIT):
        write_entry(directory, "agy", SOURCE, entry(failure=UNKNOWN))
    with pytest.raises(ValueError, match="source"):
        write_entry(directory, "agy", {"task": "hq-123abc", "tools": "main"}, entry(OTHER))
    assert (directory / "agy.build.json").read_bytes() == before


# --- hook-routes build-entry -------------------------------------------------------------------

def judged(path, commit, *, event="SessionStart", case=None, outer=30000, passed=True, complete=True, evidence=None,
           failures=("a v22.23.2: warm p95 delta 174.7 > 100 ms",), harness="claude-code"):
    """One output of relay's judge.mjs: a route's verdict, and an evidence line per runtime."""
    label = f"{harness} {event}" + (f" {case}" if case else "")
    lines = [f"host=a outerMs={outer} runtime={node} {label} commit={commit} baseline=native-only warm p95 delta 174.7 ms"
             for node in ("v22.23.2", "v26.5.0")]
    path.write_text(json.dumps({"passed": passed, "complete": complete, "rows": [],
                                "failures": [] if passed else list(failures),
                                "evidence": lines if evidence is None else evidence}))
    return path


@pytest.fixture
def measured(tmp_path, runtime):  # noqa: F811
    """A qualified SessionStart binding whose build entry hq still has to write from judged results."""
    table, _, directory = qualified_table(tmp_path, runtime)
    commit = table.runtimes["v0.5.0"].commit
    build = directory / "claude-code.build.json"
    expected = json.loads(build.read_text())["entries"][0]["entry"]["configDigest"]
    build.write_text(json.dumps({"schema": 1, "harness": "claude-code", "entries": []}))
    routes = [{"event": "SessionStart", "role": role, "outerMs": 600000, "cases": [], "failure": PASSED,
               "cleanup": PASSED, "latency": EXEMPT, "policyEquivalence": EXEMPT} for role in ("notice", "observer")]
    record = json.loads((directory / RECORD).read_text())
    record["build"] = [entry(commit, None, sys.platform, routes=routes)]
    (directory / RECORD).write_text(json.dumps(record))
    evidence = {"SessionStart:notice": {"policyEquivalence": ["replayed"]},
                "SessionStart:observer": {"policyEquivalence": ["none owed"]}}
    return table, directory, commit, expected, evidence


def test_build_entry_admits_the_composition_it_was_measured_on(measured, tmp_path):
    from hook_routes.qualification import check_binding
    table, directory, commit, digest, evidence = measured
    _, _, _, binding = next(table.bindings())
    assert "no build result" in str(check_binding(table, binding, directory))
    made = build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)
    assert (made["relayCommit"], made["configDigest"], made["platform"]) == (commit, digest, sys.platform)
    assert [(route["role"], route["cases"], route["policyEquivalence"]["evidence"]) for route in made["routes"]] == [
        ("notice", ["all"], ["replayed"]), ("observer", ["all"], ["none owed"])]
    write_entry(directory, "claude-code", SOURCE, made)
    assert check_binding(table, binding, directory) == []


def test_build_entry_measures_the_proposed_composition(measured, tmp_path):
    table, _, commit, digest, evidence = measured
    claude = table.homes["claude"]
    binding, = claude.bindings
    target = replace(table.subscriber_files["file"], subscribers=table.subscriber_files["file"].subscribers[:1])
    proposed = replace(binding, next=(replace(binding.lines[0], policies=("profile",), subscriber_file="new"),))
    table = replace(table, homes={"claude": replace(claude, bindings=(proposed,))}, target_files={"new": target})
    del evidence["SessionStart:observer"]
    made = build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)
    assert made["configDigest"] != digest and [route["role"] for route in made["routes"]] == ["notice"]


def matching(table, matcher, *others):
    """The table with its SessionStart relay binding on this matcher, beside native groups on others."""
    claude = table.homes["claude"]
    natives = tuple(Binding("SessionStart", other, (Line(("native",), command="true"),)) for other in others)
    return replace(table, homes={"claude": replace(claude, bindings=(*natives, replace(claude.bindings[0], matcher=matcher)))})


@pytest.mark.parametrize("matcher, others, judged_cases, covered", [
    # relay's runbook, matcher cases: a result naming no case is for every case nothing else names.
    ("startup|resume|clear", (), (None, "clear"), ["startup", "resume", "clear"]),
    ("startup|resume|clear", (), ("clear", None), ["clear", "startup", "resume"]),
    ("startup|resume", ("compact",), (None,), ["startup", "resume"]),
    ("*", (), (None,), ["all"]),
    ("", ("*",), (None,), ["all"]),
    # A literal another group names has a payload of its own, so it needs its own result.
    ("*", ("compact",), (None,), ["other"]),
    (None, ("compact",), (None, "compact"), ["other", "compact"]),
    # One case measured of three: admission refuses the other two.
    ("startup|resume|clear", (), ("clear",), ["clear"]),
])
def test_build_entry_names_the_matcher_cases_measured(measured, tmp_path, matcher, others, judged_cases, covered):
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / f"{index}.json", commit, case=case) for index, case in enumerate(judged_cases)]
    made = build_entry(matching(table, matcher, *others), "claude", commit, judges, evidence, home=tmp_path)
    assert [route["cases"] for route in made["routes"]] == [covered, covered]


@pytest.mark.parametrize("matcher, judged_cases, message", [
    ("startup|resume", ("clear",), "clear is not a case"),
    ("*", ("startup",), "startup is not a case"),
    ("startup", ("startup", None), "already"),
    ("start.*", (None,), "start"),
])
def test_build_entry_refuses_a_case_the_binding_does_not_have(measured, tmp_path, matcher, judged_cases, message):
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / f"{index}.json", commit, case=case) for index, case in enumerate(judged_cases)]
    with pytest.raises(ValueError, match=message):
        build_entry(matching(table, matcher), "claude", commit, judges, evidence, home=tmp_path)


def test_build_entry_names_the_largest_outer_budget_measured(measured, tmp_path):
    # relay's schema: outerMs is the budget measured at, not the binding's 600000.
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / f"{case}.json", commit, case=case, outer=outer)
              for case, outer in (("startup", 20000), ("clear", 30000))]
    made = build_entry(matching(table, "startup|clear"), "claude", commit, judges, evidence, home=tmp_path)
    assert {route["outerMs"] for route in made["routes"]} == {30000}


def test_build_entry_takes_the_file_the_measured_events_run(measured, tmp_path):
    # A `next` on one binding leaves the others on their live file, often on the same relay commit.
    table, _, commit, digest, evidence = measured
    claude, held = table.homes["claude"], table.subscriber_files["file"]
    line = replace(claude.bindings[0].lines[0], relay_event="PostModelSwitch", subscriber_file="other", policies=("relay-hooks",),
                   relay_kind=None)
    table = replace(table, homes={"claude": replace(claude, bindings=(*claude.bindings, Binding("PostModelSwitch", None, (line,))))},
                    subscriber_files={"file": held, "other": replace(held, subscribers=held.subscribers[:1])})
    start = judged(tmp_path / "start.json", commit)
    assert build_entry(table, "claude", commit, [start], evidence, home=tmp_path)["configDigest"] == digest
    judges = [start, judged(tmp_path / "switch.json", commit, event="PostModelSwitch")]
    with pytest.raises(ValueError, match="PostModelSwitch, SessionStart run more than one subscriber file: file, other"):
        build_entry(table, "claude", commit, judges, evidence, home=tmp_path)


def test_build_entry_refuses_a_judge_file_that_is_not_an_object(measured, tmp_path):
    table, _, commit, _, evidence = measured
    (tmp_path / "judge.json").write_text("[]")
    with pytest.raises(ValueError, match="judge.json: expected a JSON object"):
        build_entry(table, "claude", commit, [tmp_path / "judge.json"], evidence, home=tmp_path)


def test_build_entry_takes_the_case_a_route_names_itself(measured, tmp_path):
    # Notification:idle_prompt has that one case, and its judge output names none.
    from hook_routes.build_entry import _covered
    table, *_ = measured
    binding = Binding("Notification", "idle_prompt", table.homes["claude"].bindings[0].lines)
    home = replace(table.homes["claude"], bindings=(binding, Binding("Notification", "other_prompt", binding.lines)))
    assert _covered(home, binding, None, set()) == ["idle_prompt"]


def test_build_entry_refuses_two_relay_lines_on_one_event(measured, tmp_path):
    table, _, commit, _, evidence = measured
    claude = table.homes["claude"]
    twice = replace(table, homes={"claude": replace(claude, bindings=claude.bindings * 2)})
    with pytest.raises(ValueError, match="more than one relay line for SessionStart"):
        build_entry(twice, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)


def rule(evidence, **cases):
    for row in evidence.values():
        row["latencyRuling"] = cases


def test_build_entry_refuses_a_missed_bound_without_a_ruling(measured, tmp_path):
    table, _, commit, _, evidence = measured
    table = matching(table, "startup|clear")
    judges = [judged(tmp_path / "startup.json", commit, case="startup"),
              judged(tmp_path / "clear.json", commit, case="clear", passed=False)]

    def build():
        return build_entry(table, "claude", commit, judges, evidence, home=tmp_path)
    with pytest.raises(ValueError, match=r"clear\.json.*SessionStart:notice clear, SessionStart:observer clear.*174\.7 > 100"):
        build()
    evidence["SessionStart:notice"]["latencyRuling"] = {"clear": "accept the delay"}
    with pytest.raises(ValueError, match=r"SessionStart:observer clear") as refused:
        build()
    assert "SessionStart:notice" not in str(refused.value)
    rule(evidence, clear="accept the delay")
    for route in build()["routes"]:
        assert route["cases"] == ["startup", "clear"] and route["latency"]["status"] == "passed"
        text = "\n".join(route["latency"]["evidence"])
        assert "warm p95 delta 174.7 > 100 ms" in text and "clear is recorded as passed on the user's ruling: accept the delay" in text


def test_a_ruling_on_one_case_accepts_no_other(measured, tmp_path):
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / "rest.json", commit, passed=False),
              judged(tmp_path / "clear.json", commit, case="clear", passed=False)]

    def build():
        return build_entry(matching(table, "startup|resume|clear"), "claude", commit, judges, evidence, home=tmp_path)
    rule(evidence, clear="accept the delay")
    with pytest.raises(ValueError, match=r"rest\.json.*notice startup, SessionStart:notice resume, SessionStart:observer startup"):
        build()
    rule(evidence, clear="accept the delay", startup="this too")
    with pytest.raises(ValueError, match=r"rest\.json.*notice resume, SessionStart:observer resume"):
        build()
    rule(evidence, clear="accept the delay", startup="this too", resume="this too")
    assert build()["routes"][0]["cases"] == ["startup", "resume", "clear"]


def test_build_entry_refuses_a_ruling_on_a_case_that_did_not_miss(measured, tmp_path):
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / "startup.json", commit, case="startup"),
              judged(tmp_path / "clear.json", commit, case="clear", passed=False)]
    rule(evidence, clear="accept the delay", startup="this too")
    with pytest.raises(ValueError, match="SessionStart:notice: a latencyRuling for startup, which missed no bound"):
        build_entry(matching(table, "startup|clear"), "claude", commit, judges, evidence, home=tmp_path)


# relay's judge.mjs, every bound it can miss, as it words them.
MISSES = ("a v22.1.1: warm p95 delta 174.7 > 100 ms", "a v22.1.1: cold absolute max 1200.0 > 1000 ms",
          "a v22.1.1: missing first command max 300.1 > 250 ms", "a v22.1.1: timeout with grandchild took 2600.0 > 1000 + 1500 ms",
          "a v22.1.1: supervisor-alone combined p99 90.0 / max 120.5 exceeds 75 / 100 ms")


def test_a_ruling_accepts_every_bound_relay_can_miss(measured, tmp_path):
    table, _, commit, _, evidence = measured
    rule(evidence, all="accept the delay")
    judge = judged(tmp_path / "judge.json", commit, passed=False, failures=MISSES)
    build_entry(table, "claude", commit, [judge], evidence, home=tmp_path)


@pytest.mark.parametrize("changes", [
    {"complete": False}, {"failures": ()},
    {"failures": (MISSES[0], "a v22.1.1: warm candidate left surviving processes")},
    {"failures": ("a candidate had uncommitted changes",)},
    {"failures": ("a v22.1.1: contested/inconclusive (rerun on an idle host): warm p95 delta 174.7 > 100 ms at load1=9.00 (loadPerCore=0.50)",)},
])
def test_a_ruling_accepts_nothing_but_a_missed_bound(measured, tmp_path, changes):
    table, _, commit, _, evidence = measured
    rule(evidence, all="accept the delay")
    judge = judged(tmp_path / "judge.json", commit, passed=False, **changes)
    with pytest.raises(ValueError, match="judge.json: .*(incomplete|not a missed bound)"):
        build_entry(table, "claude", commit, [judge], evidence, home=tmp_path)


@pytest.mark.parametrize("ruling", [True, "accept the delay", {}, {"all": "  "}, {"all": True}, {"all": {"a": 1}}])
def test_a_ruling_quotes_the_user_for_a_case(measured, tmp_path, ruling):
    table, _, commit, _, evidence = measured
    for row in evidence.values():
        row["latencyRuling"] = ruling
    with pytest.raises(ValueError, match="SessionStart:notice: latencyRuling"):
        build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit, passed=False)], evidence, home=tmp_path)


@pytest.mark.parametrize("field, value", [("evidence", None), ("failures", "slow"), ("passed", "yes"), ("complete", None),
                                          ("evidence", [1]), ("rows", ...)])
def test_a_judge_file_without_its_fields_is_named(measured, tmp_path, field, value):
    table, _, commit, _, evidence = measured
    path = judged(tmp_path / "judge.json", commit)
    result = json.loads(path.read_text())
    if value is ...:
        result = {"schema": 1, "mode": "measure"}  # relay's RESULT.json, given by mistake
    else:
        result[field] = value
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="judge.json: not an output of relay's judge"):
        build_entry(table, "claude", commit, [path], evidence, home=tmp_path)


def test_build_entry_refuses_a_budget_above_the_bindings(measured, tmp_path):
    table, _, commit, _, evidence = measured
    judge = judged(tmp_path / "judge.json", commit, outer=900000)
    with pytest.raises(ValueError, match="judge.json: measured at 900000 ms, above the binding's 600000"):
        build_entry(table, "claude", commit, [judge], evidence, home=tmp_path)


def test_build_entry_stops_without_a_release_entry(measured, tmp_path):
    table, directory, commit, _, evidence = measured
    record = json.loads((directory / RECORD).read_text())
    (directory / RECORD).write_text(json.dumps(dict(record, build=[])))
    with pytest.raises(ValueError, match=f"no release entry for {commit}"):
        build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)


def test_build_entry_stops_on_a_release_check_that_has_not_passed(measured, tmp_path):
    table, directory, commit, _, evidence = measured
    record = json.loads((directory / RECORD).read_text())
    record["build"][0]["routes"][1]["cleanup"] = UNKNOWN
    (directory / RECORD).write_text(json.dumps(record))
    with pytest.raises(ValueError, match="SessionStart:observer.*cleanup is unknown.*relay-123abc"):
        build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)


@pytest.mark.parametrize("change, message", [
    (lambda e: e.pop("SessionStart:observer"), "SessionStart:observer"),
    (lambda e: e.update({"Stop:guard": {"policyEquivalence": ["x"]}}), "Stop:guard"),
    (lambda e: e["SessionStart:notice"].update(policyEquivalence=[]), "SessionStart:notice"),
    (lambda e: e["SessionStart:notice"].update(ruling="ok"), "ruling"),
    (lambda e: e.update({"SessionStart:notice": ["replayed"]}), "SessionStart:notice: expected a JSON object"),
    (lambda e: e["SessionStart:notice"].update(latencyRuling={"all": "ok"}), "SessionStart:notice.*missed no bound"),
])
def test_build_entry_refuses_evidence_that_does_not_fit_the_routes(measured, tmp_path, change, message):
    table, _, commit, _, evidence = measured
    change(evidence)
    with pytest.raises(ValueError, match=message):
        build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)


@pytest.mark.parametrize("judge, message", [
    ({"commit": OTHER}, "commit"), ({"event": "Stop"}, "no relay line"), ({"harness": "codex"}, "codex"),
    ({"evidence": []}, "names no measured route"),
    ({"evidence": ["host=a outerMs=1 runtime=v22.1.1 claude-code SessionStart startup commit=" + OTHER,
                   "host=a outerMs=1 runtime=v26.1.1 claude-code SessionStart clear commit=" + OTHER]}, "more than one"),
])
def test_build_entry_refuses_results_for_something_else(measured, tmp_path, judge, message):
    table, _, commit, _, evidence = measured
    path = judged(tmp_path / "judge.json", **{"commit": commit, **judge})
    with pytest.raises(ValueError, match=message):
        build_entry(table, "claude", commit, [path], evidence, home=tmp_path)


def test_build_entry_refuses_a_repeated_case(measured, tmp_path):
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / name, commit) for name in ("one.json", "two.json")]
    with pytest.raises(ValueError, match="two.json.*already"):
        build_entry(table, "claude", commit, judges, evidence, home=tmp_path)


def test_build_entry_refuses_an_unknown_home_and_an_unused_commit(measured, tmp_path):
    table, _, commit, _, evidence = measured
    judges = [judged(tmp_path / "judge.json", commit)]
    with pytest.raises(ValueError, match="no home 'pi'"):
        build_entry(table, "pi", commit, judges, evidence, home=tmp_path)
    with pytest.raises(ValueError, match=f"no relay line.*{OTHER}"):
        build_entry(table, "claude", OTHER, [judged(tmp_path / "judge.json", OTHER)], evidence, home=tmp_path)


def test_build_entry_leaves_the_schema_to_relay(measured, tmp_path):
    # hq holds no copy of relay's rules: the standalone pin parses the entry before it is written.
    table, _, commit, _, evidence = measured
    evidence["SessionStart:notice"]["policyEquivalence"] = ["x" * 5000]
    with pytest.raises(ValueError, match="invalid qualification"):
        build_entry(table, "claude", commit, [judged(tmp_path / "judge.json", commit)], evidence, home=tmp_path)


def test_build_entry_command_writes_the_operator_file(measured, tmp_path, monkeypatch, capsys):
    table, directory, commit, digest, evidence = measured
    (tmp_path / "evidence.json").write_text(json.dumps(evidence))
    monkeypatch.setattr(cli, "load", lambda *_args, **_kwargs: table)
    command = ["--table", str(tmp_path / "harnesses/hook-routes.toml"), "build-entry", "--home", "claude",
               "--relay-commit", commit, "--judge", str(judged(tmp_path / "judge.json", commit)),
               "--evidence", str(tmp_path / "evidence.json"), "--tools", TOOLS, "--task", "hq-123abc"]
    assert cli.main(command) == 0, capsys.readouterr().err
    held, = json.loads((directory / "claude-code.build.json").read_text())["entries"]
    assert held["source"] == SOURCE and held["entry"]["configDigest"] == digest
    assert digest in capsys.readouterr().out
    (tmp_path / "evidence.json").write_text("{")
    assert cli.main(command) == 1
    assert "evidence.json" in capsys.readouterr().err
