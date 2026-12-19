# Hook routes

Type: guide, data model; document types 1.

An operator's route table, `local/harnesses/hook-routes.toml`, declares their Claude
Code, Codex and agy hook wiring and relay subscriber templates; `tools/hook_routes/`
renders it into the files under `local/` that the homes link to. `just setup` seeds the
table from `examples/harnesses/hook-routes.toml`: native lines only (turn-pause and the
agy settings heal, routed through the `~/.local/bin/` launchers `links.toml` declares),
no relay. `@HQ@` in a custom table command expands to the checkout recorded with the home
in `local/render.toml`. Every command takes `--table PATH` and
`--launch PATH` to override those. The sections below on relay routes, qualification and
cutovers describe a richer table, such as the frozen operator composition the tests use
(`tools/fixtures/hook-routes/`).

| Table | Fields |
| --- | --- |
| `homes` | Each home names its harness, repository-relative settings path and ordered bindings. Each binding names an event, an optional matcher and its ordered lines. |
| Lines | Each names its policies and any harness timeout in seconds. A native line names its literal command. A relay line names a runtime, subscriber file and outer budget in milliseconds. `relay_event` supplies a distinct relay event argument when needed, and `relay_kind` records the expected selector kind. A Claude `AskUserQuestion` `ask` line (`ask = true`, optional `handback = true` on `PreToolUse`) names its runtime and timeout and renders `relay ask`. An agy bridge line names its transport command, runtime and ordered delegate argv. |
| `states` | Policy defaults. A line's `states` map can replace a policy's metadata for that binding. Native routes name an owner and reason. Existing relay routes name an owner and the grant for the current deployment. Relay routes cite qualification `records`. Ask routes name an owner and `@<version>` capability `evidence`. Bridge routes cite fixture `evidence`. `activation` names the user grant task note that made a former target live. |
| `runtimes` | Each version names the command, runtime script and relay commit in that runtime's lock. `subscriber_schema` is the subscriber file schema that relay reads, 2 by default or 3. |
| `search_path` | The host's ordered command directories, each starting with `/` or `~/`. Every file whose runtime reads schema 3 is rendered with it, and needs it nonempty. |
| `subscribers` | Each subscriber names its policy, role, argv and `timeoutMs`. Observers can declare a registry and event-specific `privateFields`. |
| `subscriber_files` | Each file names a runtime for digest addressing or a literal deployed path, a repository-relative template output and ordered named selections. A selection can carry `harnesses`, `kinds`, `tools` and `nativeEvents` filters. A file declared by path renders schema 2, so it cannot serve a schema-3 runtime. `reconciliation_file` names the file the standalone relay reconciles through, in the schema its pin reads. |
| `target_files` | New compositions name a runtime version and ordered subscriber selections. `reconciliation_next` selects a target composition for reconciliation. |
| `removals` | Each retirement names a subscriber and the authorizing owner task. Move every binding whose file contains that subscriber, and move reconciliation if it uses the file. |
| `rollback_bases` | Retained subscriber file names and literal commands that still count as donor references. |

Run `tools/hook-routes render [--home PATH]` to rewrite the operator's hook files and
subscriber templates under `local/` and the render record. The renderer uses the supplied home
or the current home for `~/` paths in relay command lines. Native commands keep
their literal paths, and subscriber argv uses the template's `@HOME@` placeholder.
Rendering Claude Code settings replaces only the top-level `hooks` value and
preserves the surrounding bytes. Codex and agy hooks and the subscriber template
are whole-file renders.

A file renders in the schema its runtime reads: `{"schema": 2, "subscribers": …}`, or
`{"schema": 3, "searchPath": …, "subscribers": …}` with `search_path` in it, placeholders
and all. The list must be one relay accepts once this home is expanded (distinct,
normalized, without `:`), and the table is refused otherwise. v0.15.0, the
standalone pin, and v0.13.0, the Codex hook runtime, read schema 3, so `reconcile-v0.15.0`,
`codex-v0.13.0` and `codex-work-v0.13.0` hold the list. The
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
links resolve to and the subscriber files deployed under `~/.config/relay`.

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
Overlap involving other matchers is rejected.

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

