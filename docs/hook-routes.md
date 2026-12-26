# Hook routes

Type: guide, data model; document types 1. The route table is currently unversioned;
the subscriber files it renders use relay's schema 2 or 3 (`subscriber_schema`). This
covers the route table, its render and checks, proposed cutovers, the composition a render
records, the measurement manifests built from it, and qualification.
[Hook cutovers](hook-cutovers.md) holds the operator's live compositions and their
rollback, [home links](home-links.md) the homes the rendered files serve, and the
[relay runbook](runbooks/relay-runtime.md) runtime installation.

An operator's route table, `local/harnesses/hook-routes.toml`, declares their Claude
Code, Codex and agy hook wiring, pi's relay extension and relay subscriber templates; `tools/hook_routes/`
renders it into the files under `local/` that the homes link to. `just setup` seeds the
table from `examples/harnesses/hook-routes.toml`: native lines only (turn-pause and the
agy settings heal, routed through the `~/.local/bin/` launchers `links.toml` declares),
no relay. `@HQ@` in a custom table command expands to the checkout recorded with the home
in `local/render.toml`, and the argument `PATH=@SEARCH_PATH@` in a native command to the
table's `search_path` for that home, quoted as one word. Every command takes `--table PATH` and
`--launch PATH` to override those. The sections below on relay routes, qualification and
cutovers describe a richer table, such as the frozen operator composition the tests use
(`tools/fixtures/hook-routes/`).

