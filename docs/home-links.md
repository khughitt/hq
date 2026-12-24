# Home links

Type: guide, data model; document types 1. The links.toml format is currently
unversioned. This covers home routing and adoption by tools/harness-links, and
[adding a harness](runbooks/adding-a-harness.md) is the integration checklist.

## Operator configs in local/

`just setup` makes `local/` its own git repository (its commit hook is
`.githooks/local/pre-commit`) and copies each file under `examples/harnesses/` to
`local/harnesses/<same path>` where that path is absent; it never overwrites. While
`local/render.toml` is absent, it renders the seeded route table
(`local/harnesses/hook-routes.toml`) into a staging copy and installs only outputs that are
new or still equal to their example, so the Claude settings and the Codex and agy
`hooks.json` files exist before the first `just link --apply`. An output you have edited is
left as it is, with the command that renders it. `local/render.toml` records the home and
the launch path (`@HQ@` in the route table) the outputs were rendered for.

The tracked `links.toml` targets only files in this checkout, so `just setup`, `just link`
and `just link-check` need git, Python 3.11+ and `just`, and no tasks registry. An optional
`local/links.toml` adds links; `examples/links.guild.toml` links lore's instructions and the
tasks skills through the tasks registry (copy it to `local/links.toml` to opt in). A path
declared in both files is an error. `just check-local` checks the live operator state: the
render record, the links, the hook files against the route table, the installed host, and
`local/tests` when present.

## Preview, apply and verify

For the maintainer's deployment, run from the main checkout:

```sh
just link
just link-check
just link --apply
```

The first reports planned changes; the second fails on drift; the third applies
only after checking every applicable target and refusing conflicting entries.
Applying changes a live host and needs the authorization for that operation.
The tool refuses linked worktrees: temporary paths must never become home targets.

Required entries apply on every host. A harness group applies only if its home is
a real directory, so an absent work home does not require its private settings.
An applicable target must already exist; setup is not a private-settings generator.
Missing local/ inputs require the named setup-created directory or a copy of the
private file from a configured host.

## Manifest records

| Table or field | Meaning |
| --- | --- |
| directories | Home path -> former target within hq; convert only a link still owned by that declaration into a real directory before installing children |
| required | Home path -> target; applies without a harness-home condition |
| harness.NAME.home | Real harness home whose presence activates that group's links |
| harness.NAME.links | Home-relative link name -> target |
| harness.NAME.adopt | Optional list of links allowed to adopt a regular settings file; each must also be declared in links |
| harness.NAME.anchors | Optional list of other declared home links into hq proving ownership; default is the group's non-adopted links |
| retired | Home path -> former target; remove only a matching owned link |

Home paths expand the user's home syntax. Targets are checkout-relative, or
PREFIX:relative/path under the project's code checkout, as `tasks resolve PREFIX` gives
it. That covers a project whose records are on another host, which this host does not
register. An unknown or broken project stops the run by name. Target paths cannot
be absolute or contain parent traversal. Directory-conversion targets and adopted
settings must belong to this hq checkout; another owner's settings are not adopted.

An anchor must be a different non-adopted declared link into hq. An adopt list
requires at least one anchor. Duplicate managed paths, managed links containing
other managed homes/entries, homes that are managed links, parent traversal and
an entry declared both live and retired are refused. The tool does not impose a
blanket rule on unmanaged home files; undeclared paths remain untouched.

## Ownership and first-run adoption

An ok link matches its immediate declared target, permitting aliases in parent
directories. Reaching the right file through an obsolete intermediate skill link
is drift. Foreign directory links cannot be converted, and real files/directories
are refused except for explicitly adopted regular settings files.

When one anchor already points into hq, an agy settings file that replaced its
home symlink is an owned detached save. Apply copies the file whole over its target
under `local/` and restores the link; `tools/harness-links --heal` does only that, and
is what `harness-state-refresh` runs from the harness hooks. With no anchor into this
checkout the file is left as it is, with the reason on stderr. A JSON file that does
not parse (a save in progress) is never adopted.

Before any anchor exists, a first-run file can be adopted only if the same apply
would create every anchor, with nothing already at those paths, agy is not running,
and the target is absent or still byte-equal to the example it was seeded from
(`examples/harnesses/agy/settings.json`). The file is then adopted whole. A target
holding other settings refuses the whole apply with both files intact: merge them by
hand, then rerun. Never delete settings to make link-check green.

## Codex developer instructions

`developer_instructions` in `local/harnesses/codex/config.toml` holds lore's long-wait rule
(`rule:369c00284c7e47028337d6e8c06e41e7`). gpt-6-astra controllers follow it there and
not from `AGENTS.md` alone (lore-756d5f). `tools/codex-instructions` renders the rule
from lore's assembled `instructions/AGENTS.md`, checking its manifest hashes, and writes
it as one line. `just codex-instructions` regenerates the values in `local/harnesses/codex/`.
With `codex_instructions = true` in `local/checks.toml` (it reads lore through the tasks
registry), `local/`'s pre-commit refuses a staged config whose value is not the current rule,
and `just check-local` reports a stale live config behind `~/.codex` or `~/.codex-work`.
Each change to a live value alters every Codex session's instructions and needs the
user's approval at that moment. With the homes linked, writes to the operator's configs
take effect directly. From main, `tools/codex-instructions write-live` writes only the
config behind `~/.codex-work`. If the work config lacks a top-level
`developer_instructions` line, it first needs
`developer_instructions = ""` added above its first table, because the writer only replaces it.

## Diagnosis

A refused entry prevents apply. Read the named path and owner mismatch first.
An absent owner checkout requires registration/availability through tasks; a
missing private work file requires its private source. A foreign anchor or changed
real directory is a manual ownership decision, not permission to overwrite it.

On a new host initialize required owner submodules, create the real harness homes,
then apply declared links before launching a harness that writes first-run files.
After a manifest change, convergence is checked on each host that applies it.
Settings, hooks and session tools target hq; instructions/profiles/general skills
and task/flow skills target their registered owners directly.

## Current home groups

Claude Code and Codex have personal and work homes. The work Claude Code settings
live in local/ (local/harnesses/claude/work/settings.json). Both Claude Code homes declare
the same owner targets for flow, session-logs, curate-tasks, scope, tasks and quick-add.
The shared directory and personal Claude home also serve curate-code and curate-docs.
The work Codex config.toml stays private under local/. Agy's settings home
is .gemini/antigravity-cli and its hook/skill/plugin home is .gemini/config; both are one
session-store integration, not personal/work session adapters. Its skills.json
uses a relative path to .agents/skills because agy does not expand home syntax
in that file. In the guild overlay, agy receives lore's instructions as a plugin link
(.gemini/config/plugins/lore-instructions -> lore:instructions/homes/agy), retiring
.gemini/config/AGENTS.md (which agy truncates at 24,000 bytes), rather than as links
under .gemini/config/rules (agy skips symlinked rule files and a symlinked rules
directory, while it follows a symlinked plugin directory). Pi reads .agents/skills
natively. The OpenCode group activates only when its declared .config/opencode.local
home exists.

External Ponytail defaults live in external/ponytail/config.json with defaultMode
off: skills are available without automatic session/worker footer injection.
Installed plugin caches stay harness-managed rather than becoming hq inputs.
