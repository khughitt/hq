"""The home-link manifest: links.toml plus an optional local/links.toml overlay, read into entries.

tools/harness-links converges the entries; tools/hook_routes reads them to find the home
link serving each rendered settings file. Contract: docs/home-links.md.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import tomllib

from home_links.checkouts import CheckoutError, project_checkouts

__all__ = ["OVERLAY", "Entry", "ManifestError", "expand", "is_real_dir", "load", "merge_overlay"]


class ManifestError(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    link: Path
    target: Path
    home: Path | None      # None for a required link
    kind: str = "link"     # link, directory, or retired
    adopt: bool = False
    anchors: tuple[Path, ...] = ()


def expand(path):
    return Path(os.path.expanduser(path))


OVERLAY = Path("local/links.toml")


def merge_overlay(base, extra, base_name, extra_name):
    """Add the overlay's keys to the base manifest; a key both declare is an error naming both files."""
    def clash(what):
        return ManifestError(f"{what}: declared in both {base_name} and {extra_name}")

    merged = {key: dict(value) if isinstance(value, dict) else value for key, value in base.items()}
    for section in ("directories", "required", "retired"):
        values = merged.setdefault(section, {})
        for link, rel in extra.get(section, {}).items():
            if link in values:
                raise clash(link)
            values[link] = rel
    groups = merged.setdefault("harness", {})
    for name, table in extra.get("harness", {}).items():
        if name not in groups:
            groups[name] = table
            continue
        if table.keys() - {"links"}:
            raise clash(f"harness.{name}: {', '.join(sorted(table.keys() - {'links'}))}")
        links = dict(groups[name].get("links", {}))
        for link, rel in table.get("links", {}).items():
            if link in links:
                raise clash(f"{groups[name]['home']}/{link}")
            links[link] = rel
        groups[name] = {**groups[name], "links": links}
    unknown = extra.keys() - {"directories", "required", "retired", "harness"}
    if unknown:
        raise ManifestError(f"{extra_name}: unknown sections {', '.join(sorted(unknown))}")
    return merged