| Table | Fields |
| --- | --- |
| `homes` | Each home names its harness, repository-relative settings path and ordered bindings. Each binding names an event, an optional matcher and its ordered lines. An agy binding takes a matcher only on `PreToolUse` and `PostToolUse`; agy applies none elsewhere, so the table refuses one. |
| Lines | Each names its policies and any harness timeout in seconds. A native line names its literal command. A relay line names a runtime, subscriber file and outer budget in milliseconds. `relay_event` supplies a distinct relay event argument when needed, and `relay_kind` records the expected selector kind. A Claude `AskUserQuestion` `ask` line (`ask = true`, optional `handback = true` on `PreToolUse`) names its runtime and timeout and renders `relay ask`. |
| `states` | Policy defaults. A line's `states` map can replace a policy's metadata for that binding. Native routes name an owner and reason. Existing relay routes name an owner and the grant for the current deployment. Relay routes cite qualification `records`. Ask routes name an owner and `@<version>` capability `evidence`. `activation` names the user grant task note that made a former target live. |
| `runtimes` | Each version names the command, runtime script and relay commit in that runtime's lock. `subscriber_schema` is the subscriber file schema that relay reads, 2 by default or 3. |
| `search_path` | The host's ordered command directories, each starting with `/` or `~/`. Every file whose runtime reads schema 3 is rendered with it, and needs it nonempty. |
| `subscribers` | Each subscriber names its policy, role, argv and `timeoutMs`. Observers can declare a registry and event-specific `privateFields`. A guard can declare a `purpose`, which relay's addressed presenters need (`addressed-delivery`); `privateFields = []` renders as an explicit empty list, which the mid-turn presenter also needs. |
| `subscriber_files` | Each file names a runtime for digest addressing or a literal deployed path, a repository-relative template output and ordered named selections. A selection can carry `harnesses`, `kinds`, `tools` and `nativeEvents` filters, and an `argv` that replaces the subscriber's own command in that file only, for files that must run one subscriber differently. Render, preflight, path checks, donor status and equivalence all read the replaced command. A file declared by path renders schema 2, so it cannot serve a schema-3 runtime. `reconciliation_file` names the file the standalone relay reconciles through, in the schema its pin reads. |
| `extensions` | Optional; `pi` is the only name. `[extensions.pi]` names a `runtime`, a `subscriber_file` of that runtime, an `output`, and the `owner` and `grant` of its deployment ([pi's extension](#pis-extension)). |
| `target_files` | New compositions name a runtime version and ordered subscriber selections. `reconciliation_next` selects a target composition for reconciliation. |
| `removals` | Each retirement names a subscriber and the authorizing owner task. Move every binding whose file contains that subscriber, and move reconciliation if it uses the file. |
| `rollback_bases` | Retained subscriber file names and literal commands that still count as donor references. |

Run `tools/hook-routes render [--home PATH]` to rewrite the operator's hook files and
subscriber templates under `local/` and the render record. The renderer uses the supplied home
or the current home for `~/` paths in relay command lines. Native commands keep
their literal paths, and subscriber argv uses the template's `@HOME@` placeholder.
Rendering Claude Code settings replaces only the top-level `hooks` value and
preserves the surrounding bytes. Codex and agy hooks and the subscriber template
are whole-file renders, and so is `harnesses/composition.json`, the record of what the
settings wire ([composition and measurement manifests](#composition-and-measurement-manifests)).

A file renders in the schema its runtime reads: `{"schema": 2, "subscribers": …}`, or
`{"schema": 3, "searchPath": …, "subscribers": …}` with `search_path` in it, placeholders
and all. The list must be one relay accepts once this home is expanded (distinct,
normalized, without `:`), and the table is refused otherwise. v0.16.0, the
Claude Code and agy hook runtime and the standalone pin, and v0.13.0, the Codex hook runtime,
read schema 3, so every subscriber file in the live table holds the list. The
user confirms the list at the activation that first uses it; a later edit changes the
digest of each file that holds it, and so needs a new deployment and new qualification of
its routes.

Run `tools/hook-routes check` to validate the table and compare the rendered files with
the render for the current home. It compares Claude Code's parsed hook values by event and
checks the other files byte for byte. Exit status 1 names the drift or table error on
stderr. `local/`'s pre-commit runs it over the staged copies; `just check-local` runs it,
with `preflight`, against the live home. `tools/hook-routes validate` validates a table
and renders it in memory without comparing outputs; `--no-checkout-paths` also refuses
checkout paths in hook bindings, subscribers, and companion `statusLine` settings (hq's
pre-commit runs `validate --no-checkout-paths` on the example table). `tools/hook-routes verify-live` compares the render with the files the home
links resolve to and the subscriber files deployed under `~/.config/relay`. It also reports an
extension's wrapper whose home link is undeclared, unreadable or serves another file.

## pi's extension

pi has no hook settings: one extension binds every event relay forwards for it, so
`[extensions.pi]` has no per-event lines.

```toml
[extensions.pi]
runtime = "v0.16.0"
subscriber_file = "pi-v0.16.0"
output = "harnesses/pi/relay.json"
owner = "hq-9e76fd"
grant = "hq-9e76fd:pi-activation"
```

It renders `{"node": …, "package": …, "subscribersPath": …}`: the runtime's command, its
package directory and the digest-addressed subscriber file, all absolute. The tracked wrapper
`harnesses/pi/extensions/relay.ts` reads that file as `relay.json` in pi's agent directory
(`PI_CODING_AGENT_DIR` or `~/.pi/agent`) and calls the named package's `bind` with its own
`bin/relay.js`, so binding, binary and file always come from one release. The operator's
`local/links.toml` links both, since a checkout without relay has no `relay.json`:

```toml
[harness.pi.links]
"extensions/relay.ts" = "harnesses/pi/extensions/relay.ts"
"relay.json" = "local/harnesses/pi/relay.json"
```

A missing or invalid `relay.json`, or an absent package, stops pi with an error naming the
file; `pi -ne` starts pi without extensions. A missing subscriber file does not: each hook
fails and relay logs it to `pi-extension.log` in its state directory. So run `deploy live`
before a render that names a new file goes live. A running pi keeps what it loaded until
`/reload` or a restart.

The table's checks treat the extension as one relay line per forwarded event
(`extensions.pi:session_start[0]` and so on), each with relay's fixed five-second lifetime and
the state `existing` under the declared owner and grant. So `check`, `deploy live`,
`verify-live`, `status` and `preflight` cover it like any relay line, and preflight asks the
pinned relay to admit the file for all six events. Five seconds fit one observer of at most
584 ms. A candidate slice cannot change an extension.

## Proposed cutovers

Add an optional `next` list of lines inside a binding. The target uses those
lines for the binding and uses live lines everywhere else. An empty `next`
removes the binding's lines. To introduce a new binding, declare it with an empty
live `lines` list and put the new lines in `next`. A target line can point at
a named `target_files` composition. Use fresh names so a candidate can leave
the live runtime and file untouched.

`check` checks current and effective target policy paths independently. Every
live policy keeps a target path for the same home, event and matcher, unless a
named removal retires its subscribers or a route drop ends it. A built-in relay
policy (`relay-hooks`, `relay-provenance`) has no subscriber to retire: an entry in
`route_drops` (`{ home, event, policy, owner }`, owner a task id holding the ruling)
lets the target end that policy's route on one home's event. `check` refuses a drop
without an owner, of a policy that is not built in, listed twice, naming no live
route, or whose target still routes the policy. A policy can move to another group for
that event and matcher. The two literal Claude Notification matchers are disjoint.
SessionStart matchers made only of `startup`, `resume`, `clear` and `compact` are compared
as sets, so they overlap only when they share a source. Any other pair of matchers counts
as overlapping, and a policy on both is rejected.

Relay owns event projection. The shipped relay lines declare the built-in and
subscriber policies observed with the pinned runtime and record their expected
`relay_kind`. The cutover check uses that kind and the file's selectors to
preserve current subscribers, including their tool coverage. When the kind is
undeclared, the static check uses explicit policy membership and native-event
selectors as evidence and requires preserved selector coverage for known entries.
Reconciliation keeps current reconcile-capable observers and covers newly added
observers in the effective target, accounting for authorized removals.
Repository path checks cover every stored subscriber argv. Each file uses
the binding-level states for policies declared on it, and the policy default
for stored entries without a binding state on that file.

`tools/hook-routes render next --out DIR` renders the target review files to a new
or empty directory. The candidate compositions expand HOME before hashing, and
their settings commands point at
`~/.config/relay/<version>-<sha256-prefix>/relay/subscribers.json`. The output
contains those exact deployed JSON bytes under
`<version>-<sha256-prefix>/relay/subscribers.json`. The prefix has 12 hex digits.

`tools/hook-routes render candidate FILE --out DIR` renders a TOML slice for
qualification before records exist. It starts from the live routes and applies
the slice's own targets. It inherits subscriber definitions used by the
live files and those referenced by the slice. The slice can add `runtimes`, `subscribers` and
`target_files`, and can name `reconciliation_next`, `removals` and `route_drops`. Each
`[[moves]]` entry has a `home`, the zero-based `binding` index in that home's
ordered array, and replacement `lines` using the same syntax as `next`. For example,
a slice that moves a Codex Stop binding to a new native command can contain

```toml
[[moves]]
home = "codex"
binding = 11
lines = [{ policies = ["claim-guard"], command = "claim-stop" }]
```

The candidate render checks the route structure and writes `manifest.json` with
`kind = "candidate"` and each output file's full SHA-256.

## Composition and measurement manifests

`render` writes `harnesses/composition.json` beside the settings it renders: schema 1, and for
each home its harness, settings path and bindings. Each line records its policies, command and
timeout. A relay line also records its runtime, relay commit, event argument, the digest and
address of its subscriber file, its outer budget and the subscribers that line selects, in file
order, each with its name, policy, role, purpose and tools. The settings hook tables are built
from the same value, so the two cannot disagree, and `check` compares the file byte for byte
like the other outputs. Every operator commit therefore records what it wired, and a later
reader needs neither that commit's table syntax nor relay's selector rules. The review
directories of `render next` and `render candidate` do not hold the file, and pi's extension,
which is no home, is not described.

`tools/hook-routes manifests --home NAME --event EVENT… --baseline COMMIT [--next | --candidate
FILE] --tools RELAY --relay CHECKOUT --version V --out DIR` writes the bundle relay's latency
runner times for those route keys of one home. The baseline is the composition recorded at
`COMMIT` of the operator repository. The candidate is the live table, its proposed cutover
(`--next`) or a slice (`--candidate`), so the same command serves a change before it is
activated and one that is already live. `RELAY` is a relay checkout that holds
`scripts/hook-qualification`, `CHECKOUT` a checkout of the candidate's relay commit, `V` the
harness version the measurement records, and `DIR` must not exist. The command prints one
`sha256  file` line for each `<event>-set.json` and `<event>-workload.json` it writes, then a
`#` line for each route timed at the wider outer budget described below. The
directory also holds relay's prepared fixture, `settings-snapshot.json` (the baseline's settings
file) and a copy of each installed relay the baseline runs, so it is used where it was written.
[Hook cutovers](hook-cutovers.md#measuring-a-change) has the route from there to a build entry.

A baseline commit is refused when it has no composition file, or when the hook table of its
settings file is not the one its composition gives: the manifests would describe something that
never ran. The first usable baseline is the first operator commit that carries the file.

A manifest is described from the two compositions alone, for each matcher value of the event:

- A policy both sides run natively is a retained branch, named by the policies of its line. A
  policy only the candidate runs natively is a candidate branch.
- A native line is one command on both sides. A candidate that splits a retained line, joins
  two, or adds new work to one is refused: its manifest would time another number of commands.
- A policy that moves from a native line into relay is one migrating branch for each candidate
  subscriber with that policy.
- A baseline subscriber pairs with the candidate's subscriber of the same name, or else of the
  same policy and role.
- A candidate subscriber with no counterpart is a declared notice or observer. A new guard
  whose `purpose` is `addressed-delivery` is the manifest's candidate-only addition. Any other
  new guard, and work the baseline runs and the candidate does not, is refused.
- relay's built-in policies start no subscriber and are left out.
- Matcher values whose lines are the same before and after share a manifest. Any other value
  gets its own, which names it as `case`. A value the candidate does not relay has none.
- Where the baseline relays only some values, the manifests list them, and an unrelayed group
  gets one manifest for each of its values: a manifest that names no value is read as relayed.
  A baseline that relays a named value and not the invocations no matcher names is refused,
  since nothing in a manifest can say so.

What a manifest may say is relay's decision. Each description goes to relay's own manifest
validator before anything is written, and the writer then runs every check relay's runner makes
of a manifest and its fixture configurations; a refusal is reported in relay's words, and hq
keeps none of those rules. The writer also refuses when the subscriber file the baseline runs
no longer has the recorded digest, when a relay selects other subscribers from a file than the
composition recorded, and when the candidate's file is not schema 3. The workload is relay's
own, copied unchanged; only a route whose fixture subscribers the candidate does not admit
within the workload's outer budget gets a copy with a 30000 ms budget, every bound unchanged,
and the command prints a `#` line that names the route. relay's runbook names that budget for
six-subscriber Claude Code SessionStart routes only. hq keeps no copy of that route rule: it
asks the candidate relay's own budget check, so any route that check refuses at the workload's
budget is timed at the wider one, and the printed line is where that shows.

relay's `wiring.mjs` checks a set against the baseline's installed relay and subscriber file.
It stops at a manifest whose baseline relays nothing, so a set that holds one, such as an event
the deployment relays for some matcher values only, is timed without that check.

## Status

- `tools/hook-routes status` prints one JSON row per policy path, with its current
  state, target metadata for pending changes, and recorded grants and evidence.
- `tools/hook-routes status --donor PATH` lists live bindings, subscriber file
  contents, reconciliation and rollback bases that name the
  donor. A binding counts as a caller when its file contains the donor, even
  when its filters would skip the donor on that event.
- `tools/hook-routes status --changed-codex-entries --base REF` compares the live
  render with the two Codex hooks files at the specified Git ref. It lists
  changed, shifted and removed command positions using the deployed home links
  declared in `links.toml`, with the event in `snake_case` and zero-based group
  and hook indexes.

## Qualification and host checks

Two files per harness in `local/harnesses/qualification/` hold the committed evidence:

- `<harness>.json` is copied unchanged from relay's main branch. It holds contract blocks, keyed
  by harness version and session mode, and relay's release entries: failure and cleanup for a
  relay commit, naming no composition (`configDigest` null).
- `<harness>.build.json` is hq's: `{"schema": 1, "harness": …, "entries": [{"source": …, "entry":
  …}]}`. Each `entry` is a build entry in relay's schema, keyed by relay commit, subscriber digest
  and platform. Its `source` is `{"relay": <commit>}` for an entry copied from relay's record, or
  `{"task": <id>, "tools": <commit>}` for one hq measured, naming the relay commit its runner and
  judge ran from.

`tools/hook_routes/records.py` joins them into the one schema-2 HookQualification record relay
reads: relay's file, with the build entries of both. A release entry is left out, since it matches no
installation. An entry both files hold is used once when equal. When two entries for one relay
commit, digest and platform differ, or the build file is missing, every route on that harness is
refused with the reason.

For each `relay` state and target, `check` composes the record of the harness, which the state names
as `<harness>.json`. It calls the binding's installed relay
package and checks that the hook runs the helper's Node executable and the package's declared
bin, version and locked commit. It checks the digest-addressed path
and SHA-256 of the rendered subscriber bytes, and the binding's selector
coverage against relay's adapter. The binding's relay validates the complete subscriber file
and budget and names the routes (event, role, outer budget) the binding installs. The
standalone pin's relay then admits those routes against the record merged with the shared
observations file beside it (`<harness>.observations.json`, which only the platform's probing
host writes; an absent file adds nothing) and then with the host contract store (relay's state
directory, `RELAY_STATE_DIR` or `$XDG_STATE_HOME/relay`, then `qualification/<harness>.json`),
once in each session mode the binding serves: hq's
`interactive` and `non-interactive`, relay's `interactive` and `print`. A mode relay refuses
is a `qualification` finding. A route relay admits on checks carried from an earlier harness
version is a `qualification-carried` finding, which is reported but fails no check; it stays
until the probing host's contract probe observes the installed version and the promoted
observations file reaches this checkout. A fail-closed Stop route is refused until then, because
it needs `retryFlag` observed at the installed version. The rendered harness timeout
must cover the relay outer budget.
If the harness, native event and tool filters leave a qualified file entry
possible, both `check` and `status` verify the binding's selection against its
pinned relay. A missing or incorrect `relay_kind` cannot hide a selected policy.
Bindings whose qualified entries are all excluded by those filters and which
declare only existing policies need no installed relay for static checking.
Static checks admit the newest version with a cell observed `passed` or `drift` on the platform,
across the record, the shared observations file and the host store; a newer block of `unknown`
cells does not move it. Host version
probes run in `preflight` and in the default `status` report for qualified routes, which
admit the installed version.

- `tools/hook-routes build-entry --home NAME --relay-commit SHA --judge FILE… --evidence FILE
  --tools SHA --task ID` writes the build entry of a composition hq measured into
  `<harness>.build.json`. The composition is the subscriber file the home runs for the
  measured events on that relay commit, in its proposed cutover where a binding has a `next`.
  Events on different files need an entry each. `--judge` takes the outputs of
  relay's `judge.mjs`, one per event and case. They name the event, case and relay commit but not
  the composition, so make sure they timed the one the table names. An output that names no case
  counts for every value of the binding's matcher that no other output names, such as `startup` and
  `resume` beside a `clear` output. Under a binding that matches everything it counts for `all`,
  or for `other` when another group on the event names a value: that value needs its own output.
  `--evidence` is JSON with one row per measured route:

  ```json
  {"SessionStart:notice": {"policyEquivalence": ["…"], "latencyRuling": {"clear": "…"}}}
  ```

  `policyEquivalence` holds the evidence lines and is left out for a `registry` route.
  `latencyRuling` quotes, for each case that missed a bound, the user's acceptance of it. A missed
  case without one is refused, and so is a ruling for a case that missed nothing. An incomplete,
  inconclusive or unsound measurement, and one timed above the binding's budget, is refused either
  way. Failure and cleanup come from relay's release entry for the commit; the command stops when
  the copied record has none, or when it did not pass. Relay's parser checks the entry before it
  is written. Repeating the command changes nothing. A different result for the same composition is
  refused until the held entry is removed.
- `tools/hook-routes deploy live` installs the subscriber files used by live
  bindings and reconciliation. For a file that names a runtime, render and
  deploy use the same version and expanded-byte digest in its address.
  Files have mode 0600 and relay config directories have mode 0700.
  Repeating the deployment keeps identical files and refuses different content.
- `tools/hook-routes deploy next DIR` checks the review directory from
  `render next` against the effective target for this home and installs its
  new digest-addressed subscriber files. The review compares Claude’s top-level
  `hooks` value, so a local model or effort pick can change. Every other output
  must match byte for byte. The frozen directory stays intact. The live legacy base stays available
  for rollback.
- `tools/hook-routes preflight [--next DIR]` resolves the commands, checks the
  installed runtimes, budgets and subscriber selections, and reads the deployed
  subscriber bytes. Live preflight first checks the checked-in hooks and template
  against the current home's render. Each consuming runtime loads the deployed file through relay's
  public config reader, including the standalone pin for reconciliation. Preflight
  checks the interpreter and script or observer behind the shipped `env` wrappers.
  Commands are looked up on the caller's `PATH`, except that a schema-3 file's subscribers
  are looked up as relay does, only in `search_path`: the first directory that holds the command decides
  (`unusable-command` when it is not an executable regular file), and the interpreter an
  `#!/usr/bin/env` script names must be found there too, for the command itself and for the
  absolute script an `env` wrapper runs. Existing
  routes also undergo the host selection check. With
  `--next` it checks the review directory and the live relay selections that the
  cutover relies on for subscriber retention. A qualified binding needs
  a successful harness version probe and relay's admission of that version in both
  modes. Preflight exits 1 on a finding other than `qualification-carried`.
- `tools/hook-routes reconcile-base` prints the live reconciliation file's XDG
  config base. `just relay-reap` appends `/relay/subscribers.json` and passes the
  absolute file with `--subscribers`, leaving `XDG_CONFIG_HOME` untouched. Selector
  failure stops the recipe before Relay starts.
- Switch only when the standalone pin accepts `reap --subscribers` and the selected
  `reconciliation_file` omits `familiar-opencode`. Preserve earlier deployed bytes.
  Roll back the recipe, pin and file selection together. Keep passing both `configDir`
  and `subscribersPath` to the API reader until the older runtimes retire.
