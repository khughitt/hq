"""Check the live and proposed policy paths independently."""
from dataclasses import dataclass
import json
from pathlib import Path
from posixpath import normpath
import re
import shlex

from .table import Finding, RouteState, Table

__all__ = [
    "PolicyRoute", "RELAY_BUILTINS", "ask_evidence_version", "checkout_path_findings",
    "fixed_tool", "possible_entries", "route_status", "selected_entries",
    "settings_checkout_path_findings", "validate",
]

_NOTIFICATION_MATCHERS = {"idle_prompt", "permission_prompt"}
_SESSION_SOURCES = frozenset({"startup", "resume", "clear", "compact"})
_HOME_PREFIXES = ("~/", "@HOME@/", "$HOME/", "${HOME}/")
_AGY_BRIDGE = "d/hq/harnesses/agy/hook"
_ASK_EVIDENCE = re.compile(r"\S+@(\d+\.\d+\.\d+(?:[-+][\w.+-]+)?)\Z")
RELAY_BUILTINS = {"relay-hooks", "relay-provenance"}


def ask_evidence_version(evidence: str | None) -> str | None:
    if not isinstance(evidence, str):
        return None
    match = _ASK_EVIDENCE.fullmatch(evidence.strip())
    return None if match is None else match[1]


@dataclass(frozen=True)
class PolicyRoute:
    policy: str
    home: str
    event: str
    matcher: str | None
    state: RouteState | None
    next: RouteState | None
    moving: bool


def _where(home, binding, index):
    return f"{home}:{binding.event}[{index}]"


def _repository_paths(token, render_home):
    for prefix in _HOME_PREFIXES:
        if token.startswith(prefix):
            token = f"{render_home}/{token[len(prefix):]}"
            break
    path = normpath(token).replace("//", "/")
    # Literal d/ paths and paths under either home retain their own meaning.
    candidates = {path}
    for home in (render_home, Path.home()):
        if path.startswith("/"):
            home = home.absolute()
        base = normpath(str(home)).replace("//", "/").rstrip("/")
        candidates.add(path.removeprefix(f"{base}/"))
    return {candidate for candidate in candidates if candidate.startswith("d/")}


