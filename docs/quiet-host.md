# Quiet-host holds

Type: guide, data model; document types 1. Binding records and the qualification file
use schema 1. This describes current code: HQ's side of Relay's quiet-host hold is
implemented but **not wired**. No harness runs the guard, Relay has no
`RELAY_HOLD_VERIFIER` pointing at the verifier, and the pinned relay (v0.11.0) predates
the quiet-host producer. Wiring, qualification and activation belong to hq-50b5f3.

A quiet-host hold lets the local user run one measurement on an otherwise quiet host.
Relay records the hold and answers lookups. HQ's guard refuses other agent sessions'
competing starts, while their running work drains. Each held session waits for release
with `hq quiesce wait`. HQ's verifier tells Relay what each session is doing. A hold
never stops or kills anything, and quiet mode never writes Tasks.

## Commands

```text
hq quiesce request --id UUID --purpose quiet-host --scope host --reason TEXT \
    --deadline WHEN --expires WHEN [--exempt AGENT_ID --exempt-reason TEXT [--exempt-releaser]] [--json]
hq quiesce status ID [--json]
hq quiesce verify ID [--json]
hq quiesce wait ID [--slice SECONDS] [--attachment-id UUID] [--json]
hq quiesce release ID [--operation-id UUID] [--json]
hq quiesce extend ID --revision N --expires WHEN [--operation-id UUID] [--json]
```

`WHEN` is a duration from now (`90s`, `15m`, `2h`) or an ISO-8601 time with a UTC
offset; there is no default. Each verb runs `relay quiet-host` (the checkout's
`relay/bin/relay`, or `$HQ_RELAY` for tests and isolated runs).

| Verb | Relay call | Exit |
| --- | --- | --- |
| `request` | `relay list --json` for the exempt row's `process`, then `open ID --deadline MS --expires-at MS [--exemption FILE]` | 0 queued; 1 Relay refusal or error; 2 usage |
| `status` | `status ID` | 0; 1 |
| `verify` | `status ID --verified` | 0; 1 |
| `wait` | `wait ID --slice-ms MS [--attachment-id UUID]` | 0 released; 3 still held; 4 cancelled; 5 service unavailable at last known expiry; 1 service unavailable or error |
| `release` | `status ID --verified`, then `close ID --operation-id UUID` | 0; 1 |
| `extend` | `extend ID --revision N --expires-at MS --operation-id UUID` | 0; 1; 2 usage |

`request` needs a caller-generated `--id`. Reuse that id on retry after a lost reply.
`request` refuses the following with exit 2, before any Relay call:

- any purpose other than `quiet-host` (`shared-subsystem` and `save-for-shutdown`
  belong to hq-21aaa3);
- any scope other than `host`;
- a deadline that is not in the future;
- an expiry that is not strictly later than the deadline;
- `--exempt` without `--exempt-reason`, or the reverse;
- a reason over 256 bytes or containing control characters.

It prints `request ID queued (revision N); not yet acquired`. Relay acquires the hold
only once every row reads quiet before the deadline.

`release` and `extend` print a generated operation id before they call Relay (on stderr
with `--json`, so stdout stays one JSON document). Retry with that id. `release` first takes a verified read, then closes the hold. It then
prints `discharge and continuation not yet verified (run hq quiesce verify ID)`.

`status` shows the following:

- the reason;
- the state, deadline and expiry;
- the verdict, with Relay's shared-installer assumption;
- one line per row: state, live, fenced, load, stopped, waits and release outcome;
- one line per launch Relay admitted before the hold opened (a Band worker, for example): label, launch id, state and reason, live, and entry time, or `(none)`. A running launch keeps the verdict `not quiet` until it ends, and Relay ends it when its launcher process dies;
- coverage per harness, with tested version, mode, configuration and gaps;
- release progress.

A non-exempt agent sees only its own row. A release never resets turn or spend
pauses, task halts, approval gates or another hold.