## Inactive quiet-host candidate

Work with a private snapshot of the operator tree, including its `render.toml`,
route table, settings, hooks and subscriber templates. Use absolute paths, an
empty destination outside the snapshot, and the home and stable launch path
recorded in that snapshot. Keep all outputs private.

```sh
python3 scripts/quiet_host_candidate.py --donor "$DONOR" --out "$OUT" --launch "$TARGET" --home "$HOME_PATH"
tools/hook-routes --table "$OUT/staged/harnesses/hook-routes.toml" --launch "$TARGET" render candidate "$OUT/moves.toml" --home "$HOME_PATH" --out "$CHECK"
diff -qr "$OUT/candidate" "$CHECK"
```

Use a fresh directory for the independent render. Empty bindings in the staged
table leave the original hooks intact. The moves append one separate group per
event to both personal and work homes. Each invokes
`~/.local/bin/quiet-host-guard --harness HARNESS EVENT` with a five-second
timeout. PreToolUse and PostToolUse match `"*"`, as does PostToolUseFailure
on Claude Code only. SessionStart, UserPromptSubmit, SubagentStop and Stop omit
the matcher. Existing groups retain their order. agy and subscriber files stay
unchanged.

`candidate/manifest.json` pins the rendered files. The generator checks that
`promoted/harnesses/hook-routes.toml` gives the same render. Other files under
`promoted/` supply **inputs** to that check. Use only the manifest-listed
outputs as candidate settings. The separate `quiet-host-coverage.toml` leaves
coverage and the Stop backstop off. Rendering neither installs links nor grants
hook trust. Qualification needs the launcher symlink `~/.local/bin/quiet-host-guard -> tools/quiet-host-guard`
inside the private home; `links.toml` stays unchanged until separate rollout authorization.
Rollout and rollback require separate authorization and the native trust
procedure in [the Relay runbook](runbooks/relay-runtime.md).

## Status

- `tools/hook-routes status` prints one JSON row per policy path, with its current
  state, target metadata for pending changes, and recorded grants and evidence.
- `tools/hook-routes status --donor PATH` lists live bindings, subscriber file
  contents, reconciliation, bridge delegates and rollback bases that name the
  donor. A binding counts as a caller when its file contains the donor, even
  when its filters would skip the donor on that event.
- `tools/hook-routes status --changed-codex-entries --base REF` compares the live
  render with the two Codex hooks files at the specified Git ref. It lists
  changed, shifted and removed command positions using the deployed home links
  declared in `links.toml`, with the event in `snake_case` and zero-based group
  and hook indexes.

## Qualification and host checks

For each `relay` state and target, `check` reads the record the state names in
`local/harnesses/qualification/`: one schema-2 HookQualification record per harness, whose
build entries are keyed by relay commit, subscriber digest and platform and whose contract
blocks are keyed by harness version and session mode. It calls the binding's installed relay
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
  checks the interpreter and script or observer behind the shipped `env` wrappers
  and the executables in each agy bridge line’s declared delegate argv. Commands are
  looked up on the caller's `PATH`, except that a schema-3 file's subscribers are looked up
  as relay does, only in `search_path`: the first directory that holds the command decides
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

The bridge can call `relay_runtime.call(package, "project", payload)` with
`harness`, `event`, raw native JSON text in `raw`, `invokingCwd`, `subscriber`
and `registry`. The result is relay's subscriber envelope. The `parse-guard`
operation takes reply text in `output` and returns relay's parsed guard reply.
The SessionStart bridge uses `parse-notice` on each owner's stdout and passes the
ordered contexts to `combine`. Both operations use the v0.6.0 public exports.

