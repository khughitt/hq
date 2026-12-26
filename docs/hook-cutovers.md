# Hook cutovers

Type: operations guide; document types 1. This covers the live hook compositions in the
maintainer's route table, how each rolls back, and the tools that qualify a candidate
before a cutover: the route from a change to its measured build entry, donor policy
equivalence and the quiet-host and addressed Stop candidate generators. The route table, its checks and the cutover mechanics are in
[hook routes](hook-routes.md); runtime installation is in the
[relay runbook](runbooks/relay-runtime.md); the holds the quiet-host candidate serves are
in [quiet-host holds](quiet-host.md).

## Rolling back a cutover

Roll back by editing the live route table, not by reverting the cutover's merge. The two
exceptions are [Claude Code and agy](#claude-code-and-agy-cutover) and the
[agy bridge retirement](#agy-bridge-retirement), which also changed hq's own renderer and
bridge: a table with bridge lines does not load in today's renderer. Later changes build on those merges, the operator tree has its own history, and some of the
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

The Codex and AskUserQuestion edits below were rehearsed on 2026-12-23 against a
private copy of the operator tree on v0.16.0: each rendered, passed `check` and added no
preflight finding. None was run in a live session.

## Claude Code and agy cutover

Every Claude Code relay line in both homes and every agy relay line
use relay v0.16.0, which is also the standalone pin (hq-9961ac, design hq-98b239). Each home
has its own digest-addressed file: `claude-v0.16.0`, `claude-work-v0.16.0` and `agy-v0.16.0`.
Only the personal home's `AskUserQuestion` lines stay on v0.7.0.

- **Personal Claude Code.** Relay's SessionStart line carries the halt, stale-instructions,
  index-repair, profile and capture notices. Its Stop line carries the claim guard and the
  state refresh. Both run familiar too. `lore hook checkout-rules` and
  `tasks notices --pretty` stay native, five seconds each: no relay subscriber delivers the
  second (user decision on hq-8185d3).
- **Work Claude Code.** Relay runs familiar only. The profile notice, checkout rules and state
  refresh are native.
- **agy.** Relay runs familiar at SessionStart, PreToolUse and Stop, and since the
  [bridge retirement](#agy-bridge-retirement) the profile and capture notices and the claim
  guard. Settings heal natively.

In both Claude homes these SessionStart lines cover `startup`, `resume` and `clear`. A
separate native line restores the profile after `compact`
([hook routes](hook-routes.md)).

The five notice, guard and refresh policies on the personal home's lines cite relay-d61e2f's
measurement of these exact bytes (hq-d83033). Any change to the subscriber file or its runtime
needs a new measurement, or a grant in the meantime. The record compares them with the v0.5.0
deployment this cutover replaced. `/clear` starts about 170 ms slower at the 95th percentile
than it did there, where no relay line ran on it, and the user accepted that delay. The v0.5.0
install and its two subscriber files now serve only the rollback below and the Codex one
further down. hq-fe88ef owns the Codex claim guard, the work home's profile line and the
placement of `tasks notices`.

To roll back, take these steps in place of the numbered ones above. hq-9961ac holds the
prepared edit and its rehearsal. The user's activation grant covers the fallback state.

1. If pi hooks are linked, remove those links, end pi sessions, run `just relay-reap` and
   check that the registry holds no `pi:` row. v0.5.0 fails on one. If pi's change is merged,
   revert that merge before the next step.
2. On each host, put the rollback table (operator commit `a813020e` with
   `rollback-fallback.patch`) in an extract of hq commit `76cc3e5c`, with the current
   observations files beside the records. Run that extract's `check` and `preflight`. The new
   renderer cannot judge the old bridge lines. Accept only the two `claude-ask` findings. Stop
   needs its retry flag observed at the installed Claude Code version in both modes. If it is
   not, get the contract probe's result first.
3. Point `relay-serve.service` back at v0.15.0 and restart it on the same store. Close agy
   sessions.
4. Undo the [agy bridge retirement](#agy-bridge-retirement) first, then
   in each repository revert hq-d83033's citation merge and after it the cutover merge: hq's
   (which restores the v0.15.0 pin), then the operator repository's, there as one commit.
   Apply `rollback-fallback.patch` in the operator revert's own commit, because the
   pre-commit `check` can refuse the revert alone. The edit marks the restored SessionStart
   policies `existing`, since the old record does not cover `clear`.
5. On each host, once both have synced, run `deploy live`, `check`, `preflight` and
   `verify-live`. Restart Claude Code and agy.

## agy bridge retirement

Relay runs agy's profile and capture notices and its claim guard (hq-c59809). Until then two
hq bridge commands, `agy-hook SessionStart` and `agy-hook Stop`, ran them. `agy-v0.16.0` holds
those three subscribers beside familiar, and the native `harness-state-refresh` line comes
first at SessionStart and at Stop. The policies cite `agy.json`, and the build
entry in `agy.build.json` covers these exact bytes, so a change to the file or its runtime
needs a new measurement.

Two conditions make the cutover safe on each host that shares the tree:

- `deploy live` has installed the subscriber file before the operator merge arrives. Relay
  denies every agy tool call while the file its hook names is missing.
- No agy session is open when the hq merge arrives. A running session can keep the hook
  commands it started with, and `agy-hook Stop` now exits 2, which agy ignores: its claim
  guard stops without telling anyone.

The operator repository merges first, because hq's renderer refuses the old table.

Relay treats failures differently from the bridges:

- A notice command that fails, or answers later than its limit (three seconds for the profile,
  two for the captures), leaves nothing in the agent's context. The bridge said so there. A
  session with no `profile:` line runs `lore profile session` itself.
- When the claim guard cannot run, crashes or takes over 12 seconds, the turn ends, even when
  the session holds a claim. The bridge made agy continue on a turn's first Stop.
- The same happens when the session's workspace directory no longer exists, for example after
  an agent removes its own worktree before it closes the task.

The only trace is a line on relay's stderr. The claim itself stays recorded.

To roll back, close agy sessions, then revert the merge in hq and after it the one in the
operator repository. The restored table needs the restored renderer. Run `check` and
`verify-live` on each host once both have synced. The older subscriber file is still deployed.

## pi

pi runs relay v0.16.0 through hq's wrapper extension with one `familiar` observer
(`pi-v0.16.0`, hq-9e76fd, design hq-98b239). It had no relay hooks before, so rolling back
means removing it. Every hook runtime in the table admits a pi row, but v0.5.0 and v0.6.0 do
not, so this comes before any rollback to those.

1. On each host, remove `~/.pi/agent/extensions/relay.ts` and `~/.pi/agent/relay.json`, and
   end pi sessions.
2. Run `just relay-reap` and check that the registry holds no `pi:` row.
3. Revert the pi merges in the operator repository and hq. Until then `verify-live` reports
   the missing link.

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
citing `codex.json` from relay v0.14.0 (`c78a6451bf8f559a466dbed8934e5c244491edb1`).
`codex.build.json` holds both v0.13.0 Codex build entries (relay `166347d9`, personal `334812c5...`
and work `8f762e62...`, linux; activation `hq-2e7bf4:codex-activation`). Policy equivalence passed for
the capture, halt, index, profile and stale notices at Codex 0.168.0 and 0.177.4,
interactive and non-interactive (capture, index, profile and stale on hq-2e7bf4; halt
added and replayed on hq-b65c94). `familiar` cannot prove ownership in the replay, so
full composition rests on live-session evidence. The Codex claim guard and state refresh
stay native.

To [roll back](#rolling-back-a-cutover) (`hq-2e7bf4:codex-activation`), first copy three
entries that have left the live table back from operator commit `a813020e`:
`[runtimes."v0.5.0"]`, `[subscribers.familiar-opencode]` and
`[subscriber_files."shared-v0.5.0-retired-guard"]`. Then edit both Codex homes:

- On all seven relay lines, set `runtime = "v0.5.0"` and
  `subscriber_file = "shared-v0.5.0-retired-guard"`.
- On SessionStart, also reduce `policies` to `relay-hooks` and `familiar`, and drop the
  line's `states`. Before it, add a line for the `claude-profile` policy that runs lore's
  `hooks/claude-profile`, with a `native` state on that line.

The personal home loses the halt, stale-instructions, index-repair and capture notices: the
ops hooks that printed them were deleted, and the commands that replaced them read relay's
envelope. The SessionEnd relay line stays dropped, as the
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

## Measuring a change

A relay route is admitted only with a build entry for its composition
([qualification](hook-routes.md#qualification-and-host-checks)). The route from a change to
that entry is the same for a proposed change and for one that is already live:

1. Write the change as a slice or as the table's `next` lines
   ([proposed cutovers](hook-routes.md#proposed-cutovers)), using a fresh runtime name and
   subscriber file. The runtime and subscriber file the change replaces stay installed until
   the measurement passes: the baseline is timed from the installed relay package and the
   deployed subscriber file its commit names. The bundle writer refuses a missing package and
   a subscriber file whose digest is not the recorded one; it copies the package it finds
   installed and records that listing, holding no digest of the package as it was at the
   baseline commit. relay's wiring check then checks the set against the host.
2. Choose the baseline, an operator commit whose `harnesses/composition.json` records what
   the host ran before the change: the operator repository's head for a proposed change, the
   commit before it for a change that is already committed as the live table.
3. Build the bundle with `tools/hook-routes manifests --home NAME --event EVENT… --baseline
   COMMIT [--next | --candidate SLICE] --tools RELAY --relay CHECKOUT --version V --out DIR`
   ([composition and measurement manifests](hook-routes.md#composition-and-measurement-manifests)).
   A change relay's manifest format cannot carry is refused here: by hq where two compositions
   give no description, and otherwise in relay's words.
4. From `RELAY`, check each set against the host with `node
   scripts/hook-qualification/wiring.mjs --settings-root OPERATOR_REPOSITORY --snapshot
   DIR/settings-snapshot.json DIR/<event>-set.json…`, then run the pilot: `node
   scripts/hook-qualification/run.mjs --candidate CHECKOUT --baseline-manifest
   DIR/<event>-set.json --workload DIR/<event>-workload.json --output OUT --pilot`. The pilot
   runs every condition once against fixture programs; it starts no harness and changes no
   installed file. The measured runs and `judge.mjs` follow relay's hook-qualification
   runbook, which sets their host conditions.
5. Gather the policy evidence: [`hook-routes equivalence`](#donor-policy-equivalence) for
   Claude Code and Codex. agy has no command; its notices were replayed with
   `agy-notice-replay.py`, attached to hq-c59809.
6. Write the entry with `tools/hook-routes build-entry`, from the judge outputs and that
   evidence. `build-entry` takes no slice: it reads the table's `next` lines where a binding
   has them and its live lines otherwise. A change measured from a slice is therefore written
   into the table as `next` lines first; until then the command refuses a relay commit the
   table does not run, or resolves the live composition instead of the measured one.

None of these steps activates anything. A cutover that makes the measured composition live
keeps its own grant and rollback.

## Donor policy equivalence

`tools/hook-routes equivalence --next DIR --out FILE [--candidate SLICE] [--owner-evidence
policy=TASK:ATTACHMENT]` reads the frozen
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
failed composition line and a nonzero command exit. `familiar` always gives that line: the
replay has no harness ancestor, so it cannot prove it owns the session and exits 1. relay's
addressed presenter (`purpose = "addressed-delivery"`) gives it at Stop for the same reason: it
replaces no native hook, so the replay runs it beside the other policies and compares nothing.
The destination must be new.

The recorded corpus in `tools/fixtures/hook-equivalence/` covers profile
delivery and failure, instruction drift, missing-index repair, empty and
nonempty capture queues, clean and halted projects, and Stop refresh. Every
mapped donor policy selected by a binding must be covered by at least one
corpus case for that harness and event, or the run refuses with a missing
fixture coverage error. A policy its own project replays, such as the claim guard, needs
`--owner-evidence`, which prints a `policyEquivalence external` line naming that record
instead of a pass. SessionStart cases name the `source` they replay in `start`: each case
runs for `startup`, and for `clear` at Claude Code 2.1.353, interactively only. A recorded event describes one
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
route table, settings, hooks, subscriber templates and composition record. Use absolute paths, an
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
pinned candidate in `CANDIDATE_BIN`. The output keeps the search path and subscribers of the
file the personal Claude Code Stop line runs, and appends the optional addressed-delivery
guard.

Qualify the resulting configuration digest with Relay's interactive Stop
proof. HQ's native
ask and installed routes keep using their pinned settings. Application of a
qualified candidate uses a separate rollout.
