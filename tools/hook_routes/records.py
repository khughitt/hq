"""hq's own build entries, kept beside the record copied from relay, and the one record both make.

`<harness>.json` is relay's: contract blocks, and release entries that hold failure and cleanup
for a relay commit and name no composition. `<harness>.build.json` is hq's: a build entry in
relay's schema for each composition hq qualified, with where it came from.
"""
import json
from pathlib import Path
import re

__all__ = ["RECORDS", "compose_record", "copied_record", "release_checks", "unsatisfied", "write_entry"]

RECORDS = "harnesses/qualification"  # in the operator tree

_COMMIT = re.compile(r"[0-9a-f]{40}")
_TASK = re.compile(r"[a-z][a-z0-9]*-[0-9a-f]{6}")
# An entry moved from relay's record names the relay commit it was copied from; one hq measured
# names its task and the relay commit the tools ran from.
_SOURCES = ({"relay": _COMMIT}, {"task": _TASK, "tools": _COMMIT})
_KEY = ("relayCommit", "configDigest", "platform")


def _read(directory: Path, name: str) -> dict:
    path = directory / name
    if not path.is_file():
        raise ValueError(f"no {name} in the qualification directory")
    if not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError(f"record outside qualification directory: {name}")
    try:
        document = json.loads(path.read_text())
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from error
    if not isinstance(document, dict):
        raise ValueError(f"{name}: expected a JSON object")
    return document


def copied_record(directory: Path, harness: str) -> dict:
    """The record copied from relay, unchanged. relay judges its schema; hq needs its build list."""
    record = _read(directory, f"{harness}.json")
    if not isinstance(record.get("build"), list):
        raise ValueError(f"{harness}.json: expected relay's record, with a build list")
    for index, entry in enumerate(record["build"]):
        _check_key(entry, f"{harness}.json: build[{index}]")
    return record


def _check_source(source, where):
    if not isinstance(source, dict) or not any(
            source.keys() == shape.keys() and all(isinstance(source[key], str) and pattern.fullmatch(source[key])
                                                  for key, pattern in shape.items()) for shape in _SOURCES):
        raise ValueError(f"{where}: source must be {{relay: commit}} or {{task: id, tools: commit}}, "
                         f"with full commits, not {source!r}")


def _check_key(entry, where):
    # relay's release entries have a null configDigest: they name no composition.
    if not (isinstance(entry, dict) and entry.keys() >= set(_KEY)
            and all(isinstance(entry[key], str) or key == "configDigest" and entry[key] is None for key in _KEY)):
        raise ValueError(f"{where}: a build entry needs {', '.join(_KEY)}")


def _check_entry(entry, where):
    _check_key(entry, where)
    if entry["configDigest"] is None:
        raise ValueError(f"{where}: the entry names no composition; relay keeps those")


def _own(directory, harness):
    name = f"{harness}.build.json"
    document = _read(directory, name)
    if document.get("schema") != 1:
        raise ValueError(f"{name}: expected schema 1")
    if document.get("harness") != harness:
        raise ValueError(f"{name}: expected harness {harness}")
    if not isinstance(document.get("entries"), list):
        raise ValueError(f"{name}: entries must be a list")
    for index, held in enumerate(document["entries"]):
        where = f"{name}: entries[{index}]"
        if not isinstance(held, dict) or held.keys() != {"source", "entry"}:
            raise ValueError(f"{where} needs exactly source and entry")
        _check_source(held["source"], where)
        _check_entry(held["entry"], where)
    return document


def _join(own, copied, harness):
    """hq's entries, then relay's that name a composition; the same result twice is used once."""
    held = {}
    for entry in (*(row["entry"] for row in own["entries"]),
                  *(entry for entry in copied["build"] if entry["configDigest"] is not None)):
        key = tuple(entry[name] for name in _KEY)
        if held.setdefault(key, entry) != entry:
            raise ValueError(f"{harness}: two differing build entries for relay {key[0]}, composition {key[1]} "
                             f"on {key[2]}, in {harness}.build.json or relay's {harness}.json")
    return list(held.values())


def compose_record(directory: Path, harness: str) -> str:
    """The record admission reads: relay's, with the build entries of both files."""
    copied = copied_record(directory, harness)
    return json.dumps(dict(copied, build=_join(_own(directory, harness), copied, harness)))


def release_checks(record: dict, commit: str, platform: str, event: str, role: str) -> dict | None:
    """What relay recorded for a route when it released `commit`: {"failure": …, "cleanup": …}, whatever
    their status (`unsatisfied` judges them), or None when it has no release entry for the route."""
    found = [{check: route[check] for check in ("failure", "cleanup")}
             for entry in record["build"]
             if (entry["relayCommit"], entry["configDigest"], entry["platform"]) == (commit, None, platform)
             for route in entry["routes"] if (route["event"], route["role"]) == (event, role)]
    if any(checks != found[0] for checks in found):
        raise ValueError(f"relay's record holds differing release entries for {event}:{role} at {commit}")
    return found[0] if found else None


def unsatisfied(checks: dict, role: str) -> list[str]:
    """The release checks that did not pass. A registry route starts no subscriber, so it has no
    cleanup to prove."""
    return [name for name, check in checks.items() if check["status"] != "passed"
            and not (name == "cleanup" and role == "registry" and check["status"] == "not-applicable")]


def write_entry(directory: Path, harness: str, source: dict, entry: dict) -> None:
    """Add one entry to hq's file, unless it is there already. What admission could not read
    afterwards is refused before the file changes."""
    document = _own(directory, harness)
    _check_source(source, "new entry")
    _check_entry(entry, "new entry")
    changed = dict(document, entries=[*document["entries"], {"source": source, "entry": entry}])
    _join(changed, copied_record(directory, harness), harness)
    if all(held["entry"] != entry for held in document["entries"]):
        (directory / f"{harness}.build.json").write_text(json.dumps(changed, indent=2) + "\n")