An agy SessionStart bridge line supplies the launcher in `command`. The renderer
adds `SessionStart --runtime PACKAGE` and one `--delegate` per declared argv in
order. Duplicate delegate argv are rejected before any owner runs. The bridge
heals detached settings first, then runs each owner on PATH
with its projected envelope and a ten-second timeout. It injects one system
message with the combined context, or replies `{}` when every notice is empty.
A failed owner contributes a diagnostic. If the diagnostic does not fit in the
combined context, the bridge writes the same failure to stderr. A failed profile or event projection
keeps the visible `profile: unresolved` line. SessionStart loads v0.6.0 and calls
`lore hook profile-notice` followed by `mindful notice session-start`.

The agy Stop bridge accepts `Stop --runtime PACKAGE --guard 'tasks hook claim-guard'`.
A Stop bridge line supplies only the launcher in `command`. The renderer derives
the package directory from the declared runtime and the guard argv from the single
entry in `delegates`. The bridge reads up
to 4 MiB of native UTF-8 input, projects it for the guard and gives the owner ten
seconds to reply. On Linux the bridge adopts and reaps any descendants the guard
leaves, including its separately grouped facts reader. An owner denial becomes agy's `continue` with the owner's reason.
An owner allowance becomes `{}`. On a transport failure, agy's own termination
reasons and positive safe-integer refires allow the turn to end. Other failures
produce a one-line `continue` reason. Stop loads v0.5.0 and calls the guard once.
The separate native Stop refresh still heals settings. All three agy relay
bindings use v0.5.0 and the digest-addressed file shared with Claude Code. Reconciliation
selects the same subscribers in `reconcile-v0.15.0`, except the OpenCode one, which v0.15.0
refuses.

The activation reference `hq-a83688:agy-owner-activation` reserves a note on
hq-a83688 for the user's grant. On a candidate branch, the reference alone
conveys no authority. Before merging the candidate, record the grant, ensure
the owner commands and runtimes pass preflight on each host, and close all agy
sessions. Running sessions cache command strings for the retired invocation
forms. To roll back after activation, revert the merge with
`git revert -m 1 <merge>` and restart agy sessions.

## Claude Code donor cutover

The personal Claude Code home's SessionStart and Stop relay lines use the live
`donor-2-shared` subscriber file. Its template is
`local/relay/subscribers.donor-2.template.json`. Its expanded bytes match the frozen donor-2
candidate's `v0.5.0-19b427ac306a/relay/subscribers.json`. The native ops and lore
SessionStart lines and the native Stop claim guard and state refresh lines are
gone from that home. Their policies are `relay` states on the two lines and cite
the schema-2 `claude-code.json` record, which admits each session mode on its own.
At Claude Code 2.1.335 both lines are admitted on decode carried from 2.1.331 (a
`qualification-carried` finding), and Stop's retry flag was observed at 2.1.335 itself,
as a fail-closed Stop route requires. A native SessionStart
line runs `tasks notices --pretty` before the relay line. The ops hook gained that
notice after donor-2 was frozen, and donor-2 has no subscriber for it. The line
has a 5 second timeout. Relay's latency support covers only the measured native
entries, so with this extra line SessionStart latency is unknown by relay's rule.
The user accepted this limitation on hq-8185d3. Stop is unaffected. Every other Claude
Code relay line keeps the shared file. The work Claude Code home is unchanged.

Its remaining donor lines stay `native` and are not delivered. Each `owner` names
the open task responsible for its later activation. hq-fe88ef owns the Codex claim guard, the
work Claude Code profile line, and the placement of `tasks notices` once a later
candidate replaces donor-2.

The activation reference `hq-a83688:claude-donor-activation` reserves a note on
hq-a83688 for the user's grant. Before merging, deploy and preflight on each host,
then pause Claude Code sessions. To roll back, revert the merge with
`git revert -m 1 <merge>` and restart Claude Code sessions. The digest-addressed file
can stay deployed.

## Codex cutover