`wait --slice` defaults to 590 s, below the 600000 ms Bash timeout the refusal names.
Both `hq` and `relay` wait commands count as control calls, never as work.

## The guard

`tools/quiet-host-guard --harness claude-code|codex EVENT` reads the native hook payload
and prints at most one JSON object. It handles PreToolUse, PostToolUse,
PostToolUseFailure, UserPromptSubmit, SessionStart, Stop and SubagentStop.

- **Lookups.** Before every PreToolUse, and on UserPromptSubmit and SessionStart, the
  guard sends one `quiet-host.lookup` frame to Relay's socket. The socket is
  `$RELAY_STATE_DIR/serve.sock`, else `$XDG_STATE_HOME/relay/serve.sock`, else
  `~/.local/state/relay/serve.sock`. The lookup has a 0.25 s timeout and a 64 KiB reply
  limit. The timeout is the larger of 0.25 s and three times the measured p95, capped at
  1 s. Against Relay `d1a8f13` (`tools/quiet-host-relay-smoke`, two runs, 200 lookups
  each, 2026-12-05) the p95 was 0.43-0.54 ms with no hold open and 2.1-2.2 ms with four
  holds open (p50 0.24-1.3 ms, max 8.2 ms), so the 0.25 s floor applies.
- **Fail open.** Anything but a positive answer allows the call: an absent socket, a
  refused connection, a timeout, a Relay without the producer (`UNKNOWN_OP`), a bad
  reply, a crash, or a launcher that cannot load. No positive answer is reused.
- **Bindings.** Claude Code sessions are bound as `claude-code:<session_id>`; their
  subagents share the root's binding. Codex sessions are bound as `codex:<agent_id>`,
  or `codex:<session_id>` for the root.
- **Classes.** A call is one of three classes:
  - A *hold* call is an exact `hq quiesce (wait|status|verify|release|extend) UUID
    [flags]` or `relay quiet-host (wait|status|received|check|close|extend|watch) UUID
    [flags]` in the shell tool, with no shell metacharacters. Any compound form is
    competing.
  - A *control* call is Codex `collaborationwait_agent` or `clocksleep` (probed hook
    names), or Claude Code `TaskOutput` (unprobed; listed for qualification).
  - Everything else is *competing*, reads included.
- **Admission under a hold.** A hold call may run with any id for `status`, `verify`,
  `release`, `extend`, `close` and `watch`. `wait`, `received` and `check` may run only
  for a request the binding is held under. Control calls may run. Competing calls are
  refused with the refusal copy, which names the earliest-expiring request.

### The refusal copy

The refusal tells the session four things:

- this call was not run;
- let running commands and child agents finish;
- wait for release;
- after release, check the next action is still wanted and authorized.

Claude Code is told to run `hq quiesce wait ID` with the Bash tool's
`run_in_background` set and a 600000 ms timeout. Codex is told to run the wait in the
foreground. UserPromptSubmit and SessionStart add a notice as context and never block.

### Stop backstop

The Stop backstop is coded but off. It blocks one natural Stop only when all of these
hold:

- the harness's qualification entry sets `stop_backstop = true`;
- the payload says `stop_hook_active: false`;
- the binding was refused under a request a fresh lookup still names;
- no hold wait for that request runs under the member process.

## Evidence

The guard records evidence per binding incarnation in
`$XDG_STATE_HOME/hq/quiesce/bindings/`, else `~/.local/state/hq/quiesce/bindings/`. The
directory is mode 0700, the files 0600, and it is separate from turn-pause's `hq/pause`.
Request reasons live in `quiesce/requests/`.

**Bounds:**

| What | Limit |
| --- | --- |
| Binding records | 256; a full store still refuses and still updates existing records |
| Idle records | pruned after 7 days |
| In-flight calls per binding | 64; at the bound `overflow` makes the binding unverifiable until its ledger empties |
| Requests per binding | 8 |
| Stored request reasons | 64; a new request drops the oldest |

