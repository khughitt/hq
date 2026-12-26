"""Encode hook bindings in each harness's tracked settings format."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex

from .composition import COMPOSITION, Binding, Composition, Home, Line, Relay, Subscriber, encode, hooks_table, settings_member
from .rules import selected_entries, validate
from .table import Finding, SubscriberFile, Table, expand_path, load_candidate

__all__ = ["render_live", "render_next", "render_candidate", "splice_claude_hooks", "check_live",
           "subscriber_bytes", "subscriber_address", "claude_hooks", "settings_drift", "settings_files", "expand_command",
           "composition", "next_table", "candidate_table", "relay_configs"]


_SEARCH_PATH = "@SEARCH_PATH@"
_SEARCH_PATH_ARGUMENT = re.compile(rf"(?<!\S)PATH={_SEARCH_PATH}(?!\S)")


def _space(text, index):
    while index < len(text) and text[index] in " \r\n\t":
        index += 1
    return index


def _claude_hooks_span(text):
    decoder = json.JSONDecoder()
    opening = _space(text, 0)
    if text[opening:opening + 1] != "{":
        raise ValueError("Claude settings must be a JSON object")
    index = _space(text, opening + 1)
    span = None
    while text[index:index + 1] != "}":
        key, separator = decoder.raw_decode(text, index)
        colon = _space(text, separator)
        if not isinstance(key, str) or text[colon:colon + 1] != ":":
            raise ValueError("expected a JSON object member")
        start = _space(text, colon + 1)
        _, end = decoder.raw_decode(text, start)
        if key == "hooks":
            if span is not None:
                raise ValueError("duplicate top-level hooks member")
            line_start = text.rfind("\n", 0, index) + 1
            prefix = text[line_start:index]
            indent = prefix[:len(prefix) - len(prefix.lstrip(" \t"))]
            span = start, end, indent
        index = _space(text, end)
        if text[index:index + 1] != ",":
            break
        index = _space(text, index + 1)
        if text[index:index + 1] == "}":
            raise ValueError("unexpected trailing comma in Claude settings")
    if text[index:index + 1] != "}" or _space(text, index + 1) != len(text):
        raise ValueError("expected the end of the Claude settings object")
    if span is None:
        raise ValueError("missing top-level hooks member")
    return span


def claude_hooks(data: bytes):
    text = data.decode("utf-8")
    start, end, _ = _claude_hooks_span(text)
    return json.loads(text[start:end])


def splice_claude_hooks(text: str, hooks: dict) -> str:
    start, end, indent = _claude_hooks_span(text)
    value = json.dumps(hooks, indent=2, ensure_ascii=False).replace("\n", "\n" + indent)
    return text[:start] + value + text[end:]


def _json_file(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _quote(value):
    # The current relay images enclose even uncomplicated paths in single quotes.
    return "'" + value.replace("'", "'\"'\"'") + "'"


def expand_command(text, table, home):
    """Fill a declared command's placeholders: @HQ@ is the checkout installed hooks run from, and
    the argument PATH=@SEARCH_PATH@ the host's command directories in this home."""
    if "@HQ@" in text:
        if table.launch is None:
            raise ValueError(f"{text!r} uses @HQ@ but no launch path is known; run just setup or pass --launch")
        text = text.replace("@HQ@", shlex.quote(str(table.launch)))
    if _SEARCH_PATH in text:
        if not table.search_path:
            raise ValueError(f"{text!r} uses {_SEARCH_PATH} but the table has no search_path")
        # relay's command reader refuses a bare '=', so the whole argument is quoted.
        argument = _quote("PATH=" + ":".join(table.search_directories(home)))
        text = _SEARCH_PATH_ARGUMENT.sub(lambda _: argument, text)
        if _SEARCH_PATH in text:
            raise ValueError(f"{text!r}: {_SEARCH_PATH} is filled only as the bare argument PATH={_SEARCH_PATH}")
    return text


def _subscriber_path(table, name, home):
    source = table.subscriber_files[name]
    return home / ".config/relay" / subscriber_address(source, subscriber_bytes(table, source, home), home)


