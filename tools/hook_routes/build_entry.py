"""Make hq's build entry for one home's relay composition from judged latency results.

Latency comes from the outputs of relay's judge, policy equivalence and any latency ruling from
the evidence file, failure and cleanup from relay's release entry, and the composition from the
route table. relay's judge names the event, case and commit it timed but not the composition,
so the caller vouches that the results are for the one the table names.
"""
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from .qualification import admit_binding
from .records import RECORDS, copied_record, release_checks, unsatisfied
from .relay_runtime import call, package_for, standalone_package
from .render import subscriber_bytes

__all__ = ["build_entry", "read_json"]

_MEASURED = re.compile(r"host=\S+ outerMs=(?P<outer>\d+) runtime=\S+ (?P<harness>\S+) (?P<event>\S+)(?: (?P<case>\S+))? "
                       r"commit=(?P<commit>[0-9a-f]{40})\b")
_LITERALS = re.compile(r"[A-Za-z0-9_]+(\|[A-Za-z0-9_]+)*")


def read_json(path: Path) -> dict:
    try:
        document = json.loads(path.read_text())
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    if not isinstance(document, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return document


def _judged(path, harness, commit):
    """One judge output as (event, case or None, outer budget, missed bounds, latency evidence)."""
    result = read_json(path)
    measured = {match.groups() for line in result["evidence"] if (match := _MEASURED.match(line))}
    if not measured:
        raise ValueError(f"{path}: the judge output names no measured route")
    if len(measured) > 1:
        raise ValueError(f"{path}: the judge output names more than one route, budget or commit")
    (outer, judged_harness, event, case, judged_commit), = measured
    if (judged_harness, judged_commit) != (harness, commit):
        raise ValueError(f"{path}: measured {judged_harness} at commit {judged_commit}, not {harness} at {commit}")
    if not result["complete"]:
        raise ValueError(f"{path}: the measurement is incomplete: {'; '.join(result['failures'])}")
    missed = [] if result["passed"] else result["failures"] or ["the judge did not pass it and gave no reason"]
    digest = sha256(path.read_bytes()).hexdigest()
    verdict = "missed: " + "; ".join(missed) if missed else "passed, complete, no failures"
    return event, case, int(outer), missed, [*result["evidence"], f"judge output {path.name}, sha256 {digest}: {verdict}"]


def _literals(matcher):
    """The values a matcher names, or None for one that matches everything."""
    if matcher in (None, "", "*"):
        return None
    if not _LITERALS.fullmatch(matcher):
        raise ValueError(f"matcher {matcher!r} is not a list of literal values, so its cases are unknown")
    return matcher.split("|")


def _covered(home, binding, case, named):
    """The binding's matcher cases one result measured, in relay's terms (its hook qualification
    runbook, "matcher cases"). A result naming no case is for those `named` leaves out. Under a
    binding that matches everything it is only for the values no group on the event names: a
    named value has a payload of its own and needs its own result."""
    own = _literals(binding.matcher)
    if own is None:
        elsewhere = {value for group in home.bindings if group.event == binding.event and group.target
                     for value in _literals(group.matcher) or ()}
        rest = ["other" if elsewhere else "all"]
        known = {*elsewhere, *rest}
    else:
        rest = [value for value in own if value not in named]
        known = set(own)
    if case is not None and case not in known:
        raise ValueError(f"{case} is not a case of this binding, which has {', '.join(sorted(known))}")
    return rest if case is None else [case]


def _composition(table, home, commit, render_home):
    """The binding and routes of each relay event, and the digest of the one subscriber file this
    home runs on relay `commit`: in its proposed cutover where it has one, live otherwise."""
    files = table.subscriber_files | table.target_files
    lines = [(binding, line) for binding in home.bindings for line in binding.target
             if line.kind == "relay" and table.runtimes[line.runtime].commit == commit]
    if not lines:
        raise ValueError(f"{home.path}: no relay line runs relay {commit}")
    contents = {line.subscriber_file: subscriber_bytes(table, files[line.subscriber_file], render_home)
                for _, line in lines}
    if len(set(contents.values())) > 1:
        raise ValueError(f"{home.path}: relay {commit} runs more than one subscriber file: {', '.join(sorted(contents))}")
    events = {}
    for binding, line in lines:
        package = package_for(table, line.runtime, render_home)
        payload = admit_binding(table, home, binding, line, files, contents[line.subscriber_file], package)
        if payload["event"] in events:
            raise ValueError(f"{home.path}: more than one relay line for {payload['event']}")
        events[payload["event"]] = binding, call(package, "routes", payload)
    return events, sha256(next(iter(contents.values()))).hexdigest()


def _check_evidence(evidence, routes):
    """The evidence file names exactly the measured routes, and each one's policy equivalence."""
    roles = {f"{route['event']}:{route['role']}": route["role"] for route in routes}
    if evidence.keys() != roles.keys():
        raise ValueError(f"evidence: expected the measured routes {', '.join(sorted(roles))}; "
                         f"found {', '.join(sorted(evidence)) or 'none'}")
    for name, row in evidence.items():
        if not isinstance(row, dict):
            raise ValueError(f"evidence {name}: expected a JSON object")
        if unknown := row.keys() - {"policyEquivalence", "latencyRuling"}:
            raise ValueError(f"evidence {name}: unknown field {', '.join(sorted(unknown))}")
        # A registry route carries no policy to compare.
        if bool(row.get("policyEquivalence")) == (roles[name] == "registry"):
            raise ValueError(f"evidence {name}: policyEquivalence needs at least one line, and a registry route takes none")


def build_entry(table, name: str, commit: str, judges: list[Path], evidence: dict, *, home: Path) -> dict:
    """relay's BuildEntry for the composition the home `name` runs on relay `commit`."""
    if name not in table.homes:
        raise ValueError(f"no home {name!r}; the table has {', '.join(table.homes)}")
    target = table.homes[name]
    composition, digest = _composition(table, target, commit, home)

    results = [(path, *_judged(path, target.harness, commit)) for path in judges]
    measured, cases, budgets = {}, {}, {}
    for path, event, case, outer, missed, lines in results:
        if event not in composition:
            raise ValueError(f"{path}: {name} has no relay line for {event} on relay {commit}")
        named = {other for _, judged_event, other, *_ in results if judged_event == event}
        try:
            covered = _covered(target, composition[event][0], case, named)
        except ValueError as error:
            raise ValueError(f"{path}: {event}: {error}") from error
        if not covered or set(covered) & set(cases.get(event, ())):
            raise ValueError(f"{path}: {event} {case or 'without a case'} is already measured by another judge output")
        cases.setdefault(event, []).extend(covered)
        budgets[event] = max(outer, budgets.get(event, 0))
        measured.setdefault(event, []).append((path, missed, lines))
    routes = [route for event in measured for route in composition[event][1]]
    _check_evidence(evidence, routes)

    ruled = {route for route, row in evidence.items() if row.get("latencyRuling")}
    for event, held in measured.items():
        names = {f"{event}:{route['role']}" for route in composition[event][1]}
        misses = [(path, missed) for path, missed, _ in held if missed]
        for path, missed in misses:
            if unruled := sorted(names - ruled):
                raise ValueError(f"{path}: not passed, and no latencyRuling for {', '.join(unruled)}: {'; '.join(missed)}")
        if not misses and names & ruled:
            raise ValueError(f"evidence {', '.join(sorted(names & ruled))}: a latencyRuling, but nothing missed a bound")

    record = copied_record(table.root / RECORDS, target.harness)
    built = []
    for route in routes:
        event, role = route["event"], route["role"]
        where, row = f"{event}:{role}", evidence[f"{event}:{role}"]
        released = release_checks(record, commit, sys.platform, event, role)
        if released is None:
            raise ValueError(f"{where}: relay has no release entry for {commit} on {sys.platform} in "
                             f"{target.harness}.json; copy the record that has one")
        if failing := unsatisfied(released, role):
            why = "; ".join(f"{check} is {released[check]['status']} (owner {released[check].get('owner', 'none')})"
                            for check in failing)
            raise ValueError(f"{where}: relay's release entry for {commit}: {why}")
        latency = [line for _, _, lines in measured[event] for line in lines]
        if where in ruled:
            latency.append(f"recorded as passed on the user's ruling: {row['latencyRuling']}")
        policy = row.get("policyEquivalence", [])
        built.append({"event": event, "role": role, "outerMs": budgets[event], "cases": cases[event], **released,
                      "latency": {"status": "passed", "evidence": latency},
                      "policyEquivalence": {"status": "passed" if policy else "not-applicable", "evidence": policy}})
    entry = {"relayCommit": commit, "configDigest": digest, "platform": sys.platform, "routes": built}
    # relay's own parser decides whether this is a build entry; the versions it returns are not needed.
    alone = json.dumps({"schema": 2, "harness": target.harness, "build": [entry], "contract": []})
    call(standalone_package(table.source, home), "observed",
         dict(harness=target.harness, record=alone, observations=None, platform=sys.platform))
    return entry
