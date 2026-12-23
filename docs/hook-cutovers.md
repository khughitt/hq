# Hook cutovers

Type: operations guide; document types 1. This covers the live hook compositions in the
maintainer's route table, how each rolls back, and the tools that qualify a candidate
before a cutover: donor policy equivalence and the quiet-host and addressed Stop
candidate generators. The route table, its checks and the cutover mechanics are in
[hook routes](hook-routes.md); runtime installation is in the
[relay runbook](runbooks/relay-runtime.md); the holds the quiet-host candidate serves are
in [quiet-host holds](quiet-host.md).

## Rolling back a cutover

Roll back by editing the live route table, not by reverting the cutover's merge. Later
changes build on those merges, the operator tree has its own history, and some of the
commands the old hooks ran are gone. Each cutover below says what its rollback restores and
what it cannot. A rollback changes live hooks on every host that shares the tree, so get
approval first.

1. Run `tools/hook-routes preflight` on every host that shares the tree and keep each
   host's findings for comparison. Copy `local/harnesses/hook-routes.toml` aside: it can
   hold uncommitted edits of its own.
2. Edit the home's bindings in `local/harnesses/hook-routes.toml` as the cutover's section
   says, then run `tools/hook-routes validate`.
3. Run `tools/hook-routes deploy live` on each of those hosts. It reads the
   table, so it works before the render, and the subscriber files must be in place before
   any hook names them.