def _command(table, binding, line, harness, home):
    if line.kind == "native":
        return expand_command(line.command, table, home)
    command, script = table.runtimes[line.runtime].argv(home)
    if line.kind == "ask":
        handback = " --handback" if line.handback else ""
        return f"{_quote(command)} {_quote(script)} ask --harness {harness}{handback} {binding.event}"
    subscriber_path = _subscriber_path(table, line.subscriber_file, home)
    event = binding.event if line.relay_event is None else line.relay_event
    return (
        f"{_quote(command)} {_quote(script)}"
        f" hook --harness {harness} --outer-ms {line.outer_ms}"
        f" --subscribers {_quote(str(subscriber_path))} {event}"
    )


def _relay(table, settings, binding, line, home):
    """The relay a line runs and the subscribers the line selects from its file, in file order."""
    if line.kind != "relay":
        return None
    source = table.subscriber_files[line.subscriber_file]
    data = subscriber_bytes(table, source, home)
    selected = selected_entries(table, table.subscriber_files, settings, binding, line)
    return Relay(
        runtime=line.runtime, commit=table.runtimes[line.runtime].commit,
        event=binding.event if line.relay_event is None else line.relay_event,
        configDigest=sha256(data).hexdigest(), address=subscriber_address(source, data, home), outerMs=line.outer_ms,
        subscribers=tuple(
            Subscriber(entry.name, table.subscribers[entry.name].policy, table.subscribers[entry.name].role,
                       table.subscribers[entry.name].purpose, None if entry.tools is None else tuple(entry.tools))
            for entry in selected),
    )


def _wired(table, settings, home):
    """One home's lines as its settings file runs them."""
    return Home(settings.harness, settings.path, tuple(
        Binding(binding.event, binding.matcher, tuple(
            Line(line.policies, _command(table, binding, line, settings.harness, home), line.timeout,
                 _relay(table, settings, binding, line, home))
            for line in binding.lines))
        for binding in settings.bindings if binding.lines))


def composition(table: Table, home: Path) -> Composition:
    """What the table's lines wire in each home. The settings files are rendered from the same
    description, so the two cannot disagree."""
    return Composition({name: _wired(table, settings, home) for name, settings in table.homes.items()})


def relay_configs(table: Table, home: Path) -> dict[str, bytes]:
    """The bytes of each subscriber file a relay line of the homes runs, by its address."""
    files = {}
    for settings in table.homes.values():
        for binding in settings.bindings:
            for line in binding.lines:
                if line.kind == "relay":
                    source = table.subscriber_files[line.subscriber_file]
                    data = subscriber_bytes(table, source, home)
                    files[subscriber_address(source, data, home)] = data
    return files


def _placed(text, home):
    # A ~/ path takes the template's placeholder, expanded when the home is known.
    placed = f"@HOME@/{text[2:]}" if text.startswith("~/") else text
    return placed if home is None else placed.replace("@HOME@", str(home))


def subscriber_bytes(table, source, home=None):
    subscribers = []
    for entry in source.subscribers:
        name = entry.name
        subscriber = table.subscribers[name]
        result = {"name": name, "role": subscriber.role}
        if subscriber.registry is not None:
            result["registry"] = subscriber.registry
        if subscriber.purpose is not None:
            result["purpose"] = subscriber.purpose
        for key in ("harnesses", "kinds", "tools", "nativeEvents"):
            value = getattr(entry, key)
            if value is not None:
                result[key] = value
        if subscriber.privateFields is not None:
            result["privateFields"] = subscriber.privateFields
        result["argv"] = [_placed(arg, home) for arg in table.selected_argv(entry)]
        result["timeoutMs"] = subscriber.timeoutMs
        subscribers.append(result)
    schema = table.subscriber_schema(source)
    listed = {} if schema == 2 else {"searchPath": [_placed(entry, home) for entry in table.search_path]}
    return _json_file({"schema": schema, **listed, "subscribers": subscribers})


def subscriber_address(source, data, home):
    if isinstance(source, SubscriberFile) and source.path is not None:
        return Path(expand_path(source.path, home)).relative_to(home / ".config/relay").as_posix()
    return f"{source.runtime}-{sha256(data).hexdigest()[:12]}/relay/subscribers.json"


def _extension_pins(table, extension, home):
    """What a tracked wrapper needs to bind one relay release: its node, package and subscriber file."""
    runtime = table.runtimes[extension.runtime]
    return {"node": runtime.argv(home)[0], "package": str(runtime.package_dir(home)),
            "subscribersPath": str(_subscriber_path(table, extension.subscriber_file, home))}


