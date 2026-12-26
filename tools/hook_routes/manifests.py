"""Describe one route's change for relay's latency runner, from two compositions.

The baseline is the composition an operator commit recorded; the candidate is the composition
of the live table, of its proposed cutover or of a slice. What the runner may time is relay's
decision: each description is given to relay's own manifest validator, and its refusal is the
error. The bundle the runner reads is written by write_bundle.mjs, with relay's tools.
"""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .composition import Composition, Recorded, Relay, composition_at, hooks_table, recorded, settings_member
from .relay_runtime import NODE
from .render import composition, relay_configs
from .rules import RELAY_BUILTINS
from .table import Table

__all__ = ["Branch", "Inexpressible", "RouteDescription", "baseline_at", "build", "check_expressible", "describe"]

_LITERALS = re.compile(r"[A-Za-z0-9_]+(\|[A-Za-z0-9_]+)*")
_NAME = re.compile(r"[A-Za-z0-9_.+-]+")
_WRITER = Path(__file__).with_name("write_bundle.mjs")
# write_bundle.mjs exits with this when relay's validator refuses the manifest.
_REFUSED = 3


class Inexpressible(ValueError):
    """A change relay's manifest format cannot carry."""


@dataclass(frozen=True)
class Branch:
    """One command the baseline, or only the candidate, launches beside relay's subscribers."""
    name: str
    role: str  # "native" or "deployed-relay"
    migrates: bool = False  # a native branch whose work the candidate runs as a subscriber


@dataclass(frozen=True)
class RouteDescription:
    harness: str
    event: str
    case: str | None  # the one matcher value this description covers, when its lines are its own
    cases: tuple[str, ...]
    baseline: tuple[Branch, ...]
    added: tuple[Branch, ...]  # native branches only the candidate runs
    paired: tuple[tuple[str, str], ...]  # baseline invocation, candidate subscriber
    notices: tuple[str, ...]
    observers: tuple[str, ...]
    candidate_only: str | None  # "candidate:<name>" of a new addressed guard
    relayed_cases: tuple[str, ...] | None  # the matcher values the baseline relays, when only some are
    deployed: Relay | None
    candidate: Relay


def baseline_at(repository: Path, commit: str, home: str) -> tuple[Composition, Recorded]:
    """The composition an operator commit recorded and the settings file it committed for `home`.
    Settings whose hook table is not the one the composition gives are refused: a manifest built
    from them would describe something that never ran."""
    wiring = composition_at(repository, commit)
    if home not in wiring.homes:
        raise ValueError(f"the composition at {commit} has no home {home}")
    described = wiring.homes[home]
    settings = recorded(repository, commit, described.settings)
    try:
        table = json.loads(settings.data).get(settings_member(described.harness))
    except (AttributeError, ValueError) as error:
        raise ValueError(f"{described.settings} at {settings.commit} is not a settings file: {error}") from error
    if table != hooks_table(described):
        raise ValueError(f"{described.settings} at {settings.commit}: its hook table differs from the composition "
                         "recorded beside it, so the commit cannot be a baseline")
    return wiring, settings


def _literals(matcher):
    """The values a matcher names, or None when it selects every invocation."""
    if matcher in (None, "", "*"):
        return None
    if not _LITERALS.fullmatch(matcher):
        raise ValueError(f"matcher {matcher!r} is not a list of literal values")
    return matcher.split("|")


def _lines(home, event, case):
    """The lines one invocation runs, in order: `case` is its matcher value, or None for an
    invocation no group names."""
    return tuple(
        line for binding in home.bindings if binding.event == event
        and ((named := _literals(binding.matcher)) is None or case in named)
        for line in binding.lines)


def _relay_of(lines, event, side):
    relays = [line.relay for line in lines if line.relay is not None]
    if len(relays) > 1 or any(relay.event != event for relay in relays):
        raise ValueError(f"{event}: the {side} runs relay lines this route key does not name once")
    return relays[0] if relays else None


def _own(line):
    return [policy for policy in line.policies if policy not in RELAY_BUILTINS]


def _commands(lines, other):
    """The native lines that hold policies the `other` side also runs natively, each as those policies."""
    return [kept for line in lines if line.relay is None if (kept := [policy for policy in _own(line) if policy in other])]


def _named(commands):
    return ", ".join("+".join(command) for command in commands)


def _take(remaining, wanted):
    """Remove and return the subscribers `wanted` accepts."""
    taken = [subscriber for subscriber in remaining if wanted(subscriber)]
    for subscriber in taken:
        remaining.remove(subscriber)
    return taken