Both Codex homes run their seven relay lines (SessionStart, UserPromptSubmit,
PreToolUse, PermissionRequest, SubagentStop, Stop, SubagentStart) on the v0.13.0
runtime, each home with its own digest-addressed file: `codex-v0.13.0` and
`codex-work-v0.13.0` (templates `local/relay/subscribers.codex.template.json` and
`subscribers.codex-work.template.json`), the frozen hq-2e7bf4 candidate render-3. The
personal home's SessionStart line carries the halt, stale-instructions, index-repair,
profile and capture notices; the work home's carries the profile notice only, as the
work Claude Code home does. Their native profile and capture lines are gone, and so is
the Codex SessionEnd relay line: Codex's 3 s SessionEnd cap leaves that route's
`outerFailure` unknown, so it cannot qualify (the user's 2026-12-13 ruling on
relay-2a834e), and Codex registry rows wait for `relay reap`. `familiar` keeps its live
`harnesses = ["claude-code", "codex"]` selector in these files because relay validates
its Stop `privateFields` against the harnesses it selects. The SessionStart notice
policies (`claude-sessionstart`, `claude-profile`, `capture-notice`) are `relay` states
citing `codex.json` from relay v0.14.0 (`c78a6451bf8f559a466dbed8934e5c244491edb1`),
which carries both v0.13.0 Codex build entries (relay `166347d9`, personal `334812c5...`
and work `8f762e62...`, linux; activation `hq-2e7bf4:codex-activation`, restored from the
temporary 2026-12-13 existing-state grant by hq-b186a6). Policy equivalence passed for
the capture, halt, index, profile and stale notices at Codex 0.168.0 and 0.177.4,
interactive and non-interactive (capture, index, profile and stale on hq-2e7bf4; halt
added and replayed on hq-b65c94). `familiar` cannot prove ownership in the replay, so
full composition rests on live-session evidence. The Codex claim guard and state refresh
stay native.

To activate, on each host that shares the settings and from the reviewed branch
revisions of hq and `local/`: install the v0.13.0 runtime (`just relay-install`), run
`tools/hook-routes deploy live` for the branch table, which installs `codex-v0.13.0`,
`codex-work-v0.13.0` and `reconcile-v0.13.0`, then `tools/hook-routes preflight` with no
`runtime`, `deployed-file` or `deployed-digest` finding. Then merge hq and `local/`, check
`relay --version` and restart Codex sessions.

To roll back, revert the merge in hq and in `local/` with `git revert -m 1 <merge>`,
run `just relay-subscribers` and restart Codex sessions. The digest-addressed files can
stay deployed.

## Claude Code AskUserQuestion route

The personal Claude Code home's `AskUserQuestion` `PreToolUse` (`handback = true`,
86400 s timeout) and `PostToolUse` (10 s timeout) lines run `relay ask` from the
`v0.7.0` runtime, the standalone pin's predecessor. Their `claude-ask` `ask` state
cites the exact probed Claude Code version in `evidence` (`<source>@<version>`). Static
`check` validates the `@<version>` citation portably; `status` and `preflight` compare it against the
installed `claude` version and report `qualification` drift after a Claude Code
upgrade until `relay`'s answer-route probes re-prove the new version or the route is
removed. On a host where `relay-serve.service` is absent or stopped, `relay ask`
exits 0 with empty output (`SERVE_UNAVAILABLE`) and leaves `AskUserQuestion` native.

The activation reference `ops-764942:claude-ask-activation` reserves a note on
ops-764942 for the user's grant. Before merging, verify the runtime pin and `claude`
version on each host and pause Claude Code sessions. To roll back, revert the merge
with `git revert -m 1 <merge>` and restart Claude Code sessions.

## Donor policy equivalence