4. For a Codex rollback, first stop Codex on every one of those hosts, as the
   [relay runbook](runbooks/relay-runtime.md#qualification-and-hook-images) describes, and
   keep it stopped until step 7. Then run `tools/hook-routes render`. This rewrites the
   settings that the home links resolve to, so new Claude Code and agy sessions use the
   restored hooks from here on.
5. Run `tools/hook-routes check`, and `tools/hook-routes preflight` on each host. Accept
   only findings that step 1 already showed there. Compare them without the bracketed
   binding number, which shifts when a binding is added or removed.
6. Update the operator tests in `local/tests/` that pin the changed wiring, and commit them
   with the table and the rendered files in `local/`. Review the diff and stage only this
   change: the tree can hold unrelated picks and edits.
7. Restart the harness's sessions. For Codex, review and trust each changed hook in both
   homes and commit the new hashes, as the same runbook section describes.

If step 3, 4 or 5 fails, put back the table copied in step 1 and render again.
Deployed subscriber files can stay: each has its own digest-addressed path.

These edits were rehearsed on 2026-12-22 against private copies of the operator tree:
each rendered, passed `check` and added no preflight finding. None was run in a live session.

## agy owner bridges

Beside the agy Stop bridge, the separate native Stop refresh still heals settings. All three agy relay
bindings use v0.5.0 and the digest-addressed file shared with Claude Code. Reconciliation
selects the same subscribers in `reconcile-v0.15.0`, except the OpenCode one, which v0.15.0
refuses.

The hooks from before the owner activation (`hq-a83688:agy-owner-activation`) cannot be
restored: `agy-hook SessionStart` and `Stop` now require `--runtime` and `--search-path` with
`--delegate` or `--guard`, and the ops capture notice they called is retired. The
[rollback](#rolling-back-a-cutover) removes the bridges instead:

- Delete the SessionStart binding whose command is `agy-hook`. This loses the profile and
  capture notices, and settings no longer heal at session start.
- Replace the Stop binding whose command is `agy-hook` with a native line for the
  `claim-guard` policy that runs ops's `hooks/claim-guard --harness agy`.

Leave the relay lines and the other native lines alone; settings still heal before
run_command and at Stop. The native claim guard has not been tried in a live agy session, so
check that it can refuse a Stop before relying on it. Restart agy sessions, because running
ones cache the old command strings.

## Claude Code donor cutover

The personal Claude Code home's SessionStart and Stop relay lines use the live
`donor-2-shared` subscriber file. Its template is
`local/relay/subscribers.donor-2.template.json`. Its expanded bytes match the frozen donor-2
candidate's `v0.5.0-19b427ac306a/relay/subscribers.json`. The native ops notice and
capture lines, the lore profile line, and the native Stop claim guard and state refresh
lines are gone from that home. Their policies are `relay` states on the two lines and cite
the schema-2 `claude-code.json` record, which admits each session mode on its own.
At Claude Code 2.1.335 both lines are admitted on decode carried from 2.1.331 (a
`qualification-carried` finding), and Stop's retry flag was observed at 2.1.335 itself,
as a fail-closed Stop route requires. Two native SessionStart lines come before the
relay line, each with a 5 second timeout: `lore hook checkout-rules` and
`tasks notices --pretty`, which has no donor-2 subscriber. Relay's latency support
covers only the measured native entries, so SessionStart latency is unknown by relay's
rule. The user accepted this for the notices line on hq-8185d3. Stop is unaffected.
Every other Claude Code relay line keeps the shared file. This cutover left the work
Claude Code home unchanged.

hq-fe88ef owns the Codex claim guard, the work Claude Code profile line, and the
placement of `tasks notices` once a later candidate replaces donor-2.

To [roll back](#rolling-back-a-cutover) (`hq-a83688:claude-donor-activation`), edit the
personal home's two `donor-2-shared` lines:

- SessionStart: set `subscriber_file = "shared-v0.5.0-retired-guard"`, reduce `policies` to
  `relay-provenance` and `familiar`, and drop the line's `states`. Before it, add a line
  for the `claude-profile` policy that runs lore's `hooks/claude-profile`, with a `native`
  state on that line.
- Stop: replace it with three bindings in this order: ops's
  `hooks/claim-guard --harness claude-code` (`claim-guard`),
  `~/.local/bin/harness-state-refresh` (`harness-state-refresh`), and a `turn-end` relay
  line on v0.5.0 with `shared-v0.5.0-retired-guard` (`relay-hooks`, `familiar`).

Keep the original matcher and timeouts. The halt, stale-instructions, index-repair and
capture notices are lost: the ops hooks that printed them were deleted, and the commands
that replaced them read relay's envelope. `lore hook checkout-rules` and
`tasks notices --pretty` stay.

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
and work `8f762e62...`, linux; activation `hq-2e7bf4:codex-activation`). Policy equivalence passed for
the capture, halt, index, profile and stale notices at Codex 0.168.0 and 0.177.4,
interactive and non-interactive (capture, index, profile and stale on hq-2e7bf4; halt
added and replayed on hq-b65c94). `familiar` cannot prove ownership in the replay, so
full composition rests on live-session evidence. The Codex claim guard and state refresh
stay native.

To [roll back](#rolling-back-a-cutover) (`hq-2e7bf4:codex-activation`), edit both Codex
homes:

- On all seven relay lines, set `runtime = "v0.5.0"` and
  `subscriber_file = "shared-v0.5.0-retired-guard"`.
- On SessionStart, also reduce `policies` to `relay-hooks` and `familiar`, and drop the
  line's `states`. Before it, add a line for the `claude-profile` policy that runs lore's
  `hooks/claude-profile`, with a `native` state on that line.

The personal home loses the halt, stale-instructions, index-repair and capture notices, for
the reason given above for Claude Code. The SessionEnd relay line stays dropped, as the
user ruled. The standalone pin and `reconciliation_file` do not move. Every changed hook
needs trusting again in both homes.

## Claude Code AskUserQuestion route

The personal Claude Code home's `AskUserQuestion` `PreToolUse` (`handback = true`,
86400 s timeout) and `PostToolUse` (10 s timeout) lines run `relay ask` from the
`v0.7.0` runtime. Their `claude-ask` `ask` state
cites the exact probed Claude Code version in `evidence` (`<source>@<version>`). Static
`check` validates the `@<version>` citation portably; `status` and `preflight` compare it against the
installed `claude` version and report `qualification` drift after a Claude Code
upgrade until `relay`'s answer-route probes re-prove the new version or the route is
removed. On a host where `relay-serve.service` is absent or stopped, `relay ask`
exits 0 with empty output (`SERVE_UNAVAILABLE`) and leaves `AskUserQuestion` native.

To [roll back](#rolling-back-a-cutover) (`ops-764942:claude-ask-activation`), delete the
personal home's two bindings with `matcher = "AskUserQuestion"`. Claude Code then shows its
own question prompt; no native hook replaces them. The same edit clears the `qualification`
drift that a Claude Code upgrade causes.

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

## Addressed Stop candidate

Run `python3 scripts/addressed-stop-candidate.py --home WORK_HOME --relay-bin-dir
CANDIDATE_BIN` to render a schema-3 candidate on stdout. Both directories are
absolute. Use an isolated qualification home and a `relay` launcher for the
pinned candidate in `CANDIDATE_BIN`. The output retains donor-2 subscribers and
appends the optional addressed-delivery guard for Claude Code Stop.

Qualify the resulting configuration digest with Relay's interactive Stop
proof. Existing donor-2 evidence covers the installed composition. HQ's native
ask and installed routes keep using their pinned settings. Application of a
qualified candidate uses a separate rollout.