**Incarnation.** The incarnation is the binding's Relay registry `process` handle,
read from `agents.json` when the record has none and on every SessionStart. A changed
handle resets the record. Evidence from an earlier process never counts.

**Per-record fields:**

- `inFlight`: competing calls written before their lookup, cleared by PostToolUse(Failure),
  the agent's Stop or SubagentStop, or the root's next prompt;
- `lastLookup`: `known` or `unknown`;
- `requests`: per request, `seen`, `refused`, `discharged`, `promptAfter`,
  `unknownPrompt` and `continued`;
- `lastActivityAt`: any PreToolUse;
- `lastPromptAt`: a genuine prompt;
- `lastStopAt` and `stopWithWait`: whether the turn that ended launched a hold wait.

**Discharge and continuation.** A refused request is *discharged* at the first `known`
lookup that no longer names it. The binding's first admitted competing start after
discharge latches `continued` once:

- `unknown` when a prompt after the refusal had an unknown lookup;
- otherwise `after-prompt` when a genuine prompt came at or after discharge;
- otherwise `prior-work`.

Later prompts never change the latch.

## The verifier

`tools/quiet-host-verifier` is the executable Relay runs as `RELAY_HOLD_VERIFIER`. It
reads one JSON request and writes one reply. It reads this checkout's
`local/harnesses/quiet-host-coverage.toml`; no argument or variable changes that path.
Any failure, a missing or invalid qualification file included, exits 1 with no output,
which Relay reads as unknown. It makes no call back into Relay. Every reply echoes the
request exactly.

### authorize

True only when all of these hold:

- `issuer` is `{"kind": "local-user"}`;
- the purpose is `quiet-host`;
- `expiresAt` is an integer later than now;
- for an opening (revision 0), the deadline is earlier than the expiry and any
  `releaser` is the exempt member.

### coverage

One record per harness in the qualification file. `covered` is true only when the
entry says so and lists no gaps.

### observe

Evidence counts only when the binding record's `process` equals the frame's
`member.process` and the record is not in `overflow`. Otherwise `fenced` and `load` are
null, with `missing` set to `no guard evidence for this binding`.

**Active slots:**

- `fenced` is true only for a covered harness whose guard's last lookup was `known`.
  It is null with `missing` for an uncovered harness, or with `guard lookups failing
  open`.
- `load` is `busy` when the in-flight ledger is non-empty, or when a live descendant
  of the member process is competing.
- `load` is `drained` when there are neither. It is null with `missing` when the member
  handle is not alive or the `/proc` scan exceeds its bound (4096 entries or 0.3 s).
- The scan excludes zombies and resident processes (the qualification file's
  `resident` regular expressions, with their descendants).
- It also excludes Relay's wait processes, hold-command processes and HQ's hook
  launchers, with their descendants. A plain launcher ancestor (a shell or interpreter
  whose only live child is the excluded process) is excluded too.
- `stopped` is true when the guard refused a start under this request.
- `ended` is true when the last Stop came after the last activity, refusal and prompt,
  that turn launched no hold wait, and no wait handle is alive.
- `root` is null.

**Closed slots:**

- `discharged` is always true, because the guard keeps no cached fence.
- `continued` is the latched value; `unknown` is reported as null with `missing`.
- `withheld` is set only by a turn-pause pause on the binding's root, and it forces
  `continued` to null.
- Another quiet-host hold that withholds continuation is Relay's own `overlap` answer.

**Every reply:**

- The reply's `revision` is one more than the larger of the record's revision and the
  frame's `evidenceRevision`, so Relay always takes the newest reading.