def settings_files(table, home):
    """Every file a home links to: each home's hook settings and each extension's pins."""
    files = {extension.output: _json_file(_extension_pins(table, extension, home))
             for extension in table.extensions.values()}
    for settings in table.homes.values():
        hooks = hooks_table(_wired(table, settings, home))
        if settings.harness == "claude-code":
            path = table.root / settings.path
            try:
                data = splice_claude_hooks(path.read_bytes().decode("utf-8"), hooks).encode("utf-8")
            except ValueError as error:
                raise ValueError(f"{settings.path}: {error}") from error
        else:
            data = _json_file({settings_member(settings.harness): hooks})
        files[settings.path] = data
    return files


def render_live(table: Table, home: Path) -> dict[str, bytes]:
    files = settings_files(table, home)
    for source in table.subscriber_files.values():
        files[source.output] = subscriber_bytes(table, source)
    if COMPOSITION in files:
        raise ValueError(f"{COMPOSITION} is the render's own description, not an output a table can name")
    files[COMPOSITION] = encode(composition(table, home))
    return files


def _target(table, home, *, records):
    """The table a cutover would leave, each binding's target lines as its lines, and the bytes
    of its target subscriber files by address."""
    findings = validate(table, home=home, records=records)
    if findings:
        details = "\n".join(f"{item.where}: {item.code}: {item.message}" for item in findings)
        raise ValueError(details)

    source_names = {
        line.subscriber_file
        for _, _, _, binding in table.bindings() for line in binding.target
        if line.subscriber_file in table.target_files
    }
    if table.reconciliation_next in table.target_files:
        source_names.add(table.reconciliation_next)
    targets = {}
    files = {}
    for name in sorted(source_names):
        source = table.target_files[name]
        data = subscriber_bytes(table, source, home)
        address = subscriber_address(source, data, home)
        if address in files and files[address] != data:
            raise ValueError(f"digest address collision: {address}")
        targets[name] = SubscriberFile(f"~/.config/relay/{address}", address, source.subscribers, source.runtime)
        files[address] = data
    homes = {
        name: replace(settings, bindings=tuple(replace(binding, lines=binding.target) for binding in settings.bindings))
        for name, settings in table.homes.items()
    }
    return replace(table, homes=homes, subscriber_files=table.subscriber_files | targets), files


def next_table(table: Table, home: Path) -> Table:
    """The table as its proposed cutover would leave it."""
    return _target(table, home, records=True)[0]


def candidate_table(table: Table, candidate: Path, home: Path) -> Table:
    """The table as a candidate slice would leave it."""
    return _target(load_candidate(table, candidate), home, records=False)[0]


def _render_target(table, home, *, records):
    effective, files = _target(table, home, records=records)
    live_templates = {source.output: subscriber_bytes(table, source) for source in table.subscriber_files.values()}
    settings = settings_files(effective, home)
    if files.keys() & (live_templates.keys() | settings.keys()):
        raise ValueError("candidate output would replace a tracked output")
    return settings | live_templates | files


def render_next(table: Table, home: Path) -> dict[str, bytes]:
    return _render_target(table, home, records=True)


def render_candidate(table: Table, candidate: Path, home: Path) -> dict[str, bytes]:
    return _render_target(load_candidate(table, candidate), home, records=False)


def check_live(table: Table, home: Path) -> list[Finding]:
    claude_paths = {settings.path for settings in table.homes.values() if settings.harness == "claude-code"}
    findings = []
    for path, expected in render_live(table, home).items():
        try:
            current = (table.root / path).read_bytes()
        except OSError as error:
            findings.append(Finding("settings-read", path, error.strerror))
            continue
        findings.extend(settings_drift(path, current, expected, claude=path in claude_paths))
    return findings


def settings_drift(path: str, current: bytes, expected: bytes, *, claude: bool) -> list[Finding]:
    """Claude settings carry live state beside their hooks, so only the hooks are compared."""
    if not claude:
        return [] if current == expected else [Finding("hook-drift", path, "differs from the route table")]
    missing = object()
    actual_hooks = json.loads(current).get("hooks", {})
    expected_hooks = json.loads(expected)["hooks"]
    if not isinstance(actual_hooks, dict):
        return [Finding("hook-drift", f"{path}:hooks", "must be a JSON object")]
    return [Finding("hook-drift", f"{path}:{event}", "differs from the route table")
            for event in dict.fromkeys((*actual_hooks, *expected_hooks))
            if actual_hooks.get(event, missing) != expected_hooks.get(event, missing)]