def fixed_tool(home, binding):
    if (home.harness in ("claude-code", "codex")
            and binding.event in ("PreToolUse", "PostToolUse", "PostToolUseFailure")
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", binding.matcher or "")):
        return binding.matcher
    return None


def possible_entries(files, home, binding, line):
    """Entries the harness, native event and fixed tool have not excluded."""
    if line.subscriber_file is None:
        return ()
    tool = fixed_tool(home, binding)
    event = line.relay_event or binding.event
    return tuple(
        entry for entry in files[line.subscriber_file].subscribers
        if (entry.harnesses is None or home.harness in entry.harnesses)
        and (entry.nativeEvents is None or event in entry.nativeEvents)
        and (entry.tools is None or tool is None or tool in entry.tools)
    )


def selected_entries(table, files, home, binding, line):
    return tuple(
        entry for entry in possible_entries(files, home, binding, line)
        if (entry.kinds is None or line.relay_kind is None or line.relay_kind in entry.kinds)
        and (line.relay_kind is not None or entry.nativeEvents is not None or entry.kinds is None
             or table.subscribers[entry.name].policy in line.policies)
    )


def _declared_policies(table, line, entries):
    return dict.fromkeys((*line.policies, *(table.subscribers[entry.name].policy for entry in entries)))


def _session_sources(matcher):
    """The sources a SessionStart matcher names, or None when it is not a plain list of them."""
    sources = frozenset((matcher or "").split("|"))
    return sources if sources <= _SESSION_SOURCES else None


def _overlap(event, left, right):
    if event == "Notification" and {left, right} == _NOTIFICATION_MATCHERS:
        return False
    if event == "SessionStart":
        sources = _session_sources(left), _session_sources(right)
        return None in sources or not sources[0].isdisjoint(sources[1])
    return True


def _state_problem(state, kind, *, records):
    if state is None:
        return "a runnable policy needs a declared state"
    if state.kind == "native" and kind == "native" and _text(state.owner) and _text(state.reason):
        return None
    if state.kind == "existing" and kind == "relay" and _text(state.owner) and _text(state.grant):
        return None
    if state.kind == kind == "relay" and (not records or state.records and all(map(_text, state.records))):
        return None
    if state.kind == kind == "bridge" and _text(state.evidence):
        return None
    if state.kind == kind == "ask" and _text(state.owner) and ask_evidence_version(state.evidence) is not None:
        return None
    return f"{state.kind} state on a {kind} line needs its owner and reason, owner and grant, records, ask owner and @version evidence, or bridge evidence"


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _configuration(table, *, target):
    files = table.subscriber_files
    if target:
        files = files | table.target_files
    for name, home, index, binding in table.bindings():
        lines = binding.target if target else binding.lines
        for line in lines:
            yield name, home, index, binding, line, files


def route_status(table: Table) -> list[PolicyRoute]:
    def collect(target):
        routes = {}
        for name, home, _, binding, line, files in _configuration(table, target=target):
            entries = selected_entries(table, files, home, binding, line)
            for policy in _declared_policies(table, line, entries):
                key = (policy, name, binding.event, binding.matcher)
                routes[key] = (table.policy_state(policy, line), binding.next is not None)
        return routes

    live, target = collect(False), collect(True)
    status = []
    for key in dict.fromkeys((*live, *target)):
        state, leaves_binding = live.get(key, (None, False))
        next_state, enters_binding = target.get(key, (None, False))
        moving = leaves_binding or enters_binding
        status.append(PolicyRoute(*key, state, next_state if moving else None, moving))
    return status


def _repository_tokens(table, binding, line, home, render_home):
    args = []
    if line.command is not None:
        command = shlex.split(line.command)
        if line.kind == "bridge" and home.harness == "agy" and command:
            # The bridge shell expands a leading ~/ in the literal command it receives.
            args.append(str(table.runtimes[line.runtime].package_dir(render_home)))
            transport_home = Path.home() if command[0].startswith("~/") else render_home
            if _repository_paths(command[0], transport_home) == {_AGY_BRIDGE}:
                command = command[1:]
        args.extend(command)
    for argv in line.delegates:
        args.extend(argv)
    if line.kind in ("relay", "ask"):
        args.extend(table.runtimes[line.runtime].argv(render_home))
    return [arg for arg in args if _repository_paths(arg, render_home)]


def _owns_repository_path(state):
    return state is not None and state.kind in ("native", "existing") and _text(state.owner)


def _check_subscriber_paths(table, render_home, *, target):
    if target:
        files = table.subscriber_files | table.target_files
        reconcile = table.reconciliation_next or table.reconciliation_file
        used = set() if reconcile is None else {reconcile}
    else:
        files = table.subscriber_files
        used = set(files)

    authorities = {}
    for _, home, _, binding, line, _ in _configuration(table, target=target):
        source = line.subscriber_file
        if source is None:
            continue
        used.add(source)
        entries = selected_entries(table, files, home, binding, line)
        for policy in _declared_policies(table, line, entries):
            key = source, policy
            authorities[key] = authorities.get(key, True) and _owns_repository_path(table.policy_state(policy, line))

    # Every entry is emitted, including those outside all selectors of a binding.
    for source in sorted(used):
        for entry in files[source].subscribers:
            subscriber = table.subscribers[entry.name]
            path = next((arg for arg in table.selected_argv(entry) if _repository_paths(arg, render_home)), None)
            if path is None:
                continue
            policy = subscriber.policy
            if not authorities.get((source, policy), _owns_repository_path(table.states.get(policy))):
                yield Finding("repository-path", f"{source}:{entry.name}",
                              f"subscriber repository path needs an owned native or existing policy: {path}")


def _check_configuration(table, render_home, *, target, records):
    findings = []
    paths = {}
    mode = "next" if target else "state"
    for name, home, index, binding, line, files in _configuration(table, target=target):
        entries = selected_entries(table, files, home, binding, line)
        if problem := line.relay_timeout_problem():
            findings.append(Finding("relay-timeout", f"{_where(name, binding, index)}:{mode}", problem))
        subscriber_policies = {table.subscribers[entry.name].policy for entry in entries}
        for policy in _declared_policies(table, line, entries):
            where = f"{_where(name, binding, index)}:{policy}:{mode}"
            state = table.policy_state(policy, line)
            problem = _state_problem(state, line.kind, records=records)
            if problem is not None:
                findings.append(Finding("route-state", where, problem))
            elif line.kind == "relay" and policy not in RELAY_BUILTINS and policy not in subscriber_policies:
                findings.append(Finding("route-selection", where, "relay route needs a subscriber on this binding"))
            # A grandfathered path is permitted only if it has a named owner.
            if state is not None and state.kind not in ("native", "existing"):
                args = _repository_tokens(table, binding, line, home, render_home)
                if args:
                    findings.append(Finding("repository-path", where, f"repository path in {state.kind} route: {args[0]}"))
            key = (name, binding.event, policy)
            prior = paths.setdefault(key, [])
            if any(_overlap(binding.event, matcher, binding.matcher) for matcher in prior):
                findings.append(Finding("duplicate-route", where, "policy can run on more than one path"))
            prior.append(binding.matcher)
    return findings


def _reconcile_observers(table, source):
    return {
        entry.name for entry in source.subscribers
        if table.subscribers[entry.name].role == "observer" and "reconcile" in (entry.kinds or ())
    }


def _check_reconciliation(table, removals):
    files = table.subscriber_files | table.target_files
    current_name = table.reconciliation_file
    if current_name is None and table.reconciliation_next is None:
        return  # no relay routes: nothing to reconcile
    current = set() if current_name is None else _reconcile_observers(table, table.subscriber_files[current_name])

    def required(target):
        names = {line.subscriber_file for _, _, _, _, line, _ in _configuration(table, target=target)}
        return current.union(*(_reconcile_observers(table, files[name]) for name in names - {None}))

    live_missing = required(False) - current
    if live_missing:
        yield Finding("reconciliation", current_name,
                      f"missing reconcile observers: {', '.join(sorted(live_missing))}")
    target_name = table.reconciliation_next or current_name
    target_missing = required(True) - removals - _reconcile_observers(table, files[target_name])
    if target_name == current_name:
        target_missing -= live_missing
    if target_missing:
        yield Finding("reconciliation", target_name,
                      f"missing reconcile observers in target: {', '.join(sorted(target_missing))}")


def _check_removals(table, removals):
    files = table.subscriber_files | table.target_files
    for name, home, index, binding in table.bindings():
        current_entries = {
            entry.name
            for line in binding.lines if line.subscriber_file is not None
            for entry in table.subscriber_files[line.subscriber_file].subscribers
        }
        for line in binding.target:
            if line.subscriber_file is None:
                continue
            retained = {entry.name for entry in files[line.subscriber_file].subscribers} & removals
            for entry in sorted(retained):
                where = _where(name, binding, index)
                detail = "move this binding off its containing file" if entry in current_entries else "drop it from the target composition"
                yield Finding("retirement-reference", where, f"{entry}: {detail}")
    target_name = table.reconciliation_next or table.reconciliation_file
    for entry in () if target_name is None else files[target_name].subscribers:
        if entry.name in removals:
            yield Finding("retirement-reference", target_name, f"{entry.name} is still present in reconciliation")


def _coverage_key(name, binding):
    return name, binding.event, None if binding.matcher == "*" else binding.matcher


def _includes_filter(allowed, required):
    return allowed is None or (required is not None and set(required).issubset(allowed))


def _preserves_selection(line, entry, target_line, target_entry, binding, tool):
    if (target_line.relay_event or binding.event) != (line.relay_event or binding.event):
        return False
    if line.relay_kind is not None and target_line.relay_kind not in (None, line.relay_kind):
        return False
    kinds = (line.relay_kind,) if line.relay_kind is not None else entry.kinds
    tools = (tool,) if tool is not None else entry.tools
    return _includes_filter(target_entry.kinds, kinds) and _includes_filter(target_entry.tools, tools)


def _check_route_drops(table):
    """Each drop names an owner and a built-in route that the live table has and the target ends."""
    live, target = set(), set()
    for name, _, _, binding, line, _ in _configuration(table, target=False):
        live.update((name, binding.event, policy) for policy in line.policies)
    for name, _, _, binding, line, _ in _configuration(table, target=True):
        target.update((name, binding.event, policy) for policy in line.policies)
    seen = set()
    for drop in table.route_drops:
        key = (drop.home, drop.event, drop.policy)
        where = ":".join(key)
        if not _text(drop.owner) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*-[a-f0-9]{6}", drop.owner):
            yield Finding("route-drop", where, "route drop needs an authorizing owner task")
        elif drop.policy not in RELAY_BUILTINS:
            yield Finding("route-drop", where, "only a relay built-in route can be dropped; retire a subscriber with removals")
        elif key in seen:
            yield Finding("route-drop", where, "route is listed for dropping twice")
        elif key not in live:
            yield Finding("route-drop", where, "no live route to drop")
        elif key in target:
            yield Finding("route-drop", where, "the target still routes this policy")
        seen.add(key)


def _check_cutover_coverage(table, removals):
    dropped = {(drop.home, drop.event, drop.policy) for drop in table.route_drops}
    target_policies = {}
    target_entries = {}
    for name, home, _, binding, line, files in _configuration(table, target=True):
        key = _coverage_key(name, binding)
        entries = selected_entries(table, files, home, binding, line)
        target_policies.setdefault(key, set()).update(_declared_policies(table, line, entries))
        target_entries.setdefault(key, []).extend((line, entry) for entry in entries)

    for name, home, index, binding, line, files in _configuration(table, target=False):
        if binding.next is None:
            continue
        key = _coverage_key(name, binding)
        where = _where(name, binding, index)
        entries = selected_entries(table, files, home, binding, line)
        for policy in _declared_policies(table, line, entries):
            if policy in target_policies.get(key, ()) or (name, binding.event, policy) in dropped:
                continue
            retired = {entry.name for entry in entries if table.subscribers[entry.name].policy == policy}
            if retired and retired <= removals and policy not in RELAY_BUILTINS:
                continue
            yield Finding("missing-route", f"{where}:{policy}:next", "live policy needs a target path on this binding's event and matcher")

        tool = fixed_tool(home, binding)
        for entry in entries:
            if entry.name in removals:
                continue
            if not any(entry.name == other.name and _preserves_selection(line, entry, next_line, other, binding, tool)
                       for next_line, other in target_entries.get(key, ())):
                yield Finding("cutover-composition", where,
                              f"target must retain the applicable selector for {entry.name}")


def validate(table: Table, *, home: Path | None = None, records: bool = True) -> list[Finding]:
    if home is None:
        home = Path.home()
    findings = []
    for name in sorted(table.subscriber_files.keys() & table.target_files.keys()):
        findings.append(Finding("cutover-scope", name, "target file would replace a live subscriber file"))
    if findings:
        return findings

    removals = set()
    for removal in table.removals:
        if not _text(removal.owner) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*-[a-f0-9]{6}", removal.owner):
            findings.append(Finding("removal-owner", removal.subscriber, "removal needs an authorizing owner task"))
        elif removal.subscriber not in table.subscribers:
            findings.append(Finding("removal-subscriber", removal.subscriber, "removal needs a declared subscriber"))
        elif removal.subscriber in removals:
            findings.append(Finding("removal-subscriber", removal.subscriber, "subscriber is listed for removal twice"))
        else:
            removals.add(removal.subscriber)

    current = _check_configuration(table, home, target=False, records=records)
    findings.extend(current)
    findings.extend(_check_subscriber_paths(table, home, target=False))
    has_moves = any(binding.next is not None for _, _, _, binding in table.bindings())
    if has_moves:
        # A defect inherited by the target is already reported against state.
        existing = {(finding.code, finding.where.removesuffix(":state"), finding.message) for finding in current}
        for finding in _check_configuration(table, home, target=True, records=records):
            if (finding.code, finding.where.removesuffix(":next"), finding.message) not in existing:
                findings.append(finding)
        findings.extend(_check_cutover_coverage(table, removals))
    if has_moves or table.reconciliation_next is not None:
        findings.extend(finding for finding in _check_subscriber_paths(table, home, target=True) if finding not in findings)
    findings.extend(_check_reconciliation(table, removals))
    findings.extend(_check_removals(table, removals))
    findings.extend(_check_route_drops(table))
    return findings


def _normalized_roots(roots):
    normalized = set()
    for root in roots:
        if root is None:
            continue
        path = Path(root)
        for variant in (path, path.resolve()):
            text = normpath(str(variant)).replace("//", "/").rstrip("/")
            if text and text != "/":
                normalized.add(text)
    return normalized


def _is_checkout_token(token, render_home, roots):
    if "@HQ@" in token:
        return True
    if _repository_paths(token, render_home):
        return True
    if not roots:
        return False
    expanded = token
    for prefix in _HOME_PREFIXES:
        if expanded.startswith(prefix):
            expanded = f"{render_home}/{expanded[len(prefix):]}"
            break
    if not expanded.startswith("/"):
        return False
    path = normpath(expanded).replace("//", "/")
    return any(path == root or path.startswith(f"{root}/") for root in roots)


def _checkout_tokens(tokens, render_home, roots):
    return [token for token in tokens if _is_checkout_token(token, render_home, roots)]


def _split_command(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def settings_checkout_path_findings(paths, *, home: Path | None = None, roots=()) -> list[Finding]:
    """Report checkout paths in harness settings files (such as statusLine.command)."""
    render_home = Path.home() if home is None else home
    normalized_roots = _normalized_roots(roots)
    findings = []
    for path in paths:
        settings_path = Path(path)
        if not settings_path.is_file():
            continue
        try:
            doc = json.loads(settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            findings.append(Finding("settings-read", str(settings_path), str(error)))
            continue
        if not isinstance(doc, dict):
            continue
        status_line = doc.get("statusLine")
        if isinstance(status_line, dict) and isinstance(status_line.get("command"), str):
            for token in _checkout_tokens(_split_command(status_line["command"]), render_home, normalized_roots):
                findings.append(Finding("checkout-path", f"{settings_path}:statusLine",
                                        f"checkout path in statusLine command: {token}"))
    return findings


def checkout_path_findings(
    table: Table,
    *,
    home: Path | None = None,
    roots=(),
    settings_paths=None,
) -> list[Finding]:
    """Report every checkout path in hook bindings, subscribers, and companion settings files."""
    render_home = Path.home() if home is None else home
    normalized_roots = _normalized_roots((*roots, table.launch))
    findings = []
    for name, settings, index, binding in table.bindings():
        variants = [("state", binding.lines)]
        if binding.next is not None:
            variants.append(("next", binding.next))
        for mode, lines in variants:
            where = f"{_where(name, binding, index)}:{mode}"
            for line in lines:
                tokens = []
                if line.command is not None:
                    tokens.extend(_split_command(line.command))
                for delegate in line.delegates:
                    tokens.extend(delegate)
                if line.kind in ("relay", "ask"):
                    tokens.extend(table.runtimes[line.runtime].argv(render_home))
                for token in _checkout_tokens(tokens, render_home, normalized_roots):
                    findings.append(Finding("checkout-path", where, f"checkout path in hook command: {token}"))
    for name, subscriber in sorted(table.subscribers.items()):
        for token in _checkout_tokens(subscriber.argv, render_home, normalized_roots):
            findings.append(Finding("checkout-path", f"subscribers.{name}",
                                    f"checkout path in subscriber argv: {token}"))
    for name, entry in table.replaced_commands():
        for token in _checkout_tokens(entry.argv, render_home, normalized_roots):
            findings.append(Finding("checkout-path", f"subscriber_files.{name}:{entry.name}",
                                    f"checkout path in selection argv: {token}"))
    if settings_paths is None:
        discovered = []
        for settings in table.homes.values():
            target = table.root / settings.path
            if settings.harness == "claude-code":
                discovered.append(target)
            elif settings.harness == "agy":
                discovered.append(target.with_name("settings.json"))
        settings_paths = tuple(dict.fromkeys(discovered))
    findings.extend(settings_checkout_path_findings(settings_paths, home=render_home, roots=normalized_roots))
    return findings