def _work(event, before, after):
    """What one invocation's lines amount to, or None where the candidate relays nothing."""
    deployed, candidate = _relay_of(before, event, "baseline"), _relay_of(after, event, "candidate")
    if candidate is None:
        if deployed is not None:
            raise Inexpressible(f"{event}: the baseline relays this event and the candidate does not relay it")
        return None
    native_before = {policy for line in before if line.relay is None for policy in _own(line)}
    native_after = {policy for line in after if line.relay is None for policy in _own(line)}
    # A native line is one command, and a manifest counts a branch for each. So the candidate holds
    # the retained policies line by line as the baseline does, and its new work on lines of its own.
    for line in after:
        if line.relay is None and (kept := [policy for policy in _own(line) if policy in native_before]):
            if new := [policy for policy in _own(line) if policy not in native_before]:
                raise Inexpressible(f"{event}: the candidate adds {'+'.join(new)} to the native line {'+'.join(kept)}, "
                                    "which a manifest would time as a command of its own")
    held, holds = _commands(before, native_after), _commands(after, native_before)
    if sorted(map(sorted, held)) != sorted(map(sorted, holds)):
        raise Inexpressible(f"{event}: the baseline runs the native lines {_named(held)} and the candidate {_named(holds)}, "
                            "and a manifest cannot say that one command became several or several one")
    remaining = list(candidate.subscribers)
    partner = {}
    if deployed is not None:
        # The same subscriber first; then one of the same policy and role, which a rename leaves.
        for same in (lambda old, new: new.name == old.name, lambda old, new: (new.policy, new.role) == (old.policy, old.role)):
            for old in deployed.subscribers:
                if old.name not in partner:
                    found = next((new for new in remaining if same(old, new)), None)
                    if found is not None:
                        remaining.remove(found)
                        partner[old.name] = found.name
        for old in deployed.subscribers:
            if old.name not in partner:
                raise Inexpressible(f"{event}: the baseline runs {old.name} and the candidate does not")
    branches, paired = [], []
    for line in before:
        if line.relay is not None:
            branches.append(Branch("deployed-relay", "deployed-relay"))
            paired.extend((f"deployed-relay:{old.name}", partner[old.name]) for old in line.relay.subscribers)
            continue
        kept = [policy for policy in _own(line) if policy in native_after]
        if kept:
            branches.append(Branch("+".join(kept), "native"))
        for policy in _own(line):
            if policy in native_after:
                continue
            moved = _take(remaining, lambda subscriber: subscriber.policy == policy)
            if not moved:
                raise Inexpressible(f"{event}: the baseline runs {policy} and the candidate does not")
            for subscriber in moved:
                branches.append(Branch(f"{policy}.{subscriber.name}", "native", migrates=True))
                paired.append((branches[-1].name, subscriber.name))
    added = [Branch("+".join(new), "native") for line in after if line.relay is None
             if (new := [policy for policy in _own(line) if policy not in native_before])]
    notices = [subscriber.name for subscriber in _take(remaining, lambda subscriber: subscriber.role == "notice")]
    observers = [subscriber.name for subscriber in _take(remaining, lambda subscriber: subscriber.role == "observer")]
    addressed = _take(remaining, lambda subscriber: subscriber.role == "guard" and subscriber.purpose == "addressed-delivery")
    for subscriber in (*addressed[1:], *remaining):
        raise Inexpressible(f"{event}: the candidate adds the {subscriber.role} {subscriber.name}, which no manifest "
                            "declares as new work")
    names = [branch.name for branch in (*branches, *added)]
    for name in names:
        if not _NAME.fullmatch(name) or names.count(name) > 1:
            raise ValueError(f"{event}: the branch name {name!r} is repeated or is not a plain name")
    return dict(baseline=tuple(branches), added=tuple(added), paired=tuple(paired), notices=tuple(notices),
                observers=tuple(observers), candidate_only=f"candidate:{addressed[0].name}" if addressed else None,
                deployed=deployed, candidate=candidate)


