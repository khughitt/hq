"""The operator directory: a checkout's untracked local/ tree and its render record.

local/ mirrors hq's layout (local/harnesses/hook-routes.toml renders into local/harnesses/...).
local/render.toml records the home and the launch path (the checkout installed hook commands
run from, which @HQ@ expands to) that the operator's outputs were rendered with.
"""
from dataclasses import dataclass
import json
from pathlib import Path
import tomllib

__all__ = ["MissingOperator", "Render", "check_render_home", "operator_dir", "read_checks", "read_render",
           "table_path", "write_render"]

RECORD = "render.toml"
# local/checks.toml turns on checks that need more than hq: each key is off unless set to true.
CHECKS = {"codex_instructions": "the Codex developer-instructions check, which reads lore through the tasks registry"}


class MissingOperator(Exception):
    """The operator directory or a value only it can supply is missing; just setup creates it."""


@dataclass(frozen=True)
class Render:
    home: Path
    launch: Path


def operator_dir(checkout: Path) -> Path:
    return checkout / "local"


def table_path(checkout: Path) -> Path:
    return operator_dir(checkout) / "harnesses/hook-routes.toml"


def read_render(root: Path) -> Render | None:
    path = root / RECORD
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if set(data) != {"home", "launch"}:
        raise ValueError(f"{path}: expected exactly the keys home and launch")
    for key in ("home", "launch"):
        if not isinstance(data[key], str) or not Path(data[key]).is_absolute():
            raise ValueError(f"{path}: {key} must be an absolute path")
    return Render(Path(data["home"]), Path(data["launch"]))


def write_render(root: Path, render: Render) -> None:
    # JSON string escapes are valid TOML basic-string escapes.
    text = f"home = {json.dumps(str(render.home))}\nlaunch = {json.dumps(str(render.launch))}\n"
    path = root / RECORD
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")


def check_render_home(render: Render, home: Path) -> None:
    if render.home != home:
        raise ValueError(f"{RECORD} records home {render.home}, but this render is for {home}; "
                         f"render for {render.home}, or re-run just setup as that home's user")


def read_checks(root: Path) -> dict[str, bool]:
    path = root / "checks.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    unknown = data.keys() - CHECKS.keys()
    if unknown:
        raise ValueError(f"{path}: unknown checks {', '.join(sorted(unknown))}")
    if not all(isinstance(value, bool) for value in data.values()):
        raise ValueError(f"{path}: each check is true or false")
    return {name: data.get(name, False) for name in CHECKS}