`tools/hook-routes equivalence --next DIR --out FILE [--candidate SLICE]` reads the frozen
`render candidate` directory; `--candidate` names the slice it was rendered from, so runtimes
the slice adds resolve as they did at render. It verifies the manifest hashes, subscriber-file
addresses and binding runtime identity. A relay line the live render already carries
unchanged, on the same home and event, is not replayed when the candidate does not carry
its composition; any other address the directory lacks is refused, including a live
composition moved to another event. The pinned relay selects the subscribers
for each binding and dispatches the unchanged bytes through its public hook CLI.
The output contains a `policyEquivalence` evidence string for each applicable
policy and case, including the binding, harness, target version, session mode,
source fixture, runtime commit and SHA-256 of the deployed subscriber bytes.
Each line identifies the local event template file and its SHA-256, the digest
of the exact payload sent to both commands, its upstream fixture ancestry and
the synthetic substitutions. A difference or failed dispatch exits 1 and includes
the native and relay observations. A failed notice or observer retains its own
diagnostic, including stderr forwarded by the failed observer. Registry publication
follows notice collection, so a publication failure marks the composition failed
while an independently confirmed notice can still pass. A failure belonging to
a subscriber outside the policies compared by that case produces a separate
failed composition line and a nonzero command exit. The destination must be new.

The recorded corpus in `tools/fixtures/hook-equivalence/` covers profile
delivery and failure, instruction drift, missing-index repair, empty and
nonempty capture queues, clean and halted projects, and Stop refresh. Every
mapped donor policy selected by a binding must be covered by at least one
corpus case for that harness and event, or the run refuses with a missing
fixture coverage error. A recorded event describes one
target version and session mode. The shipped synthetic inputs cover the
interactive Claude Code 2.1.325 and Codex 0.168.0 fixture targets documented
by relay, Claude Code 2.1.331 in both interactive and non-interactive
(`claude -p`) mode, derived from relay's live payload captures at that version, and
Codex 0.177.4 SessionStart in both interactive and non-interactive (`codex exec`)
mode, derived from relay's contract-run payload captures at that version.
Other targets require sourced fixtures of their own. These strings
supply the policy check in a qualification row. Live delivery and latency
have their own evidence requirements.

Each side starts at the same pathname from a fresh copy of a fixture-owned
checkout, home, XDG directories, Git config, tasks registry and detached
records store. The runner copies refresh and its companion scripts into the
fixture hq checkout, and uses the fixture PATH for the owner commands.
Profile replay copies the deployed native lore hook, source and profile files
independently of the replacement executable selected on PATH. Both trees run at
the same logical pathname so that recovery commands remain comparable.
For a schema-3 file the relay side finds the owner commands through the file's own list:
they are bound at its first usable directory, beside the system programs when that is one
of the sandbox's own directories, and `PATH` must be the list.
It rejects unexpected subscriber environment keys or values. Claude
subscribers receive the two provenance values the pinned relay supplies for
the synthetic event. The fixture runs the donor and owner stale-notice
policies against a recorded assembler result and excludes the retired ops
Projects check. Capture compares the native donor and the owner client against
an isolated triage-queue service. Replay reads all five pinned Ops donor files
(hooks/claude-sessionstart, bin/git-index-health, bin/linked.py,
hooks/capture-notice, and bin/mindful-op) from committed fixture copies under
`tools/fixtures/hook-equivalence/ops/`, verified against
`tools/fixtures/hook-equivalence/ops/manifest.json`, with no reads from the live
Ops checkout or its Git history. The donor uses
`localhost:3331`. Every real hook replay runs in Linux bubblewrap with a private PID namespace
and proc filesystem. Relay looks up harness ancestry while selecting its
supervisor and publishing its registry. The fixture checks that its namespace
differs from the caller's and that proc belongs to it before running any hooks.
It also uses private mounts and loopback for existing absolute observer argv and
the fixed capture endpoint. An unavailable namespace prevents a real replay.
Admission-only checks use the pinned public budget API with a private environment.

### Addressed Stop candidate

Run `python3 scripts/addressed-stop-candidate.py --home WORK_HOME --relay-bin-dir
CANDIDATE_BIN` to render a schema-3 candidate on stdout. Both directories are
absolute. Use an isolated qualification home and a `relay` launcher for the
pinned candidate in `CANDIDATE_BIN`. The output retains donor-2 subscribers and
appends the optional addressed-delivery guard for Claude Code Stop.

Qualify the resulting configuration digest with Relay's interactive Stop
proof. Existing donor-2 evidence covers the installed composition. HQ's native
ask and installed routes keep using their pinned settings. Application of a
qualified candidate uses a separate rollout.
