# Hook cutovers

Type: operations guide; document types 1. This covers the live hook compositions in the
maintainer's route table, how each rolls back, and the tools that qualify a candidate
before a cutover: donor policy equivalence and the quiet-host and addressed Stop
candidate generators. The route table, its checks and the cutover mechanics are in
[hook routes](hook-routes.md); runtime installation is in the
[relay runbook](runbooks/relay-runtime.md).

## agy owner bridges

Beside the agy Stop bridge, the separate native Stop refresh still heals settings. All three agy relay
bindings use v0.5.0 and the digest-addressed file shared with Claude Code. Reconciliation
selects the same subscribers in `reconcile-v0.15.0`, except the OpenCode one, which v0.15.0
refuses.

To roll back the owner activation (`hq-a83688:agy-owner-activation`), revert its merge
with `git revert -m 1 <merge>` and restart agy sessions: running sessions cache command
strings for the retired invocation forms.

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

To roll back (`hq-a83688:claude-donor-activation`), revert the merge with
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

To roll back (`hq-2e7bf4:codex-activation`), revert its merge in hq and in `local/` with
`git revert -m 1 <merge>`, run `just relay-subscribers` and restart Codex sessions. The
digest-addressed files can stay deployed.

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

To roll back (`ops-764942:claude-ask-activation`), revert the merge with
`git revert -m 1 <merge>` and restart Claude Code sessions.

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
