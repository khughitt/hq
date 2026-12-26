"""Describe what each home's hook lines run, in a form a later table reader can still read.

A render writes the description beside the settings it renders. A baseline is then read from
an operator commit without loading that commit's route table, whose syntax this code may no
longer accept.
"""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import subprocess

from .table import AGY_MATCHED_EVENTS

__all__ = ["COMPOSITION", "Binding", "Composition", "Home", "Line", "Recorded", "Relay", "Subscriber",
           "composition_at", "decode", "encode", "hooks_table", "recorded", "settings_member"]

# Where a render writes the description, relative to the operator tree.
COMPOSITION = "harnesses/composition.json"
_SCHEMA = 1


@dataclass(frozen=True)
class Subscriber:
    name: str
    policy: str
    role: str
    purpose: str | None = None
    tools: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Relay:
    """The relay a line runs: its runtime, its subscriber file and the subscribers the line selects."""
    runtime: str
    commit: str
    event: str  # the route key relay is given: the line's own when it names one
    configDigest: str
    address: str  # the subscriber file, relative to the home's relay configuration directory
    outerMs: int
    subscribers: tuple[Subscriber, ...]  # in file order


@dataclass(frozen=True)
class Line:
    policies: tuple[str, ...]
    command: str
    timeout: int | None = None
    relay: Relay | None = None


@dataclass(frozen=True)
class Binding:
    event: str
    matcher: str | None
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Home:
    harness: str
    settings: str  # the home's settings file, relative to the operator tree
    bindings: tuple[Binding, ...]


@dataclass(frozen=True)
class Composition:
    homes: dict[str, Home]


@dataclass(frozen=True)
class Recorded:
    """A file as one commit holds it."""
    commit: str
    blob: str
    data: bytes


def encode(composition: Composition) -> bytes:
    document = {"schema": _SCHEMA, "homes": {name: asdict(home) for name, home in composition.homes.items()}}
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _subscriber(tools=None, **fields):
    return Subscriber(tools=None if tools is None else tuple(tools), **fields)


def _relay(subscribers, **fields):
    return Relay(subscribers=tuple(_subscriber(**subscriber) for subscriber in subscribers), **fields)


def _line(policies, relay=None, **fields):
    return Line(tuple(policies), relay=None if relay is None else _relay(**relay), **fields)


def _binding(lines, **fields):
    return Binding(lines=tuple(_line(**line) for line in lines), **fields)


def _home(bindings, **fields):
    return Home(bindings=tuple(_binding(**binding) for binding in bindings), **fields)


def decode(data: bytes) -> Composition:
    """Read a schema 1 description. Another schema, or a field this code does not know, is refused."""
    try:
        document = json.loads(data)
        if not isinstance(document, dict) or document.keys() != {"schema", "homes"} or document["schema"] != _SCHEMA:
            raise ValueError(f"expected a schema {_SCHEMA} composition")
        return Composition({name: _home(**home) for name, home in document["homes"].items()})
    except (AttributeError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(f"unreadable composition: {error}") from error


def settings_member(harness: str) -> str:
    """The member of a harness's settings file that holds its hook table."""
    return "hq" if harness == "agy" else "hooks"


def hooks_table(home: Home) -> dict:
    """The hook table a home's harness reads for these bindings."""
    agy = home.harness == "agy"
    events: dict = {"enabled": True} if agy else {}
    for binding in home.bindings:
        hooks = [{"type": "command", "command": line.command} | ({} if line.timeout is None else {"timeout": line.timeout})
                 for line in binding.lines]
        groups = events.setdefault(binding.event, [])
        if agy and binding.event not in AGY_MATCHED_EVENTS:
            groups.extend(hooks)
        else:
            groups.append(({} if binding.matcher is None else {"matcher": binding.matcher}) | {"hooks": hooks})
    return events


def _git(repository, *args):
    # No inherited variable can point git at another repository or at the host's configuration.
    env = {"PATH": os.defpath, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(repository), *args],
                          env=env, capture_output=True)


def recorded(repository: Path, commit: str, path: str) -> Recorded:
    """A tracked file as `commit` holds it. `repository` is the top level of its own Git repository:
    a directory inside another one would be read from the repository around it."""
    top = _git(repository, "rev-parse", "--show-toplevel")
    if top.returncode or Path(top.stdout.decode().strip()) != Path(repository).resolve():
        raise ValueError(f"{repository} is not the top level of a Git repository")
    resolved = _git(repository, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}")
    if resolved.returncode:
        raise ValueError(f"{repository} has no commit {commit}")
    full = resolved.stdout.decode().strip()
    blob = _git(repository, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{full}:{path}")
    if blob.returncode:
        raise ValueError(f"commit {full} has no {path}")
    identity = blob.stdout.decode().strip()
    data = _git(repository, "cat-file", "blob", identity)
    if data.returncode:
        raise ValueError(f"{path} at commit {full} is not a file")
    return Recorded(full, identity, data.stdout)


def composition_at(repository: Path, commit: str) -> Composition:
    """The description one operator commit carries. A commit made before renders wrote one has
    none, and is refused: nothing else says what it wired."""
    return decode(recorded(repository, commit, COMPOSITION).data)
