"""Resume a session in its own harness, home and recorded cwd, or refuse."""
import os
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path

import harness_stores
from harness_stores import Session, SourceError


class LaunchError(Exception):
    """The session cannot be resumed where it ran; nothing is launched."""


def load_flags(path: Path) -> dict[str, list[str]]:
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise LaunchError(f"{path}: cannot read launch flags: {error}") from None
    table = data.get("homes")
    if not isinstance(table, dict):
        raise LaunchError(f"{path}: missing [homes.<home>] tables")
    flags = {}
    for home, entry in table.items():
        value = entry.get("flags") if isinstance(entry, dict) else None
        if not (isinstance(value, list) and all(isinstance(flag, str) for flag in value)):
            raise LaunchError(f"{path}: homes.{home}.flags must be a list of strings")
        flags[home] = value
    return flags


def argv(session: Session, flags: list[str]) -> list[str]:
    return harness_stores.by_alias(session.home.harness).resume_argv(session, flags)


def environment(session: Session, base: dict[str, str]) -> dict[str, str]:
    """A work row names its home and keeps the caller's other variables, as the user's own
    work aliases do; a personal row unsets every adapter's variable, since setting
    CLAUDE_CONFIG_DIR=~/.claude would read a different .claude.json than ~/.claude.json."""
    env = dict(base)
    if session.home.kind == "work":
        variable = harness_stores.by_alias(session.home.harness).home_variable
        if variable is None:
            raise LaunchError(f"{session.home.harness} has no work home variable; cannot launch {session.home.name}")
        env[variable] = str(session.home.path)
    else:
        for adapter in harness_stores.ADAPTERS:
            if adapter.home_variable is not None:
                env.pop(adapter.home_variable, None)
    return env


def managed_argv(command: list[str], env: Mapping[str, str]) -> list[str]:
    setting = env.get("HOSTKIT_AGENT_SESSIONS", "")
    if setting in ("", "0"):
        return command
    if setting == "1":
        return ["host-budget", "session", "--", *command]
    raise LaunchError("HOSTKIT_AGENT_SESSIONS must be 0 or 1")


def check_records_route(cwd: str, tool: str, flags: list[str], env: Mapping[str, str]) -> None:
    config = Path(env.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path(env.get("HOME", str(Path.home()))) / ".config"
    route = config / "tasks/records-route"
    if not any(os.path.lexists(route.with_suffix(suffix)) for suffix in (".enrolled", ".toml")):
        return
    try:
        result = subprocess.run(
            ["ops-policy", "route-resume", cwd, tool, *flags],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LaunchError(f"cannot check the records route: {error}") from None
    if result.returncode:
        raise LaunchError(f"records routing refused the resume in {cwd}")


def launch(session: Session, flags_by_home: dict[str, list[str]], config: Path) -> None:
    """Replace this process with the harness; rechecks cwd and transcript just before."""
    if session.home.name not in flags_by_home:
        raise LaunchError(f"{config}: no [homes.{session.home.name}] flags; add them to launch this home")
    if session.cwd is None:
        raise LaunchError(f"{session.home.harness} session {session.id} has no workspace; not launching")
    if not os.path.isdir(session.cwd):
        raise LaunchError(f"cwd missing: {session.cwd}; not launching elsewhere")
    if not session.transcript.is_file():
        raise LaunchError(f"transcript gone: {session.transcript}")
    adapter = harness_stores.by_alias(session.home.harness)
    flags = flags_by_home[session.home.name]
    env = environment(session, dict(os.environ))
    candidate = adapter.resume_argv(session, flags)
    check_records_route(session.cwd, Path(candidate[0]).name, candidate[1:], env)
    try:
        if adapter.prepare_resume is None:
            command = adapter.resume_argv(session, flags)
        else:
            command, env = adapter.prepare_resume(session, flags, env)
    except SourceError as error:
        raise LaunchError(str(error)) from error
    command = managed_argv(command, env)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.chdir(session.cwd)
        os.execvpe(command[0], command, env)
    except OSError as error:
        raise LaunchError(f"cannot run {command[0]} in {session.cwd}: {error}") from None