- `configuration` is the entry's, or `unqualified` for a harness with no entry.
- `refs` hold at most four strings of at most 256 bytes. A busy process is named by pid
  and program (an interpreter's module or script), never its arguments, which can carry
  credentials and which Relay would keep.

## Qualification file

`local/harnesses/quiet-host-coverage.toml` has one table per harness. It is seeded by
`just setup` from `examples/harnesses/quiet-host-coverage.toml`, which lists every
harness uncovered.

| Key | Contents |
| --- | --- |
| `version`, `mode`, `configuration` | text, 1–256 bytes, no control characters |
| `covered` | boolean |
| `gaps` | at most 4 strings |
| `stop_backstop` | boolean |
| `resident` | at most 16 regular expressions |

The file holds at most 16 harnesses and 64 KiB. Coverage is matched by harness name,
assuming modes and profiles share the tested installer (Relay displays this assumption).

## Rulings in force

These are the plan's rulings (hq-5e94d4), as current behaviour.

1. The guard speaks Relay's socket directly. Spawning the Node CLI on each tool call
   costs too much, and Relay publishes no negative fast path.
2. Drain is the guard's in-flight ledger plus live `/proc` descendants, with the
   exclusions above. Until qualification fills `resident`, a session with a resident
   helper, such as an MCP server, reads busy: a false busy, never a false quiet.
3. Coverage, the Stop backstop and resident patterns come from the qualification file.
4. The request reason is HQ-local, because Relay's `open` has no reason field.
5. Discharge and continuation are observed by the guard and latched per request,
   because Relay's `observe` frame carries no close time.
6. `withheld` reads only HQ-local gates (turn-pause), and only for closed requests.
7. The Stop backstop is coded but off.
8. `request` requires `--id`.
9. The incarnation is the registry's process handle.
10. HQ sends no `quiet-host.check` on hook events; hq-50b5f3 owns that. Until then,
    observations reach Relay only through a verified read or a watch.

## Checking against Relay

`tools/quiet-host-relay-smoke --relay-tree DIR [--replies FILE]` runs HQ's side against
Relay's own code, offline and isolated. `DIR` holds a Relay tree extracted with
`git -C <relay> archive <commit> | tar -x -C DIR`, with `DIR/node_modules/jsonc-parser`
linked from an installed relay. The tool starts `relay serve` under a temporary `HOME`,
`XDG_STATE_HOME` and `RELAY_STATE_DIR`, with this verifier and a temporary qualification
file. It registers one live member and drives the `hq quiesce` verbs and the guard
through a hold's life, checking each reply. It times 200 lookups with no hold and 200
with four holds, and reaps everything it started. Relay's CLI treats a caller inside an
agent session as that session, so the tool runs the local-user calls detached from its
own process tree. `--replies` takes the verifier exchanges the fixture tests record
under `QUIET_HOST_REPLY_LOG=FILE` and passes them, with one coverage reply and one
exemption, through Relay's `holdFields`, `validObservation`, `validCoverage` and
`holdExemption`.

## Limits

- **Refusals after the pre-release read.** Relay keeps only a `stopped` it recorded
  while the request was active, so `release` takes a verified read before it closes. A
  session first refused between that read and the close reads `nothing owed`.
  `hq quiesce verify ID` after release is required for discharge and continuation.
- **Codex.** Codex `exec`, `write_stdin` and `wait` run without hooks, so Codex stays
  uncovered.
- **Codex workers.** Codex worker rows carry `root: null`, so an exempt Codex session's
  own workers are held.
- **Claude Code `TaskOutput`.** Its hook name is unprobed.
- **Stop backstop.** There is none until qualification enables it.
- **Presentation.** The record does not keep the presentation the guard attempted
  apart from the reason the native composition selected.
- **State directories.** The verifier and the guard must see the same `XDG_STATE_HOME`.
  Relay spawns the verifier with the service's environment.
- **Other hooks.** Short-lived hook processes other than HQ's own launchers read busy
  while they run.
- **Status is current, not a certificate.** The exempt runner's own host-load checks
  judge the measurement.