def describe(before: Composition, after: Composition, home: str, event: str) -> tuple[RouteDescription, ...]:
    """The descriptions of one route of `home`, from its baseline and candidate compositions.
    `event` is the route key relay is given. Matcher values that run the same lines before and
    after share one description; a value whose lines are its own gets one, naming it as `case`."""
    for side, wiring in (("baseline", before), ("candidate", after)):
        if home not in wiring.homes:
            raise ValueError(f"the {side} composition has no home {home}")
    old, new = before.homes[home], after.homes[home]
    if old.harness != new.harness:
        raise ValueError(f"{home}: the baseline is {old.harness} and the candidate {new.harness}")
    native, _, named = event.partition(":")
    if named:
        cases = [named]
    else:
        matchers = [_literals(binding.matcher) for side in (old, new) for binding in side.bindings if binding.event == native]
        cases = list(dict.fromkeys(value for values in matchers if values is not None for value in values))
        if None in matchers:
            cases.append(None)
    works = {}
    for case in cases:
        work = _work(event, _lines(old, native, case), _lines(new, native, case))
        if work is not None:
            works[case] = work
    if not works:
        raise ValueError(f"{home} relays nothing on {event}")

    # Values with the same lines on both sides are one group; at most one group goes unnamed.
    groups = {}
    for case in works:
        groups.setdefault((_lines(old, native, case), _lines(new, native, case)), []).append(case)
    several = [group for group in groups.values() if len(group) > 1]
    relayed = [case for case, work in works.items() if work["deployed"] is not None]
    mixed = 0 < len(relayed) < len(works)
    # The inventory lists the values a deployment relays, and a description that names no value is
    # read as relayed with its event. So where only some values are relayed, an unrelayed group
    # names each of its values. The invocations no group names are then unrelayed themselves (a
    # relay line for them would run on every value), and nothing can say so.
    shared = next((group for group in groups.values() if None in group), None)
    if shared is not None and mixed:
        raise Inexpressible(f"{event}: the baseline relays {', '.join(relayed)} and not the invocations that name "
                            "no matcher value, which relay's inventory cannot say")
    if shared is None and (named or len(several) == 1):
        shared = several[0] if several else [named]
        if mixed and shared[0] not in relayed:
            shared = None
    label = "other" if len(cases) > 1 else "all"

    def route(case, members):
        return RouteDescription(harness=new.harness, event=event, case=case,
                                cases=tuple(label if member is None else member for member in members),
                                relayed_cases=tuple(relayed) if mixed else None, **works[members[0]])
    described = [] if shared is None else [route(None, shared)]
    described += [route(case, [case]) for case in works if shared is None or case not in shared]
    return tuple(described)


def _node(arguments, request, *, timeout_s):
    # The tools read only what they are given: no variable of this process reaches them, and their
    # home is an empty directory of their own.
    with tempfile.TemporaryDirectory() as home:
        try:
            return subprocess.run([NODE, _WRITER, *arguments], input=json.dumps(request), capture_output=True, text=True,
                                  timeout=timeout_s, env={"PATH": os.defpath, "HOME": home})
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"write_bundle.mjs exceeded {timeout_s} seconds") from error


def _where(route):
    return f"{route.harness} {route.event}" + ("" if route.case is None else f" {route.case}")


def check_expressible(tools: Path, route: RouteDescription) -> None:
    """Give relay's own validator the manifest this description becomes. `tools` is a relay
    checkout holding the qualification tools; its refusal is raised in its own words."""
    result = _node(["--check", str(tools)], asdict(route), timeout_s=30)
    if result.returncode == _REFUSED:
        raise Inexpressible(f"{_where(route)}: {result.stderr.strip()}")
    if result.returncode:
        raise ValueError(f"{_where(route)}: write_bundle.mjs: {result.stderr.strip() or result.returncode}")


def build(table: Table, home: Path, *, name: str, events: list[str], baseline: str, tools: Path, relay: Path,
          version: str, out: Path) -> list[str]:
    """Write the bundle relay's runner times for these events of the home `name`. `table` is the
    candidate, `baseline` a commit of the operator repository the table lives in, `relay` a checkout
    of the candidate's relay and `version` the harness version the measurement records. Returns
    one `sha256  file` line for each manifest set and workload written under `out`, and a `#`
    line for each route timed at a wider outer budget than relay's workload names."""
    before, settings = baseline_at(table.root, baseline, name)
    after = composition(table, home)
    routes = [route for event in dict.fromkeys(events) for route in describe(before, after, name, event)]
    for route in routes:
        check_expressible(tools, route)
    configs = relay_configs(table, home)
    request = {
        "tools": str(tools), "relay": str(relay), "out": str(out), "version": version, "harness": routes[0].harness,
        "settings": {"root": str(table.root), "commit": settings.commit, "path": before.homes[name].settings,
                     "blob": settings.blob},
        "routes": [asdict(route) | {"config": configs[route.candidate.address].decode("utf-8")} for route in routes],
    }
    result = _node([], request, timeout_s=120)
    if result.returncode == _REFUSED:
        raise Inexpressible(result.stderr.strip())
    if result.returncode:
        raise ValueError(f"write_bundle.mjs: {result.stderr.strip() or result.returncode}")
    return result.stdout.splitlines()
