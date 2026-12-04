"""Capture and recover version-only sources under the archive lock."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import file_digest, sha256
import json
import os
import sqlite3
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from . import capture
from .config import SnapshotInput, SnapshotSource
from .manifest import Manifest, Version, utc_now

__all__ = ["capture_source"]

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _key(path: Path) -> str:
    return f"stores/{sha256(os.fsencode(path)).hexdigest()}.db"


def _require_identity(item: SnapshotInput) -> None:
    try:
        fd = capture.open_nofollow(item.path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
        finally:
            os.close(fd)
    except FileNotFoundError as error:
        raise OSError(f"snapshot source disappeared: {item.path}") from error
    if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != item.identity:
        raise OSError(f"snapshot source changed: {item.path}")


@contextmanager
def _archive_parent(root: Path, location: str):
    parts = Path(location).parts
    if not parts or parts[0] != "versions" or ".." in parts:
        raise OSError(f"invalid immutable archive location: {location}")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = capture.open_nofollow(root, flags)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(part, dir_fd=fd)
                os.fsync(fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    finally:
        os.close(fd)


def _publish(root: Path, stage: Path, location: str, expected: str) -> tuple[bool, os.stat_result]:
    with _archive_parent(root, location) as (parent_fd, leaf):
        try:
            os.link(stage, leaf, dst_dir_fd=parent_fd)
        except FileExistsError:
            copied = False
        else:
            copied = True
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or file_digest(handle, "sha256").hexdigest() != expected:
                raise OSError(f"immutable artifact has other bytes: {location}")
        os.fsync(parent_fd)
    return copied, info


def _captured_at(previous: Version | None) -> str:
    now = utc_now()
    if previous is not None and now <= previous.captured_at:
        when = datetime.strptime(previous.captured_at, TIME_FORMAT) + timedelta(microseconds=1)
        return when.strftime(TIME_FORMAT)
    return now


def _save(root: Path, manifest: Manifest, name: str, relpath: str, stage: Path) -> str:
    previous = manifest.latest(name, relpath)
    with os.fdopen(capture.open_nofollow(stage, os.O_RDONLY | os.O_NONBLOCK), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"expected a regular staged snapshot: {stage}")
        digest = file_digest(handle, "sha256").hexdigest()
        same = previous is not None and previous.sha256 == digest
        if same:
            os.utime(handle.fileno(), ns=(previous.mtime_ns, previous.mtime_ns))
        os.fchmod(handle.fileno(), 0o600)
        os.fsync(handle.fileno())
    if same:
        repaired, _ = _publish(root, stage, previous.location, digest)
        return "repaired" if repaired else "unchanged"

    previous_location = previous.location if previous else ""
    token = sha256((previous_location + "\0" + digest).encode("utf-8")).hexdigest()
    location = capture.version_location(name, relpath, token)
    _, info = _publish(root, stage, location, digest)
    manifest.put(Version(name, relpath, location, info.st_size, info.st_mtime_ns, digest, _captured_at(previous)))
    return "copied"


def _recorded(root: Path, version: Version, current: bytes | None) -> dict:
    path = capture.archived_file(root, version)
    try:
        with os.fdopen(capture.open_nofollow(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise OSError(f"expected a regular archive registry mapping: {path}")
            body = handle.read()
    except FileNotFoundError:
        if current is None or sha256(current).hexdigest() != version.sha256:
            raise OSError(f"archived registry mapping is missing: {path}") from None
        body = current
    if sha256(body).hexdigest() != version.sha256:
        raise OSError(f"archived registry mapping has other bytes: {path}")
    try:
        record = json.loads(body)
        stores = record["stores"]
        if record["schema"] != 1 or not isinstance(stores, dict):
            raise ValueError("invalid mapping schema")
        return stores
    except (ValueError, KeyError, TypeError) as error:
        raise OSError(f"invalid archived registry mapping: {path}") from error


def _mapping(root: Path, manifest: Manifest, source: SnapshotSource, inputs: tuple[SnapshotInput, ...],
             captured: set[str]) -> tuple[dict[str, SnapshotInput], bytes, dict[tuple[str, str], str]]:
    current = {}
    for item in inputs:
        key = _key(item.path)
        if key in current and current[key].path != item.path:
            raise OSError(f"snapshot path key collision: {key}")
        current[key] = item
    records = {key: {
        "database": str(item.path),
        "registrations": [{"workspace": str(row.workspace), "data_dir": str(row.data_dir),
                           "links": row.links, "missing": row.missing} for row in item.registrations],
    } for key, item in current.items()}
    body = (json.dumps({"schema": 1, "stores": records}, sort_keys=True) + "\n").encode("utf-8")
    known = {key: str(item.path) for key, item in current.items()}
    unresolved = {(str(row.workspace), str(row.data_dir)): (dict(row.links), row.missing)
                  for item in current.values() if item.identity is None
                  for row in item.registrations if row.missing is not None}
    previous_registrations = {}
    for index, version in enumerate(manifest.rows(source.name, source.mapping_name)):
        records = _recorded(root, version, body if index == 0 else None)
        previous = {}
        try:
            for key, record in records.items():
                path = record["database"]
                if known.setdefault(key, path) != path:
                    raise OSError(f"snapshot path key collision with archive: {key}")
                for registration in record["registrations"]:
                    alias = registration["workspace"], registration["data_dir"]
                    previous[alias] = key, dict(registration["links"]), registration["missing"]
            for alias, (links, missing) in tuple(unresolved.items()):
                prior = previous.get(alias)
                if prior is None:
                    del unresolved[alias]
                    continue
                key, old_links, old_missing = prior
                retargeted = any(old_links.get(link) != target for link, target in links.items())
                lost_link = next((link for link in old_links if link not in links), None)
                replaced = lost_link is not None and not Path(lost_link).is_relative_to(missing)
                if retargeted or replaced:
                    del unresolved[alias]
                elif key in captured:
                    previous_registrations[alias] = key
                    del unresolved[alias]
                elif old_missing is None:
                    del unresolved[alias]
                else:
                    unresolved[alias] = old_links, old_missing
        except (KeyError, TypeError) as error:
            raise OSError(f"invalid archived registry mapping: {version.location}") from error
    return current, body, previous_registrations


def _unavailable(current: dict[str, SnapshotInput], captured: set[str],
                 previous_registrations: dict[tuple[str, str], str]) -> dict[str, set[str]]:
    present = {key for key, item in current.items() if item.identity is not None}
    missing = {}
    for key, item in current.items():
        if item.identity is not None:
            continue
        known = {previous_registrations.get((str(row.workspace), str(row.data_dir)))
                 for row in item.registrations}
        missing[key] = ((known | {key}) & captured) - present
    return missing


def capture_source(root: Path, manifest: Manifest, source: SnapshotSource) -> dict:
    """Capture the registry mapping before any stores, then publish each database independently."""
    report = dict.fromkeys(capture.COUNTS, 0)
    stores = {}
    report.update(registry="failed", stores=stores, withdrawn=[])
    errors = []
    name = source.name
    mapping = source.mapping_name
    try:
        inputs = source.discover()
        if inputs is None:
            if not manifest.has_source(name):
                return {"skipped": "registry absent, never captured"}
            report["registry"] = "unavailable"
            raise OSError("previously captured registry is unavailable")
        root = root.resolve()
        if any(root.is_relative_to(item.path.parent) for item in inputs):
            raise OSError("archive root is inside a native store directory")
        captured = manifest.logical_paths(name) - {mapping}
        current, body, previous_registrations = _mapping(root, manifest, source, inputs, captured)
        missing = _unavailable(current, captured, previous_registrations)
        unavailable = set().union(*missing.values())
        report["withdrawn"] = sorted(captured - current.keys() - unavailable)
        with TemporaryDirectory(prefix="snapshot-", dir=root) as directory:
            stage = Path(directory) / "snapshot"
            stage.write_bytes(body)
            action = _save(root, manifest, name, mapping, stage)
            report["registry"] = action
            report["scanned"] += 1
            report[action] += 1
            stage.unlink()
            for relpath, item in current.items():
                if item.identity is None:
                    if not missing[relpath]:
                        stores[relpath] = "absent"
                    for prior in sorted(missing[relpath]):
                        if prior not in stores:
                            stores[prior] = "unavailable"
                            errors.append(f"{prior}: previously captured database is unavailable")
                    continue
                report["scanned"] += 1
                try:
                    _require_identity(item)
                    source.stage(item, stage)
                    _require_identity(item)
                    action = _save(root, manifest, name, relpath, stage)
                    stores[relpath] = action
                    report[action] += 1
                except (OSError, sqlite3.Error) as error:
                    stores[relpath] = "failed"
                    errors.append(f"{relpath}: {error}")
                finally:
                    stage.unlink(missing_ok=True)
    except (OSError, sqlite3.Error) as error:
        errors.append(f"{mapping}: {error}")
    if errors:
        report.update(failed=len(errors), errors=errors)
    return report
