"""Compare a route table's render with what a host has live, writing nothing.

Settings and extension wrappers are compared with the file each home link resolves to now;
subscriber files with the expanded bytes and digest addresses the deployment writes under ~/.config/relay.
"""
from pathlib import Path

from .deploy import live_files
from .render import settings_drift, settings_files
from .table import EXTENSION_WRAPPERS, Finding

__all__ = ["expected_payloads", "verify_live"]


def expected_payloads(table, home: Path) -> dict[str, bytes]:
    """The subscriber payloads by relay address, as deploy writes them."""
    return live_files(table, home)


def verify_live(table, home: Path, links: dict[str, Path]) -> list[Finding]:
    """links maps each settings output (relative to the table's root) and each extension's wrapper
    (relative to its source tree) to the home link serving it."""
    claude = {settings.path for settings in table.homes.values() if settings.harness == "claude-code"}
    wrappers = {EXTENSION_WRAPPERS[name]: (table.source / EXTENSION_WRAPPERS[name]).read_bytes()
                for name in table.extensions}
    findings = []
    for output, expected in (settings_files(table, home) | wrappers).items():
        link = links.get(output)
        if link is None:
            findings.append(Finding("unlinked", output, "no home link declares this file"))
            continue
        try:
            current = link.read_bytes()
        except OSError as error:
            findings.append(Finding("settings-read", output, f"{link}: {error.strerror or error}"))
            continue
        if output in wrappers:
            if current != expected:
                findings.append(Finding("wrapper-drift", output, f"{link} is not this wrapper"))
            continue
        findings.extend(settings_drift(output, current, expected, claude=output in claude))
    relay = home / ".config/relay"
    for address, data in expected_payloads(table, home).items():
        try:
            current = (relay / address).read_bytes()
        except OSError as error:
            findings.append(Finding("subscriber-read", address, str(error.strerror or error)))
            continue
        if current != data:
            findings.append(Finding("subscriber-drift", address, "differs from the deployed payload"))
    return findings
