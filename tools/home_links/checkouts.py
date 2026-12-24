"""Where projects' code is on this host, asked of `tasks resolve`.

The answer also covers a project whose records are on another host, which this host's registry
does not list. Row meanings: tasks docs/project-operations.md, "Resolving a prefix to its
checkout".
"""
import json
from pathlib import Path
import subprocess

__all__ = ["CheckoutError", "project_checkouts"]


class CheckoutError(Exception):
    """A project's checkout is not known here, or the lookup itself failed."""


def project_checkouts(prefixes):
    """Each prefix's code checkout, from one lookup. The path need not exist: a caller reports a
    missing target itself. An unregistered or broken project is an error naming its prefix."""
    prefixes = list(prefixes)
    try:
        done = subprocess.run(["tasks", "resolve", "--json", "--", *prefixes], text=True,
                              capture_output=True)
    except OSError as error:
        raise CheckoutError(f"cannot run `tasks resolve`: {error}") from error
    if done.returncode:
        raise CheckoutError(f"`tasks resolve` failed: {done.stderr.strip()}")
    try:
        rows = {row["input"]: row for row in json.loads(done.stdout)["results"]}
        return {prefix: _checkout(prefix, rows[prefix]) for prefix in prefixes}
    except (ValueError, KeyError, TypeError) as error:
        raise CheckoutError(f"cannot read `tasks resolve` output: {error!r}") from error


def _checkout(prefix, row):
    if row["kind"] != "prefix":
        raise CheckoutError(f"{prefix}: not a project prefix")
    status = row["status"]
    if "checkout" in row or row.get("missing"):
        path = Path(row["checkout"] if "checkout" in row else row["root"])
        if not path.is_absolute():
            raise CheckoutError(f"{prefix}: checkout {str(path)!r} is not an absolute path")
        return path
    if status == "unregistered":
        raise CheckoutError(f"{prefix}: project is not registered; register its checkout with tasks init")
    reason = row.get("entry_error", "`tasks resolve` gave no checkout for it; update tasks on this host")
    raise CheckoutError(f"{prefix}: {reason}")
