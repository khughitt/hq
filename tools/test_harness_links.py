"""harness-links converges home links from links.toml and never overwrites data."""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest

TOOL = Path(__file__).with_name("harness-links")


def load_harness_links():
    """Import tools/harness-links as a module, for unit-testing apply() directly.

    The file has no .py suffix, so the loader must be given explicitly."""
    loader = importlib.machinery.SourceFileLoader("harness_links", str(TOOL))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


MANIFEST = '''
[required]
"~/.agents" = "agents"
"~/.local/bin/refresh" = "hooks/refresh"

[harness.claude]
home = "~/.claude"
[harness.claude.links]
"CLAUDE.md" = "AGENTS.md"
"skills/flow" = "agents/skills/flow"

[harness.codex]
home = "~/.codex"
[harness.codex.links]
"AGENTS.md" = "AGENTS.md"
'''


def run(*args, cwd=None):
    with tempfile.TemporaryDirectory(prefix="harness-links-git-") as home:
        return subprocess.run(["git", *args], cwd=cwd, env=isolated_env(Path(home)),
                              check=True, text=True, capture_output=True)


@pytest.fixture
def world(tmp_path):
    """A checkout with the tool and targets, and an empty HOME with a Claude home only."""
    root = tmp_path / "checkout"
    run("init", "-q", str(root))
    assert Path(run("-C", str(root), "rev-parse", "--show-toplevel").stdout.strip()) == root.resolve()
    assert Path(run("-C", str(root), "rev-parse", "--absolute-git-dir").stdout.strip()).is_relative_to(root.resolve())
    (root / "tools").mkdir(parents=True)
    shutil.copy2(TOOL, root / "tools" / "harness-links")
    shutil.copytree(TOOL.parent / "home_links", root / "tools" / "home_links",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (root / "links.toml").write_text(MANIFEST)
    (root / "agents" / "skills" / "flow").mkdir(parents=True)
    (root / "hooks").mkdir()
    (root / "hooks" / "refresh").write_text("#!/bin/sh\n")
    (root / "AGENTS.md").write_text("# rules\n")
    run("-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    run("-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    return root, home


def link(root, home, *args, tool=None):
    return subprocess.run([str(tool or root / "tools" / "harness-links"), *args], env=isolated_env(home),
                          text=True, capture_output=True)


def states(result):
    return {line.split("\t")[1]: line.split("\t")[0] for line in result.stdout.splitlines()}


def test_new_host_gets_required_links_and_installed_harnesses_only(world):
    root, home = world
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert states(result) == {
        "~/.agents": "create", "~/.local/bin/refresh": "create",
        "~/.claude/CLAUDE.md": "create", "~/.claude/skills/flow": "create",
        "~/.codex": "skipped"}
    assert not (home / ".agents").exists()          # report mode writes nothing

    applied = link(root, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert (home / ".agents").resolve() == (root / "agents").resolve()
    assert (home / ".local/bin/refresh").resolve() == (root / "hooks/refresh").resolve()
    assert (home / ".claude/skills/flow").resolve() == (root / "agents/skills/flow").resolve()
    assert link(root, home, "--check").returncode == 0


def test_preview_manifest_resolves_only_its_entries(world, tmp_path):
    root, home = world
    (root / "links.toml").write_text('[required]\n"~/.unrelated" = "missing:settings"\n')
    manifest = tmp_path / "selected links.toml"
    manifest.write_text('[required]\n"~/.codex/config.toml" = "AGENTS.md"\n')

    result = link(root, home, "--preview-manifest", str(manifest))

    assert result.returncode == 0, result.stderr
    assert states(result) == {"~/.codex/config.toml": "create"}
    assert {path.name for path in home.iterdir()} == {".claude"}


def test_preview_manifest_cannot_be_applied(world):
    root, home = world
    result = link(root, home, "--preview-manifest", str(root / "links.toml"), "--apply")

    assert result.returncode == 2
    assert "not allowed with argument" in result.stderr
    assert {path.name for path in home.iterdir()} == {".claude"}


def test_link_through_another_spelling_is_ok(world, tmp_path):
    root, home = world
    alias = tmp_path / "d"
    alias.symlink_to(root.parent)
    (home / ".agents").symlink_to(alias / "checkout" / "agents")
    assert states(link(root, home))["~/.agents"] == "ok"


def test_indirect_link_is_repointed_before_intermediate_is_removed(world):
    root, home = world
    module = load_harness_links()
    target = root / "agents/skills/flow"
    intermediate = root / "skill-alias"
    intermediate.symlink_to(target)
    link_path = home / "skill"
    link_path.symlink_to(intermediate)
    from home_links.manifest import Entry
    entry = Entry(link_path, target, None)
    assert module.state(entry)[0] == "repoint"
    module.apply([("repoint", link_path, "", entry)])
    assert os.readlink(link_path) == str(target)
    intermediate.unlink()
    assert link_path.is_dir()
    assert module.state(entry)[0] == "ok"


def test_dangling_agents_link_is_repointed(world, tmp_path):
    root, home = world
    (home / ".agents").symlink_to(tmp_path / "moved-away" / "agents")
    result = link(root, home, "--apply")
    assert states(result)["~/.agents"] == "repoint"
    assert (home / ".agents").resolve() == (root / "agents").resolve()


def test_real_file_is_refused_and_nothing_is_written(world):
    root, home = world
    (home / ".claude" / "CLAUDE.md").write_text("mine\n")
    result = link(root, home, "--apply")
    assert result.returncode == 1
    assert states(result)["~/.claude/CLAUDE.md"] == "refuse"
    assert (home / ".claude" / "CLAUDE.md").read_text() == "mine\n"
    assert not (home / ".agents").exists()


def test_symlinked_harness_home_is_skipped(world, tmp_path):
    root, home = world
    (tmp_path / "elsewhere").mkdir()
    (home / ".codex").symlink_to(tmp_path / "elsewhere")
    assert states(link(root, home))["~/.codex"] == "skipped"


def test_check_fails_on_drift(world):
    root, home = world
    assert link(root, home, "--check").returncode == 1


def test_nested_entry_is_rejected(world):
    root, home = world
    (root / "links.toml").write_text(MANIFEST + '\n[harness.agents]\nhome = "~/.agents"\n'
                                     '[harness.agents.links]\n"x" = "AGENTS.md"\n')
    result = link(root, home)
    assert result.returncode == 2
    assert "lies under" in result.stderr


def test_real_manifest_validates_in_a_fresh_clone(tmp_path):
    """The manifest resolves every target after the clone's skill sources are hydrated and
    the projects it names are staged and registered in the isolated registry."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    clone = fresh_clone(tmp_path, home)
    result = link(clone, home)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "refuse" not in result.stdout


def test_missing_target_is_rejected(world):
    root, home = world
    (root / "links.toml").write_text('[required]\n"~/.x" = "nope"\n')
    result = link(root, home)
    assert result.returncode == 2
    assert "nope" in result.stderr
    assert "just setup" not in result.stderr


def test_apply_refuses_when_a_real_file_appears_after_planning(world):
    """A TOCTOU safety net: apply() re-checks each link path immediately before the
    os.replace that would otherwise clobber a real file planted after plan() ran."""
    root, home = world
    module = load_harness_links()
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        entries, homes = module.load(root)
        rows = module.plan(entries, homes)          # planned while home/.agents is absent
        (home / ".agents").write_text("mine\n")      # a real file appears before apply runs
        with pytest.raises(module.ApplyRefused):
            module.apply(rows)
    finally:
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
    assert (home / ".agents").read_text() == "mine\n"


def test_refuses_from_a_worktree(world, tmp_path):
    root, home = world
    wt = tmp_path / "wt"
    run("-C", str(root), "worktree", "add", "-q", str(wt))
    assert Path(run("-C", str(wt), "rev-parse", "--show-toplevel").stdout.strip()) == wt.resolve()
    assert Path(run("-C", str(wt), "rev-parse", "--absolute-git-dir").stdout.strip()).is_relative_to(root.resolve())
    result = link(root, home, tool=wt / "tools" / "harness-links")
    assert result.returncode == 2
    assert "not a worktree" in result.stderr


def test_missing_target_in_an_absent_home_is_not_checked(world):
    root, home = world
    (root / "links.toml").write_text(MANIFEST + '\n[harness.work]\nhome = "~/.work"\n'
                                     '[harness.work.links]\n"settings.json" = "local/work.json"\n')
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert states(result)["~/.work"] == "skipped"


def test_missing_target_in_a_symlinked_home_is_not_checked(world, tmp_path):
    root, home = world
    (tmp_path / "elsewhere").mkdir()
    (home / ".work").symlink_to(tmp_path / "elsewhere")
    (root / "links.toml").write_text(MANIFEST + '\n[harness.work]\nhome = "~/.work"\n'
                                     '[harness.work.links]\n"settings.json" = "local/work.json"\n')
    assert link(root, home).returncode == 0


def test_missing_local_target_in_an_active_home_names_the_remedy(world):
    root, home = world
    (home / ".work").mkdir()
    (root / "links.toml").write_text(MANIFEST + '\n[harness.work]\nhome = "~/.work"\n'
                                     '[harness.work.links]\n"settings.json" = "local/work.json"\n')
    result = link(root, home, "--apply")
    assert result.returncode == 2
    assert "local/work.json" in result.stderr
    assert "another host's `local/`" in result.stderr and "just setup" in result.stderr
    assert not (home / ".work" / "settings.json").exists()
    assert not (home / ".agents").exists()          # nothing is written on this error


def test_local_target_resolves_like_any_other(world):
    root, home = world
    (home / ".work").mkdir()
    (root / "local").mkdir()
    (root / "local" / "work.json").write_text("{}\n")
    (root / "links.toml").write_text(MANIFEST + '\n[harness.work]\nhome = "~/.work"\n'
                                     '[harness.work.links]\n"settings.json" = "local/work.json"\n')
    assert link(root, home, "--apply").returncode == 0
    assert (home / ".work" / "settings.json").resolve() == (root / "local" / "work.json").resolve()


def committed_agy_tree(repo, dest, home):
    """Copy committed blobs under harnesses/agy/ from repo's HEAD into dest."""
    paths = isolated_git(repo, home, "ls-tree", "-r", "--name-only", "HEAD", "--", "harnesses/agy").stdout.splitlines()
    for rel in paths:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        blob = subprocess.run(
            ["git", "-C", str(repo), "show", f"HEAD:{rel}"],
            env=isolated_env(home),
            check=True,
            capture_output=True,
        ).stdout
        target.write_bytes(blob)
    for entry in isolated_git(repo, home, "ls-files", "-s", "--", "harnesses/agy").stdout.splitlines():
        mode, _, _, rel = entry.split(None, 3)
        if mode == "100755":
            (dest / rel).chmod(0o755)


def seed_operator_dir(clone, home):
    """Seed local/ from examples/ and render it, as just setup does."""
    done = subprocess.run([sys.executable, str(clone / "tools/setup-local"), str(clone)], env=isolated_env(home),
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stdout + done.stderr


def fresh_clone(tmp_path, home, repo=None, *, seed=True):
    """Exercise the working hq manifest/tool with structural owner fixtures.
    Authentic owner paths and fixture shapes are checked separately by the local integration."""
    checkout = Path(__file__).resolve().parent.parent
    repo = repo or checkout
    clone = tmp_path / "clone"
    run("clone", "-q", str(repo), str(clone))
    assert Path(run("-C", str(clone), "rev-parse", "--show-toplevel").stdout.strip()) == clone.resolve()
    assert Path(run("-C", str(clone), "rev-parse", "--absolute-git-dir").stdout.strip()).is_relative_to(clone.resolve())
    stage_project_targets(repo / "links.toml", tmp_path, home)
    # Exercise the working manifest and tool, including changes not committed yet.
    shutil.copy2(repo / "links.toml", clone / "links.toml")
    shutil.copy2(repo / "harnesses.toml", clone / "harnesses.toml")
    shutil.copy2(repo / "justfile", clone / "justfile")
    shutil.copy2(TOOL, clone / "tools/harness-links")
    for directory in ("tools", "examples"):
        shutil.copytree(repo / directory, clone / directory, dirs_exist_ok=True, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(repo / ".gitignore", clone / ".gitignore")
    shutil.copytree(repo / ".githooks", clone / ".githooks", dirs_exist_ok=True)
    shutil.copytree(repo / "relay", clone / "relay", dirs_exist_ok=True)
    # Clone history can still have the old layout while the working candidate has moved.
    # These are owned fixture paths, after both Git containment assertions above.
    for old in ("agy", "claude", "codex", "pi", "ponytail", "harnesses", "external"):
        if (clone / old).exists():
            shutil.rmtree(clone / old)
    for directory in ("harnesses", "external"):
        shutil.copytree(repo / directory, clone / directory)
    committed_agy_tree(repo, clone, home)
    # A public clone needs the submodule and sibling skill checkouts. Use the local
    # sources in these fixtures so the tests require neither network nor live writes.
    main = Path(run("-C", str(checkout), "worktree", "list", "--porcelain").stdout.splitlines()[0][9:])
    for path in (clone / "agents/skills").iterdir():
        if path.is_symlink():
            shutil.copytree((main / "agents/skills" / path.name).resolve(), path.resolve(),
                            dirs_exist_ok=True)
    # The candidate layout must be tracked, including before its first real commit,
    # so adoption's index-stat refresh can be checked against a clean fixture index.
    run("-C", str(clone), "add", "-A")
    run("-C", str(clone), "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-qm", "fixture candidate")
    if seed:
        seed_operator_dir(clone, home)
    return clone


def project_targets(manifest):
    data = tomllib.loads(manifest.read_text())
    targets = list(data.get("required", {}).values())
    for table in data.get("harness", {}).values():
        targets += list(table.get("links", {}).values())
    result = set()
    for target in targets:
        match = re.fullmatch(r"([a-z][a-z0-9]*):(.+)", target)
        if not match:
            continue
        prefix, relative = match.groups()
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError(f"owner fixture target must stay relative: {target}")
        result.add((prefix, relative))
    return sorted(result)


def stage_project_targets(manifest, tmp_path, home):
    """Portable structural data; never treat it as proof that a live owner path exists."""
    directory_targets = {"flows:evals", "flows:flow", "lore:instructions/homes/agy",
                         "lore:profiles", "lore:vendor", "lore:vendor/agent-skills/references"}
    shapes = []
    for prefix, relative in project_targets(manifest):
        directory = (f"{prefix}:{relative}" in directory_targets
                     or (relative.startswith(("skills/", "vendor/superpowers/skills/",
                                               "vendor/agent-skills/skills/"))
                         and not Path(relative).suffix))
        if not directory and not (relative.startswith("bin/") or Path(relative).suffix):
            raise ValueError(f"declare the owner fixture shape: {prefix}:{relative}")
        shapes.append((prefix, relative, directory))
    staged = set()
    for prefix, relative, directory in shapes:
        sibling = tmp_path / prefix
        target = sibling / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            target.mkdir(exist_ok=True)
            (target / "fixture.txt").write_text("structural fixture\n")
        else:
            target.write_text("structural fixture\n")
        if prefix not in staged:
            (sibling / "tasks").mkdir(exist_ok=True)
            register(sibling, home, prefix)
            staged.add(prefix)


def registered_checkouts(prefixes, home, registry):
    """The live host's checkout for each prefix it has one for."""
    if not prefixes:
        return {}
    environment = isolated_env(home)
    environment["XDG_CONFIG_HOME"] = str(registry.parent.parent)
    live = json.loads(subprocess.run(["tasks", "resolve", "--json", "--", *sorted(prefixes)], env=environment,
                                     text=True, capture_output=True, check=True).stdout)
    return {row["input"]: Path(row["checkout"]) for row in live["results"] if "checkout" in row}


def copy_registered_project_targets(manifest, tmp_path, home, registry):
    """Retain the authentic local owner-path validation used before CI adoption."""
    targets = project_targets(manifest)
    roots = registered_checkouts({prefix for prefix, _ in targets}, home, registry)
    staged = set()
    for prefix, rel in targets:
        sibling = tmp_path / prefix
        src = roots[prefix] / rel
        dst = sibling / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True)
        else:
            shutil.copy2(src, dst)
        if prefix not in staged:
            (sibling / "tasks").mkdir(exist_ok=True)
            register(sibling, home, prefix)
            staged.add(prefix)


def test_portable_owner_fixtures_do_not_read_live_registry(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    manifest = tmp_path / "links.toml"
    manifest.write_text('[required]\n"~/.rules" = "lore:instructions/AGENTS.md"\n'
                        '"~/.flow" = "flows:flow"\n"~/.skill" = "ops:skills/quick-add"\n')
    real_run = subprocess.run

    def no_live_query(args, *rest, **kwargs):
        assert args[1:2] not in (["projects"], ["resolve"]), "portable fixture queried the live registry"
        return real_run(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "run", no_live_query)
    stage_project_targets(manifest, tmp_path, home)
    assert (tmp_path / "lore/instructions/AGENTS.md").is_file()
    assert (tmp_path / "flows/flow").is_dir()
    assert (tmp_path / "ops/skills/quick-add").is_dir()


@pytest.mark.parametrize("target", ["lore:unclassified", "lore:../outside.md", "lore:/outside.md"])
def test_owner_fixture_rejects_unknown_shape_and_escape(tmp_path, monkeypatch, target):
    manifest = tmp_path / "links.toml"
    manifest.write_text(f'[required]\n"~/.rules" = "{target}"\n')
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("invalid target launched a process"))
    with pytest.raises(ValueError):
        stage_project_targets(manifest, tmp_path / "targets", tmp_path / "home")
    assert not (tmp_path / "targets").exists()


def test_registered_owner_targets_match_portable_fixture_shapes(tmp_path):
    registry = (Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
                / "tasks/projects.toml")
    if not registry.exists() and not registry.is_symlink():
        pytest.skip("registered owner-target integration needs the local project registry")
    assert registry.is_file(), "project registry is unreadable or broken"
    root = TOOL.parent.parent
    probe_home = tmp_path / "probe-home"
    probe_home.mkdir()
    manifests = (("base", root / "links.toml"), ("guild", root / "examples/links.guild.toml"))
    needed = {prefix for _, manifest in manifests for prefix, _ in project_targets(manifest)}
    registered_roots = registered_checkouts(needed, probe_home, registry)
    missing = sorted(p for p in needed if p not in registered_roots or not registered_roots[p].is_dir())
    if missing:
        pytest.skip(f"registered owner-target integration needs registered owners: {', '.join(missing)}")
    checked = set()
    for label, manifest in manifests:
        case_dir = tmp_path / label
        home, fixture_home = case_dir / "live-home", case_dir / "fixture-home"
        home.mkdir(parents=True)
        fixture_home.mkdir(parents=True)
        copy_registered_project_targets(manifest, case_dir / "real", home, registry)
        stage_project_targets(manifest, case_dir / "portable", fixture_home)
        for prefix, relative in project_targets(manifest):
            real = case_dir / "real" / prefix / relative
            portable = case_dir / "portable" / prefix / relative
            assert real.exists()
            assert real.is_dir() == portable.is_dir(), f"fixture shape differs for {prefix}:{relative}"
            checked.add(f"{prefix}:{relative}")
    assert "lore:instructions/homes/agy" in checked
    assert (tmp_path / "guild/real/lore/instructions/homes/agy/plugin.json").is_file()


def just_setup(clone):
    assert shutil.which("just"), "just is required for the setup tests"
    with tempfile.TemporaryDirectory(prefix="harness-links-setup-") as home:
        return subprocess.run(["just", "setup"], cwd=clone, env=isolated_env(Path(home)),
                              text=True, capture_output=True)


def test_real_manifest_with_codex_needs_setup_first(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir()
    clone = fresh_clone(tmp_path, home, seed=False)
    before = link(clone, home)
    assert before.returncode == 2
    assert "local/ is untracked" in before.stderr and "just setup" in before.stderr
    seed_operator_dir(clone, home)
    after = link(clone, home)
    assert after.returncode == 0, after.stderr
    created = {path for path, state in states(after).items() if state == "create"}
    assert {"~/.codex/rules", "~/.codex/" + "hooks.json"} <= created


def test_real_manifest_links_agy_and_agy_config_when_homes_exist(tmp_path):
    home = tmp_path / "home"
    (home / ".gemini/antigravity-cli").mkdir(parents=True)
    (home / ".gemini/config").mkdir(parents=True)
    clone = fresh_clone(tmp_path, home)
    applied = link(clone, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert (home / ".gemini/antigravity-cli/settings.json").resolve() == (clone / "local/harnesses/agy/settings.json").resolve()
    assert (home / ".gemini/config/hooks.json").resolve() == (clone / "local/harnesses/agy/hooks.json").resolve()
    skills_manifest = home / ".gemini/config/skills.json"
    assert skills_manifest.resolve() == (clone / "harnesses/agy/skills.json").resolve()
    entries = json.loads(skills_manifest.read_text())["entries"]
    assert entries and all(not entry["path"].startswith("~") and not os.path.isabs(entry["path"])
                           for entry in entries)
    resolved_dirs = [Path(os.path.normpath(skills_manifest.parent / entry["path"]))
                     for entry in entries]
    assert resolved_dirs == [home / ".agents/skills"]
    assert any(resolved_dirs[0].iterdir())
    assert link(clone, home, "--check").returncode == 0


def test_real_manifest_links_ponytail_config_with_default_mode_off(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    clone = fresh_clone(tmp_path, home)
    applied = link(clone, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    ponytail_config = home / ".config/ponytail/config.json"
    assert ponytail_config.is_symlink()
    assert ponytail_config.resolve() == (clone / "external/ponytail/config.json").resolve()
    assert json.loads(ponytail_config.read_text()) == {"defaultMode": "off"}
    assert link(clone, home, "--check").returncode == 0


def register(root, home, prefix):
    result = subprocess.run(["tasks", "init", "--prefix", prefix], cwd=root, env=isolated_env(home),
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("format", ["json", "pretty"])
def test_registry_target_uses_registered_path(world, tmp_path, monkeypatch, format):
    root, home = world
    sibling = tmp_path / "non-sibling-location"
    sibling.mkdir()
    (sibling / "rules.md").write_text("rules\n")
    register(sibling, home, "peer")
    monkeypatch.setenv("TASKS_FORMAT", format)
    (root / "links.toml").write_text('[required]\n"~/.rules" = "peer:rules.md"\n')
    result = link(root, home, "--apply")
    assert result.returncode == 0, result.stderr
    assert (home / ".rules").resolve() == sibling / "rules.md"
    assert link(root, home, "--check").returncode == 0


@pytest.mark.parametrize("target", ["missing:rules.md", "peer:missing.md"])
def test_registry_target_errors_before_any_writes(world, target):
    root, home = world
    register(root, home, "peer")
    (root / "links.toml").write_text(MANIFEST + '\n[harness.extra]\nhome = "~/.claude"\n'
                                     f'[harness.extra.links]\n"rules" = "{target}"\n')
    result = link(root, home, "--apply")
    assert result.returncode == 2
    assert ("not registered" if target.startswith("missing:") else "missing.md") in result.stderr
    assert not (home / ".agents").exists()


def test_moved_projects_resolve_in_one_lookup_that_skips_absent_homes(world):
    root, home = world
    owner = root.parent / "owner"
    owner.mkdir()
    (owner / "rules.md").write_text("rules\n")
    rows = [{"input": prefix, "kind": "prefix", "status": "unregistered", "checkout": str(owner),
             "routed": {"prefix": prefix, "records_host": "authority"}} for prefix in ("one", "two")]
    (root.parent / "answer.json").write_text(json.dumps({"results": rows}))
    fake = home / ".test-bin/tasks"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{root.parent / "calls"}"\n'
                    f'cat "{root.parent / "answer.json"}"\n')
    fake.chmod(0o755)
    (root / "links.toml").write_text('[required]\n"~/.one" = "one:rules.md"\n"~/.two" = "two:rules.md"\n'
                                     '"~/.again" = "one:rules.md"\n\n[harness.extra]\nhome = "~/.absent"\n'
                                     '[harness.extra.links]\n"rules" = "absent:rules.md"\n')
    result = link(root, home, "--apply")
    assert result.returncode == 0, result.stderr
    assert (home / ".two").resolve() == owner / "rules.md"
    assert (root.parent / "calls").read_text() == "resolve --json -- one two\n"


def test_registry_target_in_absent_home_is_not_resolved(world):
    root, home = world
    (root / "links.toml").write_text(MANIFEST + '\n[harness.extra]\nhome = "~/.absent"\n'
                                     '[harness.extra.links]\n"rules" = "missing:rules.md"\n')
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert states(result)["~/.absent"] == "skipped"


DIRECTORIES = '''
[directories]
"~/.agents/skills" = "agents/skills"
"~/.agents" = "agents"
[required]
"~/.agents/skills/flow" = "agents/skills/flow"
'''


@pytest.mark.parametrize("existing", [False, True])
def test_directories_are_created_before_child_links(world, existing):
    root, home = world
    (root / "links.toml").write_text(DIRECTORIES)
    if existing:
        (home / ".agents").symlink_to(root / "agents")
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert states(result)["~/.agents"] == ("convert" if existing else "create")
    assert link(root, home, "--check").returncode == 1
    assert (home / ".agents").is_symlink() == existing
    applied = link(root, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert (home / ".agents").is_dir() and not (home / ".agents").is_symlink()
    assert (home / ".agents/skills").is_dir() and not (home / ".agents/skills").is_symlink()
    assert (home / ".agents/skills/flow").is_symlink()
    assert (home / ".agents/skills/flow").resolve() == root / "agents/skills/flow"
    assert not (root / "agents/skills/flow").is_symlink()  # no writes through the old parent
    assert link(root, home, "--check").returncode == 0


@pytest.mark.parametrize("existing", ["file", "foreign", "dangling"])
def test_directory_conversion_refuses_foreign_data(world, tmp_path, existing):
    root, home = world
    (root / "links.toml").write_text(DIRECTORIES)
    path = home / ".agents"
    if existing == "file":
        path.write_text("mine\n")
    else:
        target = tmp_path / "elsewhere"
        if existing == "foreign":
            target.mkdir()
        path.symlink_to(target)
    result = link(root, home, "--apply")
    assert result.returncode == 1, result.stderr
    assert states(result)["~/.agents"] == "refuse"
    assert path.is_symlink() if existing != "file" else path.read_text() == "mine\n"


def test_directory_conversion_rechecks_target_before_unlink(world, tmp_path, monkeypatch):
    root, home = world
    monkeypatch.setenv("HOME", str(home))
    (root / "links.toml").write_text(DIRECTORIES)
    path = home / ".agents"
    path.symlink_to(root / "agents")
    module = load_harness_links()
    entries, homes = module.load(root)
    rows = module.plan(entries, homes)
    path.unlink()
    path.symlink_to(tmp_path / "replacement")
    with pytest.raises(module.ApplyRefused):
        module.apply(rows)
    assert os.readlink(path) == str(tmp_path / "replacement")
    assert not (root / "agents/skills/flow").is_symlink()


@pytest.mark.parametrize("existing", ["owned", "dangling", "absent", "foreign", "file", "directory"])
def test_retired_link_ownership_and_check(world, tmp_path, existing):
    root, home = world
    (root / "links.toml").write_text('[retired]\n"~/.old" = "gone"\n')
    path = home / ".old"
    if existing == "owned":
        (root / "gone").mkdir()
        path.symlink_to(root / "gone")
    elif existing == "dangling":
        path.symlink_to(root / "gone")
    elif existing == "foreign":
        path.symlink_to(tmp_path / "replacement")
    elif existing == "file":
        path.write_text("mine\n")
    elif existing == "directory":
        path.mkdir()
    expected = "remove" if existing in ("owned", "dangling") else (
        "ok" if existing == "absent" else "refuse")
    assert states(link(root, home))["~/.old"] == expected
    assert link(root, home, "--check").returncode == (0 if existing == "absent" else 1)
    result = link(root, home, "--apply")
    assert result.returncode == (1 if expected == "refuse" else 0), result.stderr
    if expected == "refuse":
        assert path.exists() or path.is_symlink()
    else:
        assert not path.exists() and not path.is_symlink()


def test_retirement_rechecks_target_before_unlink(world, tmp_path, monkeypatch):
    root, home = world
    monkeypatch.setenv("HOME", str(home))
    (root / "links.toml").write_text('[retired]\n"~/.old" = "gone"\n')
    path = home / ".old"
    path.symlink_to(root / "gone")
    module = load_harness_links()
    entries, homes = module.load(root)
    rows = module.plan(entries, homes)
    path.unlink()
    path.symlink_to(tmp_path / "replacement")
    with pytest.raises(module.ApplyRefused):
        module.apply(rows)
    assert os.readlink(path) == str(tmp_path / "replacement")


def test_declared_and_retired_overlap_is_rejected(world):
    root, home = world
    (root / "links.toml").write_text(MANIFEST + '\n[retired]\n"~/.agents" = "agents"\n')
    result = link(root, home, "--apply")
    assert result.returncode == 2
    assert "retired" in result.stderr
    assert not (home / ".agents").exists()


def test_retirement_does_not_claim_a_different_link_to_the_same_destination(world):
    root, home = world
    (root / "agents/alias").symlink_to(root / "agents/skills/flow")
    (root / "links.toml").write_text('[retired]\n"~/.old" = "agents/alias"\n')
    path = home / ".old"
    path.symlink_to(root / "agents/skills/flow")
    result = link(root, home, "--apply")
    assert result.returncode == 1
    assert states(result)["~/.old"] == "refuse"
    assert path.is_symlink()


def test_directory_cannot_convert_a_link_into_another_project(world, tmp_path):
    root, home = world
    foreign = tmp_path / "peer"
    (foreign / "agents").mkdir(parents=True)
    register(foreign, home, "peer")
    (root / "links.toml").write_text('[directories]\n"~/.agents" = "peer:agents"\n')
    (home / ".agents").symlink_to(foreign / "agents")
    result = link(root, home, "--apply")
    assert result.returncode == 2
    assert "running checkout" in result.stderr
    assert (home / ".agents").is_symlink()


def test_manifest_declares_every_tracked_agents_entry():
    import tomllib
    repo = Path(__file__).resolve().parent.parent
    data = tomllib.loads((repo / "links.toml").read_text())
    entries = {**data["directories"], **data["required"]}
    for name in run("-C", str(repo), "ls-files", "--", "agents").stdout.splitlines():
        parts = Path(name).parts
        surface = Path(*parts[:3] if parts[1] in ("bin", "skills") else parts[:2])
        assert f"~/.{surface.as_posix()}" in entries


@pytest.mark.parametrize("kind", ["directories", "retired"])
def test_ownership_resolves_symlink_parents_before_dotdot(world, tmp_path, kind):
    root, home = world
    foreign = tmp_path / "foreign"
    (foreign / "child").mkdir(parents=True)
    (foreign / "agents").mkdir()
    (root / "alias").symlink_to(foreign / "child")
    (root / "links.toml").write_text(f'[{kind}]\n"~/.agents" = "agents"\n')
    path = home / ".agents"
    target = root / "alias/../agents"
    path.symlink_to(target)
    assert path.resolve() == foreign / "agents"
    result = link(root, home, "--apply")
    assert result.returncode == 1
    assert states(result)["~/.agents"] == "refuse"
    assert os.readlink(path) == str(target)


@pytest.mark.parametrize("table", ["directories", "required", "retired", "harness"])
def test_managed_paths_reject_parent_traversal(world, table):
    root, home = world
    (home / ".dir").mkdir()
    (home / ".agents").symlink_to(root / "agents")
    extra = (f'\n[{table}]\n"~/.dir/../.agents" = "agents"\n' if table != "harness" else
             '\n[harness.extra]\nhome = "~/.claude"\n[harness.extra.links]\n"../.agents" = "agents"\n')
    base = '[required]\n"~/.agents" = "agents"\n' if table != "required" else ''
    (root / "links.toml").write_text(base + extra)
    result = link(root, home, "--apply")
    assert result.returncode == 2
    assert ".." in result.stderr
    assert (home / ".agents").is_symlink()


def isolated_env(home):
    return {
        "PATH": f"{home / '.test-bin'}:{os.environ['PATH']}",
        "HOME": str(home),
        "USER": "test",
        "LC_ALL": "C.UTF-8",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TASKS_FORMAT": os.environ.get("TASKS_FORMAT", "json"),
    }


def isolated_link(root, home, *args):
    return subprocess.run(
        [str(root / "tools/harness-links"), *args],
        env=isolated_env(home),
        text=True,
        capture_output=True,
    )


def isolated_git(root, home, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        env=isolated_env(home),
        check=True,
        text=True,
        capture_output=True,
    )


def first_run_host(tmp_path, settings):
    """A set-up clone and a host agy ran on before its home was linked."""
    import json

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    clone = fresh_clone(tmp_path, home)
    setup = subprocess.run(["just", "setup"], cwd=clone, env=isolated_env(home), text=True, capture_output=True)
    assert setup.returncode == 0, setup.stderr
    assert isolated_link(clone, home, "--apply").returncode == 0
    (home / ".gemini/antigravity-cli").mkdir(parents=True)
    (home / ".gemini/config").mkdir(parents=True)
    first_run = home / ".gemini/antigravity-cli/settings.json"
    first_run.write_text(json.dumps(settings, indent=2) + "\n")
    stub_pgrep(home)
    return clone, home, first_run


def stub_pgrep(home, running=""):
    """A pgrep on the isolated PATH: live-picks first-run never sees this host's agy."""
    bin_dir = home / ".test-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    pgrep = bin_dir / "pgrep"
    pgrep.write_text(f"#!/bin/sh\nprintf '%s' '{running}'\n" + ("exit 0\n" if running else "exit 1\n"))
    pgrep.chmod(0o755)


AGY_ANCHOR_LINKS = ("~/.gemini/config/hooks.json", "~/.gemini/config/skills.json")


@pytest.mark.parametrize("conflict", ["file", "foreign-link", "no-config-home"])
def test_real_manifest_refuses_a_first_run_agy_file_while_an_anchor_holds_something_else(tmp_path, conflict):
    clone, home, first_run = first_run_host(tmp_path, {"trustedWorkspaces": ["/first-run"]})
    raw = first_run.read_text()
    tracked_before = (clone / "local/harnesses/agy/settings.json").read_bytes()
    anchor = home / ".gemini/config/hooks.json"
    if conflict == "file":
        anchor.write_text("{}\n")
    elif conflict == "no-config-home":
        anchor.parent.rmdir()
    else:
        foreign = tmp_path / "foreign-hooks.json"
        foreign.write_text("{}\n")
        anchor.symlink_to(foreign)

    report = isolated_link(clone, home)
    assert report.returncode == 1
    assert states(report)["~/.gemini/antigravity-cli/settings.json"] == "refuse"
    assert "a first-run file; not adopted" in report.stdout

    applied = isolated_link(clone, home, "--apply")
    assert applied.returncode == 1
    assert not first_run.is_symlink() and first_run.read_text() == raw
    assert (clone / "local/harnesses/agy/settings.json").read_bytes() == tracked_before
    assert not (home / ".gemini/config/skills.json").exists()


def test_adopt_manifest_validation_and_apply_refusal_on_corrupt_or_directory(world, tmp_path):
    root, home = world
    foreign = tmp_path / "peer"
    (foreign / "rules.md").parent.mkdir(parents=True, exist_ok=True)
    (foreign / "rules.md").write_text("rules\n")
    subprocess.run(["tasks", "init", "--prefix", "peer"], cwd=foreign, env=isolated_env(home), check=True,
                   capture_output=True, text=True)

    for bad_manifest, snippet in (
        (
            '[harness.a]\nhome = "~/.claude"\nadopt = ["missing"]\n[harness.a.links]\n"CLAUDE.md" = "AGENTS.md"\n',
            "not in harness.a.links",
        ),
        (
            '[harness.a]\nhome = "~/.claude"\nadopt = ["rules"]\n[harness.a.links]\n"CLAUDE.md" = "AGENTS.md"\n"rules" = "peer:rules.md"\n',
            "running checkout",
        ),
        (
            '[harness.a]\nhome = "~/.claude"\nadopt = ["CLAUDE.md"]\n[harness.a.links]\n"CLAUDE.md" = "AGENTS.md"\n',
            "anchor",
        ),
        (
            '[harness.a]\nhome = "~/.claude"\nadopt = ["CLAUDE.md"]\nanchors = ["~/.undeclared"]\n[harness.a.links]\n"CLAUDE.md" = "AGENTS.md"\n',
            "anchor",
        ),
        (
            '[harness.a]\nhome = "~/.claude"\nadopt = ["CLAUDE.md", "rules"]\nanchors = ["~/.claude/rules"]\n'
            '[harness.a.links]\n"CLAUDE.md" = "AGENTS.md"\n"rules" = "rules.md"\n',
            "must not itself be adopted",
        ),
    ):
        (root / "links.toml").write_text(bad_manifest)
        res = isolated_link(root, home)
        assert res.returncode == 2, bad_manifest
        assert snippet in res.stderr

    (home / ".gemini/antigravity-cli").mkdir(parents=True)
    (home / ".gemini/config").mkdir(parents=True)
    clone_dir = tmp_path / "adopt-failure"
    clone_dir.mkdir()
    clone = fresh_clone(clone_dir, home)
    setup = subprocess.run(["just", "setup"], cwd=clone, env=isolated_env(home), text=True, capture_output=True)
    assert setup.returncode == 0, setup.stderr
    assert isolated_link(clone, home, "--apply").returncode == 0

    settings_link = home / ".gemini/antigravity-cli/settings.json"
    settings_link.unlink()
    settings_link.mkdir()
    dir_res = isolated_link(clone, home)
    assert dir_res.returncode == 1
    assert states(dir_res)["~/.gemini/antigravity-cli/settings.json"] == "refuse"
    settings_link.rmdir()

    settings_link.write_text("{corrupt\n")
    corrupt_plan = isolated_link(clone, home)
    assert corrupt_plan.returncode == 0
    assert states(corrupt_plan)["~/.gemini/antigravity-cli/settings.json"] == "adopt"
    corrupt_apply = isolated_link(clone, home, "--apply")
    assert corrupt_apply.returncode == 1
    assert "does not parse" in corrupt_apply.stderr
    assert not settings_link.is_symlink() and settings_link.read_text() == "{corrupt\n"


def test_run_helper_ignores_caller_git_routing_and_config(world, tmp_path, monkeypatch):
    root, home = world
    decoy = tmp_path / "decoy"
    run("init", "-q", str(decoy))
    assert Path(run("-C", str(decoy), "rev-parse", "--show-toplevel").stdout.strip()) == decoy.resolve()
    assert Path(run("-C", str(decoy), "rev-parse", "--absolute-git-dir").stdout.strip()).is_relative_to(decoy.resolve())
    (decoy / "decoy.txt").write_text("clean\n")
    run("-C", str(decoy), "add", "decoy.txt")
    run("-C", str(decoy), "commit", "-qm", "decoy")
    decoy_head = run("-C", str(decoy), "rev-parse", "HEAD").stdout.strip()
    caller_config = tmp_path / "caller.gitconfig"
    caller_config.write_text("[fixture]\ncontaminated = true\n")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(decoy))
    monkeypatch.setenv("GIT_INDEX_FILE", str(decoy / ".git/index"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(caller_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "0")
    monkeypatch.setenv("HQ_TEST_CREDENTIAL", "secret-token")

    assert Path(run("-C", str(root), "rev-parse", "--show-toplevel").stdout.strip()) == root.resolve()
    with pytest.raises(subprocess.CalledProcessError):
        run("-C", str(root), "config", "--get", "fixture.contaminated")
    assert run("-C", str(decoy), "rev-parse", "HEAD").stdout.strip() == decoy_head
    assert run("-C", str(decoy), "status", "--porcelain").stdout == ""



# --- base manifest plus the operator's optional local/links.toml overlay -------------

CHECKOUT = Path(__file__).resolve().parent.parent


def manifest_targets(data):
    targets = [*data.get("directories", {}).values(), *data.get("required", {}).values(),
               *data.get("retired", {}).values()]
    for group in data.get("harness", {}).values():
        targets.extend(group.get("links", {}).values())
    return targets


def overlay(root, text):
    (root / "local").mkdir(exist_ok=True)
    (root / "local/links.toml").write_text(text)


def test_base_manifest_has_no_project_targets():
    targets = manifest_targets(tomllib.loads((CHECKOUT / "links.toml").read_text()))
    assert targets
    assert [target for target in targets if ":" in target] == []


def test_absent_overlay_uses_base_only(world):
    root, home = world
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert set(states(result)) == {"~/.agents", "~/.local/bin/refresh", "~/.claude/CLAUDE.md",
                                   "~/.claude/skills/flow", "~/.codex"}


def test_empty_overlay_uses_base_only(world):
    root, home = world
    before = link(root, home).stdout
    overlay(root, "")
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert result.stdout == before


def test_overlay_adds_harness_group_keys(world):
    root, home = world
    overlay(root, '[harness.claude.links]\n"skills/extra" = "agents/skills/flow"\n')
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert states(result)["~/.claude/skills/extra"] == "create"
    assert "~/.claude/CLAUDE.md" in states(result)


def test_overlay_adds_a_whole_group_and_required_links(world):
    root, home = world
    (home / ".claude-work").mkdir()
    overlay(root, '[required]\n"~/.local/bin/extra" = "hooks/refresh"\n\n'
                  '[harness.claude-work]\nhome = "~/.claude-work"\n[harness.claude-work.links]\n'
                  '"CLAUDE.md" = "AGENTS.md"\n')
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert {"~/.local/bin/extra", "~/.claude-work/CLAUDE.md"} <= set(states(result))


@pytest.mark.parametrize("text", [
    '[harness.claude.links]\n"CLAUDE.md" = "AGENTS.md"\n',
    '[required]\n"~/.agents" = "agents"\n',
    '[harness.claude]\nhome = "~/.claude"\n',
])
def test_overlay_duplicate_home_refuses(world, text):
    root, home = world
    overlay(root, text)
    result = link(root, home)
    assert result.returncode == 2
    assert "links.toml" in result.stderr and "local/links.toml" in result.stderr


def test_base_link_never_calls_tasks(tmp_path):
    """The default path (tracked base, no overlay) reads no registry."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    root = tmp_path / "checkout"
    run("clone", "-q", str(CHECKOUT), str(root))
    shutil.copy2(CHECKOUT / "links.toml", root / "links.toml")
    shutil.copy2(TOOL, root / "tools/harness-links")
    shutil.copytree(TOOL.parent / "home_links", root / "tools/home_links", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for path in ("agents", "harnesses/claude"):
        shutil.copytree(CHECKOUT / path, root / path, dirs_exist_ok=True, symlinks=True)
    data = tomllib.loads((root / "links.toml").read_text())
    for target in data["harness"]["claude"]["links"].values():
        if target.startswith("local/"):
            (root / target).parent.mkdir(parents=True, exist_ok=True)
            (root / target).write_text("{}\n")
    bin_dir = home / ".test-bin"
    bin_dir.mkdir()
    marker = tmp_path / "tasks-called"
    (bin_dir / "tasks").write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    (bin_dir / "tasks").chmod(0o755)
    result = link(root, home)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()


def guild_host(tmp_path):
    home = tmp_path / "home"
    for rel in (".claude", ".codex", ".pi/agent", ".gemini/antigravity-cli", ".gemini/config"):
        (home / rel).mkdir(parents=True)
    clone = fresh_clone(tmp_path, home)
    stage_project_targets(clone / "examples/links.guild.toml", tmp_path, home)
    return clone, home


def render_overlay_toml(data):
    lines = []
    for section in ("required", "retired"):
        entries = data.get(section, {})
        if entries:
            lines.append(f"[{section}]")
            lines.extend(f"{json.dumps(k)} = {json.dumps(v)}" for k, v in entries.items())
    for name, group in data.get("harness", {}).items():
        if "home" in group:
            lines.append(f"[harness.{name}]")
            lines.append(f'home = {json.dumps(group["home"])}')
        if "links" in group:
            lines.append(f"[harness.{name}.links]")
            lines.extend(f"{json.dumps(k)} = {json.dumps(v)}" for k, v in group["links"].items())
    return "\n".join(lines) + "\n"


def test_guild_overlay_converges_fresh_host_with_agy_plugin_link(tmp_path):
    clone, home = guild_host(tmp_path)
    shutil.copy2(clone / "examples/links.guild.toml", clone / "local/links.toml")

    preview = link(clone, home)
    assert preview.returncode == 0, preview.stderr
    plan_states = states(preview)
    assert plan_states["~/.gemini/config/plugins/lore-instructions"] == "create"
    assert plan_states["~/.gemini/config/AGENTS.md"] == "ok"

    applied = link(clone, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    plugin_link = home / ".gemini/config/plugins/lore-instructions"
    assert plugin_link.is_symlink()
    assert plugin_link.resolve() == (tmp_path / "lore/instructions/homes/agy").resolve()
    retired_agents = home / ".gemini/config/AGENTS.md"
    assert not retired_agents.exists() and not retired_agents.is_symlink()
    assert link(clone, home, "--check").returncode == 0


def test_guild_overlay_migrates_owned_agy_agents_link_to_plugin_link(tmp_path):
    clone, home = guild_host(tmp_path)
    guild = tomllib.loads((clone / "examples/links.guild.toml").read_text())
    prior = {
        "required": dict(guild.get("required", {})),
        "harness": {
            **{k: dict(v) for k, v in guild.get("harness", {}).items()},
            "agy-config": {"links": {"AGENTS.md": "lore:instructions/AGENTS.md"}},
        },
        "retired": {k: v for k, v in guild.get("retired", {}).items()
                    if k != "~/.gemini/config/AGENTS.md"},
    }
    overlay(clone, render_overlay_toml(prior))
    prior_apply = link(clone, home, "--apply")
    assert prior_apply.returncode == 0, prior_apply.stderr
    assert (home / ".gemini/config/AGENTS.md").resolve() == (tmp_path / "lore/instructions/AGENTS.md").resolve()
    assert link(clone, home, "--check").returncode == 0

    shutil.copy2(clone / "examples/links.guild.toml", clone / "local/links.toml")
    preview = link(clone, home)
    assert preview.returncode == 0, preview.stderr
    changes = {path: st for path, st in states(preview).items() if st != "ok"}
    assert changes == {
        "~/.gemini/config/plugins/lore-instructions": "create",
        "~/.gemini/config/AGENTS.md": "remove",
    }
    assert link(clone, home, "--check").returncode == 1

    applied = link(clone, home, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert (home / ".gemini/config/plugins/lore-instructions").resolve() == (
        tmp_path / "lore/instructions/homes/agy"
    ).resolve()
    assert not (home / ".gemini/config/AGENTS.md").exists()
    assert not (home / ".gemini/config/AGENTS.md").is_symlink()
    assert link(clone, home, "--check").returncode == 0


def test_guild_overlay_refuses_foreign_agy_agents_link(tmp_path):
    clone, home = guild_host(tmp_path)
    foreign = tmp_path / "foreign-agents.md"
    foreign.write_text("# custom\n")
    (home / ".gemini/config/AGENTS.md").symlink_to(foreign)
    shutil.copy2(clone / "examples/links.guild.toml", clone / "local/links.toml")

    preview = link(clone, home)
    assert preview.returncode == 1
    assert states(preview)["~/.gemini/config/AGENTS.md"] == "refuse"

    applied = link(clone, home, "--apply")
    assert applied.returncode == 1
    assert os.readlink(home / ".gemini/config/AGENTS.md") == str(foreign)
    assert not (home / ".gemini/config/plugins/lore-instructions").exists()