def load(root, manifest=None, overlay=None, *, resolve_projects=True):
    """Entries from links.toml (or manifest) plus the optional overlay, which defaults to
    local/links.toml when no manifest is given; an absent overlay adds nothing. With
    resolve_projects=False no <project>: target is resolved (each stands as an unresolved path in
    this checkout), so a caller that touches only links into this checkout reads no registry."""
    data = tomllib.loads((manifest or root / "links.toml").read_text(encoding="utf-8"))
    if overlay is None and manifest is None:
        overlay = root / OVERLAY
    if overlay is not None and overlay.is_file():
        extra = tomllib.loads(overlay.read_text(encoding="utf-8"))
        base_name = "links.toml" if manifest is None else str(manifest)
        extra_name = str(OVERLAY) if overlay == root / OVERLAY else str(overlay)
        data = merge_overlay(data, extra, base_name, extra_name)
    projects = None

    def target(value, home=None):
        nonlocal projects
        if ":" not in value:
            if Path(value).is_absolute() or ".." in Path(value).parts:
                raise ManifestError(f"{value}: target must be a relative path within its checkout")
            return root / value
        if not resolve_projects or (home is not None and not is_real_dir(home)):
            return root / value
        prefix, rel = value.split(":", 1)
        if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise ManifestError(f"{value}: project target must be a relative path within its checkout")
        if projects is None:
            try:
                projects = project_checkouts(_applied_prefixes(data))
            except CheckoutError as error:
                raise ManifestError(str(error)) from error
        return projects[prefix] / rel

    entries = [Entry(expand(link), target(rel), None, "directory")
               for link, rel in data.get("directories", {}).items()]
    for entry in entries:
        if root != entry.target and root not in entry.target.parents:
            raise ManifestError(f"{entry.link}: directory's former target must belong to the running checkout")
    entries += [Entry(expand(link), target(rel), None) for link, rel in data.get("required", {}).items()]
    raw_targets = {expand(link): rel for link, rel in data.get("required", {}).items()}
    homes = []
    for name, table in data.get("harness", {}).items():
        home = expand(table["home"])
        homes.append(home)
        raw_adopt = table.get("adopt", [])
        if not isinstance(raw_adopt, list) or not all(isinstance(item, str) for item in raw_adopt):
            raise ManifestError(f"harness.{name}.adopt must be a list of link names")
        adopt_set = set(raw_adopt)
        for item in raw_adopt:
            if item not in table["links"]:
                raise ManifestError(f"harness.{name}.adopt: {item!r} is not in harness.{name}.links")
        raw_anchors = table.get("anchors")
        if not adopt_set and raw_anchors is not None:
            raise ManifestError(f"harness.{name}.anchors requires adopt")
        if adopt_set:
            if raw_anchors is None:
                anchor_paths = tuple(home / other for other in table["links"] if other not in adopt_set)
            elif isinstance(raw_anchors, list) and all(isinstance(a, str) for a in raw_anchors):
                anchor_paths = tuple(expand(a) for a in raw_anchors)
            else:
                raise ManifestError(f"harness.{name}.anchors must be a list of link paths")
            if not anchor_paths:
                raise ManifestError(f"harness.{name}.adopt requires at least one anchor link")
        else:
            anchor_paths = ()
        for link, rel in table["links"].items():
            raw_targets[home / link] = rel
            entry_target = target(rel, home)
            is_adopt = link in adopt_set
            if is_adopt and (":" in rel or root not in entry_target.parents):
                raise ManifestError(f"{home / link}: adopted link target must belong to the running checkout")
            entries.append(Entry(home / link, entry_target, home, adopt=is_adopt,
                                 anchors=anchor_paths if is_adopt else ()))
    by_link = {entry.link: entry for entry in entries if entry.kind == "link"}
    for entry in entries:
        for anchor in entry.anchors:
            anchor_entry = by_link.get(anchor)
            if (anchor_entry is None or anchor == entry.link
                    or ":" in raw_targets.get(anchor, "")
                    or root not in anchor_entry.target.parents):
                raise ManifestError(
                    f"{entry.link}: anchor {anchor} must be another declared link into the running checkout"
                )
            if anchor_entry.adopt:
                raise ManifestError(f"{entry.link}: anchor {anchor} must not itself be adopted")
    declared = {entry.link for entry in entries}
    for link, rel in data.get("retired", {}).items():
        path = expand(link)
        if path in declared:
            raise ManifestError(f"{path} is both declared and retired")
        entries.append(Entry(path, target(rel), None, "retired"))
    links = [entry.link for entry in entries if entry.kind == "link"]
    paths = [entry.link for entry in entries]
    for path in [*paths, *homes]:
        if ".." in path.parts:
            raise ManifestError(f"{path}: managed home paths must not contain ..")
    if len(paths) != len(set(paths)):
        raise ManifestError("a path is declared more than once")
    for managed in links:
        for path in [*paths, *homes]:
            if path != managed and managed in path.parents:
                raise ManifestError(f"{path} lies under the managed link {managed}")
    for home in homes:
        if home in links:
            raise ManifestError(f"harness home {home} is a managed link")
    return entries, homes


def _applied_prefixes(data):
    """The projects whose targets apply on this host, in manifest order: a harness group counts
    only where its home is a real directory."""
    values = [rel for section in ("directories", "required") for rel in data.get(section, {}).values()]
    for table in data.get("harness", {}).values():
        if is_real_dir(expand(table["home"])):
            values += table["links"].values()
    values += data.get("retired", {}).values()
    return list(dict.fromkeys(value.split(":", 1)[0] for value in values if ":" in value))


def is_real_dir(path):
    return path.is_dir() and not path.is_symlink()
