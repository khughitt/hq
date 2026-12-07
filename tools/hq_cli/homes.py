"""Publish the declared harness homes and transcript store paths."""

import json
from pathlib import Path
import tomllib

from harness_evidence.homes import SLUG

__all__ = ["RegistryError", "add_parser", "load", "run"]

REGISTRY = Path(__file__).resolve().parents[2] / "homes.toml"


class RegistryError(ValueError):
    pass


def add_parser(commands) -> None:
    parser = commands.add_parser("homes", help="list declared harness homes and transcript stores")
    parser.add_argument("--json", action="store_true", required=True, help="emit the registry as JSON")


def _relative_path(value: object, field: str) -> Path:
    if isinstance(value, str) and "\0" not in value:
        path = Path(value)
        if path.parts and not path.is_absolute() and ".." not in path.parts:
            return path
    raise RegistryError(f"{field} must be a nonempty relative path within its parent")


def _load(path: Path, user_home: Path) -> dict:
    with path.open("rb") as handle:
        declaration = tomllib.load(handle)
    schema = declaration.get("schema")
    if type(schema) is not int or schema != 1:
        raise RegistryError(f"expected schema 1, got {schema!r}")
    entries = declaration.get("homes")
    if not isinstance(entries, dict) or not entries:
        raise RegistryError("expected a nonempty homes table")

    homes = {}
    for name, entry in entries.items():
        field = f"homes.{name}"
        if not name or not isinstance(entry, dict) or set(entry) != {"harness", "profile", "path", "stores"}:
            raise RegistryError(f"{field} must declare harness, profile, path and stores")
        harness, profile = entry["harness"], entry["profile"]
        if harness not in SLUG.values():
            raise RegistryError(f"{field}.harness must be a canonical harness slug")
        if profile not in ("personal", "work"):
            raise RegistryError(f"{field}.profile must be personal or work")
        root = user_home / _relative_path(entry["path"], f"{field}.path")
        stores = entry["stores"]
        kinds = ("live", "archived") if harness == "codex" else ("live",)
        if not isinstance(stores, dict) or set(stores) != set(kinds):
            raise RegistryError(f"{field}.stores must declare {', '.join(kinds)} for {harness}")
        homes[name] = {
            "harness": harness,
            "profile": profile,
            "path": str(root),
            "stores": {kind: str(root / _relative_path(store, f"{field}.stores.{kind}"))
                       for kind, store in stores.items()},
        }
    return {"schema": schema, "homes": homes}


def load(user_home: Path) -> dict:
    try:
        return _load(REGISTRY, user_home.absolute())
    except (OSError, ValueError) as error:
        raise RegistryError(f"{REGISTRY}: {error}") from error


def run(user_home: Path) -> int:
    print(json.dumps(load(user_home)))
    return 0
