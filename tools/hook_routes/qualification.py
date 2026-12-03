"""Compare qualification records with a binding and its actual relay composition.

The binding's own relay says which routes the binding installs; the standalone pin's relay
admits them against the harness's schema-2 record merged with the probing host's shared
observations file beside it (`<harness>.observations.json`) and the host contract store, once
for each session mode the binding serves.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys

from .relay_runtime import budget_payload, call, package_for, standalone_package
from .render import subscriber_address, subscriber_bytes
from .rules import RELAY_BUILTINS, ask_evidence_version, fixed_tool, possible_entries, selected_entries
from .table import Finding

__all__ = ["admit_binding", "check_binding", "qualification_findings"]

# hq's session modes, and the name relay's contract blocks give each.
_MODES = {"interactive": "interactive", "non-interactive": "print"}


def _record(directory, policy, filenames):
    if len(filenames) != 1:
        raise ValueError(f"{policy}: a relay route cites its harness's one qualification record, not {len(filenames)}")
    name, = filenames
    path = directory / name
    if Path(name).name != name or not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError(f"record outside qualification directory: {name}")
    return name, path.read_text()


def _observations(directory, harness):
    """The shared observations file the platform's probing host promotes into, beside the record."""
    return str(directory / f"{harness}.observations.json")


def _newest_version(admission, harness, name, text, observations):
    """The latest harness version with a cell observed passed or drift on this platform, across the
    record, the shared observations file and the host store: what a static check admits. A block
    of unknown cells (and the not-applicable cells every run writes) does not move it."""
    versions = call(admission, "observed", dict(harness=harness, record=text, observations=observations,
                                                platform=sys.platform))
    if not versions:
        raise ValueError(f"{name}: no passed or drifted contract observation for platform {sys.platform}")
    return max(versions, key=lambda version: tuple(map(int, version.split("."))))


def _evidence(table, line, entries):
    policies = dict.fromkeys((*line.policies, *(table.subscribers[e.name].policy for e in entries)))
    return {policy: state.records for policy in policies
            if (state := table.policy_state(policy, line)) and state.kind == "relay"}


def admit_binding(table, home, binding, line, files, data, package):
    """Check this declaration against the selection and budget of its pinned relay."""
    if problem := line.relay_timeout_problem():
        raise ValueError(problem)
    payload = budget_payload(home, binding, line, data, tool=fixed_tool(home, binding))
    actual = call(package, "budget", payload)
    expected = selected_entries(table, files, home, binding, line)
    if line.relay_kind is not None and line.relay_kind != actual["kind"]:
        raise ValueError(f"declared relay_kind {line.relay_kind} differs from pinned relay's {actual['kind']}")
    if set(actual["subscribers"]) != {e.name for e in expected}:
        raise ValueError(f"declared selector coverage differs from pinned relay's {actual['subscribers']}")
    selected_policies = {table.subscribers[name].policy for name in actual["subscribers"]}
    missing = set(line.policies) - selected_policies - RELAY_BUILTINS
    if missing:
        raise ValueError(f"no selected subscriber for {', '.join(sorted(missing))}")

    if payload["event"] not in (binding.event, f"{binding.event}:{binding.matcher}"):
        raise ValueError(f"{payload['event']} does not name the rendered event and matcher")
    return payload


def _line_findings(table, home, binding, line, files, records_dir, render_home, versions, where):
    # A declared or omitted kind cannot prove that a qualified subscriber is
    # absent. Only the pinned runtime knows which kind this event projects.
    if not _evidence(table, line, possible_entries(files, home, binding, line)):
        return
    source = files[line.subscriber_file]
    data = subscriber_bytes(table, source, render_home)
    package = package_for(table, line.runtime, render_home)
    payload = admit_binding(table, home, binding, line, files, data, package)
    evidence = _evidence(table, line, selected_entries(table, files, home, binding, line))
    if not evidence:
        return
    if versions is not None and home.harness not in versions:
        raise ValueError(f"could not observe the installed version for {home.harness}")
    digest = sha256(data).hexdigest()
    expected_address = f"{line.runtime}-{digest[:12]}/relay/subscribers.json"
    if subscriber_address(source, data, render_home) != expected_address:
        raise ValueError(f"qualified relay binding needs its digest-addressed file {expected_address}")

    records = {}
    for policy, filenames in evidence.items():
        name, text = _record(records_dir, policy, filenames)
        records.setdefault((name, text), []).append(policy)
    routes = call(package, "routes", payload)
    admission = standalone_package(table.source, render_home)
    observations = _observations(records_dir, home.harness)
    for (name, text), policies in records.items():
        cited = f"{where}:{','.join(policies)}"
        version = (_newest_version(admission, home.harness, name, text, observations) if versions is None
                   else versions[home.harness])
        for mode, relay_mode in _MODES.items():
            target = dict(harness=home.harness, version=version, mode=relay_mode, platform=sys.platform,
                          relayCommit=table.runtimes[line.runtime].commit, configDigest=digest)
            try:
                result = call(admission, "qualify", dict(harness=home.harness, routes=routes, record=text,
                                                         target=target, observations=observations))
            except ValueError as error:
                yield Finding("qualification", cited, f"{name} {mode}: {error}")
                continue
            for warning in result["warnings"]:
                yield Finding("qualification-carried", cited, f"{name} {mode}: {warning}")


def check_binding(table, binding, records_dir: Path, *, home=None, target=None, versions=None) -> list[Finding]:
    render_home = Path.home() if home is None else home
    name, settings, index, _ = next(row for row in table.bindings() if row[3] is binding)
    variants = []
    if target is not True:
        variants.append(("state", binding.lines))
    if target is True or (target is None and binding.next is not None):
        variants.append(("next", binding.target))
    findings = []
    for which, lines in variants:
        files = table.subscriber_files if which == "state" else table.subscriber_files | table.target_files
        for line in lines:
            where = f"{name}:{binding.event}[{index}]:{which}"
            if line.kind == "ask":
                if versions is None:
                    continue
                for policy in line.policies:
                    state = table.policy_state(policy, line)
                    probed = None if state is None or state.kind != "ask" else ask_evidence_version(state.evidence)
                    if probed is None:
                        continue
                    if settings.harness not in versions:
                        findings.append(Finding("qualification", f"{where}:{policy}",
                                                f"could not observe the installed version for {settings.harness}"))
                    elif versions[settings.harness] != probed:
                        findings.append(Finding("qualification", f"{where}:{policy}",
                                                f"{settings.harness} {versions[settings.harness]} differs from ask route evidence {probed}"))
                continue
            if line.kind != "relay":
                continue
            try:
                findings.extend(_line_findings(table, settings, binding, line, files, records_dir,
                                                render_home, versions, where))
            except (OSError, ValueError, KeyError, TypeError) as error:
                findings.append(Finding("qualification", where, str(error)))
    return findings


def qualification_findings(table, *, home=None, target=None, versions=None):
    directory = table.root / "harnesses/qualification"
    return [finding for _, _, _, binding in table.bindings()
            for finding in check_binding(table, binding, directory, home=home, target=target, versions=versions)]
