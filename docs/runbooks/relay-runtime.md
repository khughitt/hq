# Pinned relay runtime

Type: guide; document types 1. Install, upgrade and recover the pinned standalone
runtime and hook images. See [home links](../home-links.md) for launcher ownership
and [capabilities](../harness-capabilities.md) for native/adapter/policy boundaries.
[Hook routes](../hook-routes.md) covers the route table that selects each hook's runtime.

`relay/package.json` selects v0.16.0; `relay/package-lock.json` fixes its commit to
`9d3afaf805dba40fa76f03876929f172c692345d`. The declared home launcher resolves to
`relay/bin/relay`, which reads that pin and runs the versioned installation under
`$HOME/.local/share/relay/` (falling back to the account's passwd home when
`HOME` is overridden and `RELAY_INSTALL_ROOT` is unset). Node and npm come from `/usr/bin`.

For a standalone launcher upgrade, after approval for the live rollout, run
`just relay-install` and `tools/hook-routes deploy live` from the reviewed checkout, then
`tools/hook-routes preflight`, all before merging its pin into main. This installs the new
runtime in its stable versioned directory, and any reconciliation file it needs, before the
home launcher selects them. Resolve `command -v relay`, inspect `readlink -f` of that path,
and check `relay --version` after merging. Never point the home launcher at a worktree.

Every other host that shares this checkout selects the merged pin as soon as it syncs, and
its launcher exits 127 until that version is installed there. Those hosts cannot see this
host's worktrees, so on each of them run `just relay-install`, `just relay-subscribers` and
`tools/hook-routes preflight` in the main checkout right after the merge syncs. Merge
before an unreachable host can do that only with approval that names it.

