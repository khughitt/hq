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
# How relay's judge words a bound it measured and found missed. A contested one goes on to its load.
_MISSED = re.compile(r"(?: > [\d.]+(?: \+ [\d.]+)?| exceeds [\d.]+ / [\d.]+) ms$")
_LITERALS = re.compile(r"[A-Za-z0-9_]+(\|[A-Za-z0-9_]+)*")


def read_json(path: Path) -> dict:
    try:
        document = json.loads(path.read_text())
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    if not isinstance(document, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return document


def _result(path):
    """One judge output, with the fields read here."""
    result = read_json(path)
    if not (isinstance(result.get("passed"), bool) and isinstance(result.get("complete"), bool)
            and all(isinstance(result.get(field), list) and all(isinstance(line, str) for line in result[field])
                    for field in ("failures", "evidence"))):
        raise ValueError(f"{path}: not an output of relay's judge, which has passed and complete as booleans, "
                         "and failures and evidence as lists of lines")
    return result


def _judged(path, harness, commit):
    """One judge output as (event, case or None, outer budget, missed bounds, latency evidence)."""
    result = _result(path)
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
    # A ruling accepts a measured delay. A contested or unsound measurement has none to accept.
    missed = [] if result["passed"] else result["failures"] or ["the judge did not pass it and gave no reason"]
    if other := [line for line in missed if not _MISSED.search(line)]:
        raise ValueError(f"{path}: not passed, and not a missed bound: {'; '.join(other)}")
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


def _composition(table, name, commit, judged, render_home):
    """The binding and routes of each measured event, and the digest of the one subscriber file the
    home runs for them on relay `commit`: in its proposed cutover where a binding has one, live
    otherwise. Its other bindings can be on another file."""
    home, files = table.homes[name], table.subscriber_files | table.target_files
    held = {}
    for binding in home.bindings:
        for line in binding.target:
            if line.kind == "relay" and table.runtimes[line.runtime].commit == commit:
                held.setdefault(line.relay_event or binding.event, []).append((binding, line))
    for path, event in judged:
        if event not in held:
            raise ValueError(f"{path}: {name} has no relay line for {event} on relay {commit}")
        if len(held[event]) > 1:
            raise ValueError(f"{path}: {name} has more than one relay line for {event} on relay {commit}")
    measured = {event: held[event][0] for _, event in judged}
    contents = {line.subscriber_file: subscriber_bytes(table, files[line.subscriber_file], render_home)
                for _, line in measured.values()}
    if len(set(contents.values())) != 1:
        raise ValueError(f"{name}: on relay {commit}, {', '.join(sorted(measured))} run more than one subscriber file: "
                         f"{', '.join(sorted(contents))}; make an entry for each")
    events = {}
    for event, (binding, line) in measured.items():
        package = package_for(table, line.runtime, render_home)
        payload = admit_binding(table, home, binding, line, files, contents[line.subscriber_file], package)
        events[event] = binding, call(package, "routes", payload)
    return events, sha256(next(iter(contents.values()))).hexdigest()


def _is_ruling(ruling):
    return isinstance(ruling, dict) and ruling and all(isinstance(quote, str) and quote.strip() for quote in ruling.values())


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
        if "latencyRuling" in row and not _is_ruling(row["latencyRuling"]):
            raise ValueError(f'evidence {name}: latencyRuling must be {{"<case>": "<the user\'s words>"}}')


def _check_rulings(evidence, names, held):
    """Every case of one event that missed a bound has the user's ruling, on each of the event's
    routes `names`, and no other case has one."""
    missed_cases = set()
    for path, covered, missed, _ in held:
        if not missed:
            continue
        missed_cases.update(covered)
        if unruled := [f"{name} {case}" for name in names for case in covered
                       if case not in evidence[name].get("latencyRuling", {})]:
            raise ValueError(f"{path}: not passed, and no latencyRuling for {', '.join(unruled)}: {'; '.join(missed)}")
    for name in names:
        if extra := evidence[name].get("latencyRuling", {}).keys() - missed_cases:
            raise ValueError(f"evidence {name}: a latencyRuling for {', '.join(sorted(extra))}, which missed no bound")


def build_entry(table, name: str, commit: str, judges: list[Path], evidence: dict, *, home: Path) -> dict:
    """relay's BuildEntry for the composition the home `name` runs on relay `commit`."""
    if name not in table.homes:
        raise ValueError(f"no home {name!r}; the table has {', '.join(table.homes)}")
    target = table.homes[name]
    results = [(path, *_judged(path, target.harness, commit)) for path in judges]
    composition, digest = _composition(table, name, commit, [(path, event) for path, event, *_ in results], home)

    measured, cases, budgets = {}, {}, {}
    for path, event, case, outer, missed, lines in results:
        binding, event_routes = composition[event]
        named = {other for _, judged_event, other, *_ in results if judged_event == event}
        try:
            covered = _covered(target, binding, case, named)
        except ValueError as error:
            raise ValueError(f"{path}: {event}: {error}") from error
        if not covered or set(covered) & set(cases.get(event, ())):
            raise ValueError(f"{path}: {event} {case or 'without a case'} is already measured by another judge output")
        # Admission takes a result only at a budget no larger than the binding's.
        if outer > (budget := min(route["outerMs"] for route in event_routes)):
            raise ValueError(f"{path}: measured at {outer} ms, above the binding's {budget}")
        cases.setdefault(event, []).extend(covered)
        budgets[event] = max(outer, budgets.get(event, 0))
        measured.setdefault(event, []).append((path, covered, missed, lines))
    routes = [route for event in measured for route in composition[event][1]]
    _check_evidence(evidence, routes)
    for event, held in measured.items():
        _check_rulings(evidence, [f"{event}:{route['role']}" for route in composition[event][1]], held)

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
        latency = [line for *_, lines in measured[event] for line in lines]
        latency += [f"{case} is recorded as passed on the user's ruling: {quote}"
                    for case, quote in row.get("latencyRuling", {}).items()]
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
