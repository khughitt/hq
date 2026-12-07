"""Relocate native session stores with a preflight and restorable backups."""

import datetime as dt
import json
from pathlib import Path
import shutil
import sqlite3
import sys

from harness_stores import SourceError

from . import _run

__all__ = ["RemapError", "execute"]

RemapError = _run.RemapError


def _plans(mapping, home, declarations, mode):
    for name, declared in declarations.items():
        root = Path(declared["path"])
        stores = {kind: Path(path) for kind, path in declared["stores"].items()}
        harness = declared["harness"]
        if harness == "claude-code":
            paths = {
                "claude_projects": stores["live"],
                "claude_history": root / "history.jsonl",
                "claude_json": (home if name == "claude" else root) / ".claude.json",
            }
        elif harness == "codex":
            paths = {
                "codex_sessions": stores["live"],
                "codex_archived": stores["archived"],
                "codex_db": root / "state_5.sqlite",
            }
        elif harness == "pi":
            paths = {"pi_sessions": stores["live"]}
        elif harness == "agy":
            paths = {"agy_db": root / "conversation_summaries.db"}
        else:
            raise RemapError(f"{name}: unknown harness {harness!r}")
        yield _run.Run(mapping, home, mode, paths=paths, name=name)
    # OpenCode's existing per-user database is not a declared transcript-file home.
    yield _run.Run(mapping, home, mode, paths={"opencode_db": _run.stores(home)["opencode_db"]},
                   name="opencode")


def _path_checks(plans):
    seen = {}
    for plan in plans:
        if Path(plan.name).name != plan.name or plan.name in (".", ".."):
            raise RemapError(f"invalid home name {plan.name!r}")
        for path in plan.stores.values():
            real = path.resolve()
            if real in seen:
                raise RemapError(f"{plan.name} and {seen[real]} share the store {path}")
            seen[real] = plan.name


def _report(plans, backup=None):
    width = shutil.get_terminal_size((100, 0)).columns
    for plan in plans:
        # One report lists every declaration, including homes without a store on this host.
        rows = plan.rows
        if not rows:
            plan.count("no session records")
        plan.rows = {f"{plan.name} / {store}": counts for store, counts in rows.items()}
        plan.backup = None  # print only the invocation's backup root
        print(_run.report(plan, width=width))
    if backup is not None:
        print(f"backup: {backup}")


def _apply(plans):
    # Complete every dry pass before any store changes.
    pending = []
    for plan in plans:
        _run.apply(plan)
        if plan.rows.get("agy workspaces", {}).get("residual"):
            raise RemapError("agy has matching workspace references; resolve those before applying")
        if any(row["residual"] for row in plan.rows.values()):
            pending.append(plan)
    if not pending:
        _report(plans)
        return 0

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = plans[0].mapping.backup_dir / stamp
    backup.mkdir(parents=True, mode=0o700)
    completed = []
    try:
        for plan in pending:
            plan.mode = "apply"
            plan.rows.clear()
            plan.backup_target = backup / plan.name
            _run.apply(plan, preflight=False)
            if plan.backup is not None:
                completed.append(plan.name)
        identity = {
            "home": str(plans[0].home),
            "pairs": plans[0].mapping.pairs(),
            "stores": {plan.name: {key: str(path) for key, path in plan.stores.items()}
                       for plan in pending if plan.name in completed},
            "order": completed,
        }
        (backup / "batch.json").write_text(json.dumps(identity, indent=2) + "\n")
    except BaseException:
        print(f"hq remap: partial backup: {backup}", file=sys.stderr)
        raise
    _report(plans, backup)
    return int(any(row["residual"] for plan in pending for row in plan.rows.values()))


def _identity_check(plan, identity, *, flat=False):
    home_matches = (Path(identity["home"]).resolve() == plan.home.resolve() if flat
                    else identity["home"] == str(plan.home))
    if not home_matches or identity["pairs"] != [list(pair) for pair in plan.mapping.pairs()]:
        raise RemapError("backup was made for a different home or mapping")


def _restore(plans, backup):
    manifest = backup / "batch.json"
    if manifest.is_file():
        identity = json.loads(manifest.read_text())
        _identity_check(plans[0], identity)
        by_name = {plan.name: plan for plan in plans}
        jobs = []
        for name in reversed(identity["order"]):
            plan = by_name[name]
            if {key: str(path) for key, path in plan.stores.items()} != identity["stores"][name]:
                raise RemapError(f"{name}: declared store paths differ from the backup")
            path = backup / name
            jobs.append((plan, path, _run.check_restore(path)))
        for plan, path, records in jobs:
            _run.restore(plan, path, checked=records)
    else:
        # Existing Ops backups were flat and contained only the original store paths.
        plan = _run.Run(plans[0].mapping, plans[0].home, "apply")
        identity = json.loads((backup / "run.json").read_text())
        if "batch_member" in identity:
            raise RemapError("pass the completed batch backup directory, not an individual member")
        _identity_check(plan, identity, flat=True)
        _run.restore(plan, backup)
    print(f"restored {backup}")


def execute(mapping_path, home, declarations, mode, backup=None):
    try:
        mapping = _run.Mapping(mapping_path)
        if mode != "restore":
            mapping.check_batch()
        plans = list(_plans(mapping, home, declarations, "dry"))
        _path_checks(plans)
        if mode in ("apply", "restore"):
            _run.guard()
        if mode == "restore":
            _restore(plans, backup)
        elif mode == "apply":
            return _apply(plans)
        elif mode == "verify":
            for plan in plans:
                try:
                    _run.verify(plan)
                except RemapError as error:
                    raise RemapError(f"{plan.name}: {error}") from None
            _report(plans)
            print("verify: ok")
        else:
            for plan in plans:
                _run.apply(plan)
            _report(plans)
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, SourceError) as error:
        raise RemapError(str(error)) from None