On each host, `just relay-subscribers` runs `tools/hook-routes deploy live`.
It installs each subscriber file named by the live route table and its reconciliation
file. Each file's base is `~/.config/relay/<runtime>-<digest-prefix>`, where the prefix is
the first 12 hex digits of the file's SHA-256, so one host holds several at once
([which runtime each hook uses](#which-runtime-each-hook-uses)). The reconciliation
base is `~/.config/relay/v0.16.0-<digest-prefix>`, a file of its own that holds every familiar
observer the hooks reach. Every pin move moves `reconciliation_file` to a file for the
new runtime, and a rollback reverts both together: the file's runtime must equal the pin,
and its base directory is named after that runtime. Different bytes
at an existing destination cause a refusal. A cutover keeps the previous base for
rollback until the user accepts it and confirms its removal: a rollback to v0.15.0 reuses
the retained v0.15.0 installation and its `~/.config/relay/v0.15.0-<digest-prefix>`
reconciliation base. Run `just relay-reap` for reconciliation.
The recipe passes the selected absolute file with `reap --subscribers`. Before
switching, verify that the standalone pin accepts this flag and the selected
`reconciliation_file` has no `familiar-opencode` selector. A pre-flag runtime
requires the previous recipe with its `XDG_CONFIG_HOME` override. Retain that
recipe, pin and file selection together for rollback. Never overwrite a deployed
file to make a new release accept it. A missing file fails explicit reconciliation.
An observer failure can still be diagnostic only. Accept a standalone move on a host when
preflight reports no `runtime`, `deployed-file` or `deployed-digest` finding for the
reconciliation file and reap prints no `SUBSCRIBER_FAILED` line.

Prepare each hook cutover on every host that shares the settings before
requesting activation. Use the exact reviewed revision and install each new
runtime it names with approval. With subscriber deployment authorized, use the
sequence that matches the reviewed table:

- For a proposed `next`, use its frozen `tools/hook-routes render next --out DIR`
  output. From that reviewed revision, run `tools/hook-routes deploy next DIR`
  and `tools/hook-routes preflight --next DIR` against the same output on each host.
- For a reviewed branch that already promotes the target to live bindings, run
  `tools/hook-routes deploy live` and `tools/hook-routes preflight` from that
  exact branch revision on each host before merging it into main. Preflight
  rejects checked-in hooks that would select different paths from that host's render.

Record each host's result. A missing runtime, failed preflight or unreachable host
holds activation. Keep earlier installations and files until rollback is released.
See [hook routes](../hook-routes.md).

Schema 2 resolves each subscriber's `argv[0]` on `PATH` and passes later arguments
literally. A relay that reads schema 3 finds it only in the file's `searchPath`, which hq
renders from `search_path` in `local/harnesses/hook-routes.toml` for a runtime declaring
`subscriber_schema = 3`; that list is also the subscriber's `PATH`. v0.5.0 and v0.6.0 read
schema 2. v0.7.0 through v0.16.0 read schema 3 only.
The Claude Code, agy and reconciliation files run `familiar observe` by name. The Codex files
still use `env` followed by familiar's checkout path, because their qualification covers
those bytes. The ops command guard is retired and no retained
configuration names it.

For an isolated rehearsal, set `RELAY_INSTALL_ROOT` to a private scratch directory
for both `just relay-install` and the worktree's explicit `relay/bin/relay` path.
Use a private, owned mode-0700 `RELAY_STATE_DIR` for every service and CLI command.
The installer override changes the destination; it does not select another pin.

Where an inbox service is configured, inspect `relay-serve.service` and its
`ExecStart` before upgrading. After approval, stop it with
`systemctl --user stop relay-serve.service`, preserve its state directory, select
the new stable runtime in its existing unit, and start it again. Reload the user
manager if the unit changed. Check its journal and configured state path, and
verify that the running service and CLI use the same release. A host without a
configured service needs no unit created or enabled for a CLI upgrade.

Preserve inbox/seq, entries, rejected files and presence. Verify a saved answer
survives the upgrade. Through the selected launcher and an isolated service, post
`relay inbox ask --file PATH`, answer with `relay inbox answer ID ITEM=VALUE
--surface terminal`, then run `relay inbox take ID` twice. The answer must survive
a service restart and repeated take must leave the consumed entry unchanged.
The installed package's docs/runbooks/inbox-service.md describes the envelope
and recovery contract.

Older services can quarantine entries containing take or refusal histories.
Do not downgrade a service against such a store or reset the durable sequence to
undo an upgrade. Keep the store intact and use a release that understands it.

The standalone pin does not rewrite installed hooks: those use absolute runtime
paths, and each harness's hook images move under their own approval. Claude Code's
(`local/harnesses/claude/settings.json`), Codex's (`local/harnesses/codex/hooks.json`,
`local/harnesses/codex/work/hooks.json`) and Antigravity CLI's (`local/harnesses/agy/hooks.json`)
name different runtimes, listed below. Claude Code's SessionStart and PostModelSwitch relay routes carry relay's
built-in task provenance (`TASKS_AGENT`/`TASKS_MODEL`), which replaced ops
`hooks/claude-provenance`; never wire both. In `local/harnesses/agy/hooks.json`, each relay handler
sets `"timeout": 60` paired with `--outer-ms 60000`. The `familiar-agy` observer
times out after 2 s.

### Which runtime each hook uses

Each relay line in the route table selects its own runtime and subscriber file. The
maintainer's live table uses these:

| Hooks | Runtime | Subscriber file |
| --- | --- | --- |
| Claude Code, personal home | v0.16.0 | `claude-v0.16.0` |
| Claude Code, work home | v0.16.0 | `claude-work-v0.16.0` |
| Claude Code `AskUserQuestion`, personal home | v0.7.0 (`relay ask`) | none |
| Codex, personal home | v0.13.0 | `codex-v0.13.0` |
| Codex, work home | v0.13.0 | `codex-work-v0.13.0` |
| agy relay lines | v0.16.0 | `agy-v0.16.0` |
| agy owner bridges | v0.16.0 | none |
| pi extension | v0.16.0 | `pi-v0.16.0` |
| Standalone launcher and reconciliation | v0.16.0 | `reconcile-v0.16.0` |

Read the current selection from the table rather than from a version named in a guide. In
`local/harnesses/hook-routes.toml`, `[runtimes]` gives each version's script and commit, a
line's `runtime` and `subscriber_file` name its pair, `[subscriber_files]` gives each file's
runtime and template, and `reconciliation_file` names the standalone pin's file.
`tools/hook-routes status` lists the routes and their states, and `deploy live` prints the
path of each file it installs or finds in place. The example table hq ships has native hooks
only, so a new operator has no relay runtime to keep for hooks.

Keep every installation and deployed file that a hook image names. Removing one breaks each
hook that still selects it, whatever the standalone pin is.
`local/tests/test_relay_wiring.py` pins the live versions.

### Root retirement

Root retirement assumes one active Codex root per process. TUIs launched with
`--no-daemon`, as the shell aliases for both Codex homes are, satisfy it. A Codex
launched without that flag starts a shared app-server daemon that outlives it, and
sessions hosted there could share its handle and retire each other's rows
(shared-daemon retirement limitation). Look for a running `codex app-server` before a rollout and after it
check that no registry row carries a daemon's pid.

### Qualification and hook images

Three things are easy to confuse:

- **Recorded qualification** is the evidence. The schema-2 records in
  `local/harnesses/qualification/` hold build entries for one relay commit, subscriber
  digest and platform, and contract blocks for one harness version and session mode. The
  shared observations file beside each record and the host's own contract store add to it.
  Some Claude Code and Codex routes have such records.
- **Admission** is the standalone relay's answer on whether that evidence admits each route
  in each session mode. `tools/hook-routes preflight` and the default `status` ask it about
  the harness versions installed on this host. `check` does not look at installed versions:
  it asks about the newest version that has evidence, so a passing `check` says nothing
  about this host. A recorded route can still be refused, for example after a harness
  upgrade, so a record promises no host a passing preflight. See
  [qualification and host checks](../hook-routes.md#qualification-and-host-checks).
- **`relay install`** is relay's own installer. From relay 0.5.0 it writes a dispatch binding
  only for a route its `--qualification` record proves. hq does not use it for its images.

hq renders its hook images from its route table whether or not a route is qualified: a
version move changes only the runtime directory and subscriber file in each relay command (plus any route the move adds or retires, named in its task), and
`local/tests/test_relay_wiring.py`, `tools/test_relay_subscribers.py` and `tools/test_agy_hooks.py`
test bindings against the installed runtime. Before merging, run the
reviewed deployment and preflight sequence above on every host. Record the
prior pairs with the new relay's
`relay pairs --harness <harness> --target <settings>`, and freeze the rollback: the
table edit that restores those pairs, following
[rolling back a cutover](../hook-cutovers.md#rolling-back-a-cutover). The prior runtime and
subscriber files must both still be in place.

Land the images with no Codex process running. Close every session, run
`codex app-server daemon stop` for the personal home (`CODEX_HOME` unset) and
`CODEX_HOME="$HOME/.codex-work" codex app-server daemon stop` for the work home, then
confirm `pgrep -a codex` prints nothing. If the only survivor is
`codex app-server daemon pid-update-loop`, `daemon stop` does not end it once the
daemon itself has exited (`notRunning`), so end that leftover updater with `SIGTERM`
after user confirmation; stop on any other survivor rather than killing it.
Codex then asks to re-trust each changed hook. Review it in each home from a
`--no-daemon` launch with no bypass flag (`--dangerously-bypass-approvals-and-sandbox`,
`--dangerously-bypass-hook-trust`): `codex --no-daemon` for the personal home
(`CODEX_HOME` unset), `cow` for the work home. Codex writes its own trust and nobody
edits trust hashes. The new `[hooks.state]` hashes land in `local/harnesses/codex/config.toml`
and `local/harnesses/codex/work/config.toml`; commit them in `local/` after the review.

A rollback of the images edits the route table as in
[rolling back a cutover](../hook-cutovers.md#rolling-back-a-cutover), with Codex stopped the
same way before the render. The CLI pin and `reconciliation_file` stay where they are.
Codex then asks again, and the same review writes the restored definitions' hashes in both
homes. Commit those `[hooks.state]` hashes in `local/` too.
Restore no trust from a copy: the work file holds other live settings.

### Addressed notices

The one host with an inbox service runs `relay-serve.service` at the standalone pin with
`RELAY_ADDRESSED_ADMISSION=1` and `RELAY_ADDRESSED_NOTICE_ADMISSION=1` in
`~/.config/relay/serve.env`. Its store holds notices, so roll that service back only to
v0.13.0 or later: v0.10.0 and v0.11.0 were seen to quarantine notices, and v0.12.0 was not
tried. To stop new notices without a rollback, set the notice variable to 0 and restart.
No notice presenter is installed. A recipient sees a notice only through
`relay addressed list` or `relay addressed watch`.

### Later gates

Real phone-gate acceptance and home-link changes have their own rollout
gates. Equivalent hosts and profiles using the same
installer and launcher are covered by one end-to-end check; a distinct service or
configuration path needs its own check.

## Contract probe and the probing host

One host per platform runs relay's contract probe: the platform's probing host, chosen by the
operator. It alone keeps the `relay-contract-watch` timer, a relay checkout set up with
`just setup` and lingering. Its watch unit's `@PROMOTE@` names each probed harness's shared
observations file in this checkout's `local/harnesses/qualification/`
(`--promote-to claude-code=<checkout>/local/harnesses/qualification/claude-code.observations.json`,
and the same for `codex`), and each pass promotes the host's contract store into those files.
`local/harnesses/qualification/probing-hosts.json` declares the writer for each harness and
platform by node name (`uname -n`); promotion refuses on any host it does not name, even when the
file is absent, and never edits it. Commit the declaration in `local/` before the unit first
promotes. Moving the probing role is an edit of that file, made while neither host's timer runs.

Every other host runs no probe, no timer and no relay checkout dependencies. Its admission reads
the promoted file once Dropbox delivers it, so after a harness release its preflight and
`status` show `qualification-carried` findings, and a fail-closed Stop route is refused, until
the probing host has installed and probed that version and the file has synced: up to about an
hour for detection, up to 20 minutes per mode for the probe, then the sync, which has no bound
when sync stalls. During that window a drift the probing host has already observed is not yet
enforced on the other host, which refuses new installs of the drifted route only once the file
arrives, and no alarm is raised there. Drift alarms are raised only on the probing host; once the
file has arrived, a drift on another host shows as a `qualification` finding in its preflight. An alarm naming a settings file hq renders
into this checkout clears only once the route is removed from it, never on the probing host's
installed version.
