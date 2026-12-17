# Quiet-host holds

Type: guide, data model; document types 1. Binding records, fence files and the
qualification files use schema 1. This describes current code: HQ's side of Relay's
quiet-host hold and of its strong holds (`shared-subsystem`, `save-for-shutdown`;
[Strong holds](#strong-holds)) is implemented but **not wired**. No harness runs the
guard and Relay has no `RELAY_HOLD_VERIFIER` pointing at the verifier. The pinned relay
(v0.14.0) ships the quiet-host producer, which nothing here calls yet. Wiring, qualification and activation belong
to hq-50b5f3 and its strong-hold successor.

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
The verbs below are the quiet-host ones; a strong purpose, and any id this host holds a
strong fence for, takes the strong path ([Strong holds](#strong-holds)). For a quiet-host
hold `request` refuses the following with exit 2, before any Relay call:

- any purpose other than `quiet-host`, `shared-subsystem` or `save-for-shutdown`;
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

A wait that exits 3 leaves the hold active. In the [isolated shell probes](#the-guard),
Claude Code 2.1.348 and Codex 0.178.0 both attached a second wait after a
six-second slice. It returned the recorded close at expiry. When the operator
released between the two Codex waits, the second wait returned that saved
close without another poll. Both Codex configurations showed `no action seen
yet` in the gap. The first plain read still showed `discharged: false` and
verification showed `discharged: true`. The later command ran once, but the
empty Codex result left continuation unconfirmed. A wake acknowledges the
release. It does not establish that the original work resumed.

**Cancelling a wait leaves the hold active.** In both personal and work
configurations of those same versions, sending SIGINT to the attached
Relay CLI waiter made `hq quiesce wait` return `cancelled` (exit 4).
The original session attached a second waiter to the same hold. Extending
the hold from revision 1 to 2 kept that waiter attached past the original
expiry, just as it did after a normal slice timeout. The service closed the
hold at the extended expiry. The second wait reported revision 3 and exited
0 before the scripted retry ran once. Claude recorded prior work. Codex
still showed `no action seen yet`. These probes interrupted only a private
waiter. Terminal interrupts and cancellation of admitted work remain untested.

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
  The guard waits at most 100 ms for each binding lock acquisition. For a PreToolUse
  larger than 1 MiB it reads complete top-level identity fields preceding
  `tool_input` in the bounded prefix and checks the binding without interpreting
  the command. An unreadable identity fails open. With a pending or active strong
  fence, an oversized start or lock failure still denies.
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
`run_in_background` set and a 600000 ms timeout. UserPromptSubmit and SessionStart add a
notice as context and never block.

Codex is told to poll twice with an empty `write_stdin`: first each command it left
running that will finish by itself, then the wait. Servers and watchers are left running,
and the session goes on to the wait. Such a session keeps reading busy.

Codex 0.178.0 hands back a session id after 10 s by default. In the one observed run, a job
that had exited stayed in flight, and the session read busy, for 3.4 s until the model
polled it and PostToolUse fired. Whether the hook fires without a poll is unknown. A root
Stop also clears the entry, but a session waiting in its turn does not reach one.
`write_stdin` fires no hook, so the guard never refuses a poll and never sees other input
sent that way. Whether a model follows this copy is not yet qualified.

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
read from `agents.json` on each event. A changed
handle resets the record. Evidence from an earlier process never counts.

**Per-record fields:**

- `inFlight`: competing calls written before their lookup, cleared by PostToolUse(Failure),
  the agent's Stop or SubagentStop, or the root's next prompt;
- `lastLookup`: `known` or `unknown`;
- `requests`: per request, `seen`, `refused`, `discharged`, `promptAfter`,
  `unknownPrompt`, `continued` and the refresh fields below;
- `lastActivityAt`: any PreToolUse;
- `lastPromptAt`: a genuine prompt;
- `lastStopAt` and `stopWithWait`: whether the turn that ended launched a hold wait.

**Discharge and continuation.** A refused request is *discharged* at the first `known`
lookup that no longer names it. On an unobstructed competing start with a known
lookup the guard associates the discharged request IDs and their first-seen times
with the in-flight call in `resumeFor`. A pending approval leaves continuation
unconfirmed. Only a matching PostToolUse for the same incarnation, agent, tool
and unambiguous ID with evidence of execution can latch `continued`. The first
such result uses the prompt flags at completion:

- `unknown` when a prompt after the refusal had an unknown lookup;
- otherwise `after-prompt` when a genuine prompt came at or after discharge;
- otherwise `prior-work`.

Later prompts never change the latch. A root prompt retires root calls but
preserves Claude child calls. The offline candidate accepts only the foreground
Claude Bash response with string stdout and stderr, false interrupted, and boolean
isImage and noOutputExpected. Error, synthetic, cancellation or denial indicators,
extra response fields, failure events and absent responses never count. Actual
non-zero exits can prove execution if distinguishable from refusal. Unsupported
results, including Codex strings and missing posts for yielded calls, can leave
real progress unreported. Native qualification is still required.

**What the shell hooks can show.** Isolated interactive probes used scripted
models and both personal and work hook compositions. Each retry stayed in
the original session. A marker written after release and the process exit
established execution independently of the guard.

| Harness and retry | Observed hook input for the retry | Continuation |
| --- | --- | --- |
| Claude Code 2.1.348, silent exit 0 | Matching Bash PostToolUse with the five fields above and empty output | Prior work |
| Claude Code 2.1.348, exit 7 | PostToolUseFailure with `error` set to `Exit code 7`, `is_interrupt` false and no response | Missed real work |
| Claude Code 2.1.348, approval declined | PreToolUse only through teardown, no execution | Unconfirmed |
| Codex 0.178.0, code mode, silent exit 0 or 7 | Matching Bash PostToolUse with the same empty string for either exit | Missed real work |

A failure message alone cannot establish that a command ran. A declined
approval left a recorded call in flight through the last observation. That
entry alone cannot establish execution either. These probes establish neither
real-model behavior nor coverage for any harness or later version.

**File tools.** In isolated Claude Code 2.1.348 sessions with both personal
and work hooks, the guard refused Read and Write during a hold. The traces
showed no open of the target for either tool until the retry after release.
Read returned the same type of text response as the unheld control, including
the path and contents. Write created a temporary file with the expected
bytes and renamed it into place.

An initial personal Write control reached a permission prompt and left a
call in flight without creating a file. This version warned that it ignores
`Write(./proof.txt)` in the fixture's allow list and checks
`Edit(./proof.txt)` for every tool that changes that file. The completed
Write and Edit pairs used that single-file rule.

**Edit can read the file before refusal.** Each Edit test started with
a separate Read followed by a shell command. After the command ended,
both profiles opened the target again and read 42 bytes before the Edit
guard started. This happened in both unheld controls and during both
holds, about 29 ms before the guard in the personal held case and 27 ms
in the work held case. The guard refused both attempts. Only the retries
after release changed the file. The traces establish when the reads
occurred, but do not identify what requested them. The guard cannot
guarantee that the target stays unread during a hold.

All six held file cases had a successful retry in the original session.
Relay reported `wait released, then turn ended` in each one. The guard
accepts only the Bash result described above as proof of continuation.
Both profiles remain uncovered.

In a separate isolated diagnostic on Claude Code 2.1.348, a `user`-tier
function-hook mod on `tool.call` returning `{ deny }` before `next()`
prevented the pre-Edit target read completely (zero target opens during the
hold), but short-circuited classic `PreToolUse` hooks on the denied call.
Adopting a mod would therefore require its own design to record refusal
evidence and preserve mandatory hook precedence.

**Resident helpers, faults and workers.** Isolated probes on Claude Code
2.1.348 and Codex 0.178.0 with the candidate personal hook tables verified:

- *Resident helper topology:* On Claude Code with a stdio MCP server
  (launcher → idle helper → finite worker child), matching only the
  launcher still read `busy` (seeing the unmatched helper) in both quiet
  and strong scans; matching both independently read `drained` while idle
  and immediately read `busy` when the helper spawned the unmatched finite
  child. On Codex, matching `codex-code-mode-host` read `drained` when idle
  (zero helper descendants) while still reading `busy` during a competing
  Bash job; JS running inside `codex-code-mode-host` stays unhooked and
  unobserved.
- *Hook timeout and kill faults:* After a positive refusal control under an
  active hold, both Claude Code 2.1.348 and Codex 0.178.0 **failed open**
  (ran the held command) on a 5 s native hook timeout and on `SIGTERM` to
  the hook process. In both harnesses, timeout reaped the hook and its child,
  whereas `SIGTERM` left the hook's child alive until teardown.
- *Workers:* On Claude Code 2.1.348, `PreToolUse:Agent` refused spawning
  under a hold, an active subagent's Bash read `busy` and was refused on
  the root's shared binding, and `SubagentStop` cleared cleanly. On Codex
  0.178.0, `collaborationspawn_agent` refused spawning under a hold, and a
  spawned worker registered its own distinct row whose held refusal stayed
  isolated to the worker's row (Relay linked `row.root` to the root while
  HQ's `observation.root` stayed null).

**Two recipients, measurement invalidation, remaining tools and 2.1.351.**
Additional isolated probes on the exact rendered personal/work candidate
hook tables established:

- *Two recipients plus exempt runner:* Running a busy Claude Code 2.1.348
  recipient, a busy Codex 0.178.0 recipient and an exempt Claude Code
  runner together under one hold confirmed that actual inactive coverage
  keeps the aggregate verdict at `quiet except unverifiable` so the runner
  refuses to measure (`exit 4`). With separate synthetic control coverage
  only, the cohort drained to `all quiet`, ran a clean measurement, refused
  on outside CPU load (`host-load`, `exit 5`) and early cancel (`exit 3`),
  and both recipients automatically resumed in their original sessions
  after a single explicit release without an intervening human prompt
  (Claude confirmed `prior-work`; Codex discharged with unconfirmed
  continuation under the Bash predicate).
- *Fault detection and measurement invalidation:* Injecting a `SIGTERM`
  hook fault on Claude during an active measurement caused the guard to
  fail open. A sustained competing command (4 s) was caught by mid-run
  verified polls (`not quiet`, Claude `busy`), invalidating the
  measurement. A brief competing command (~54 ms) that completed strictly
  between polls went undetected by both mid-run polls and the runner's
  end-of-run `stillQuiet` check (`all quiet`), demonstrating the limit of
  stateless `/proc` polling without a lapse latch.
- *Remaining tools and `SessionStart` lifecycle:* On Claude Code 2.1.348,
  `PreToolUse` blocked `AskUserQuestion` under an active hold (HQ `deny`
  selected when `relay ask --handback` passed through) and blocked
  `ToolSearch` during the hold while permitting it before and after. On
  Codex 0.178.0, nested `tools.apply_patch` inside `exec` fired
  `PreToolUse` and was blocked by HQ's guard during the hold (leaving the
  target file untouched), while outer `exec` JS compute, `write_stdin` and
  top-level `wait` remain unhooked. On Claude `SessionStart`, HQ's
  omitted-matcher guard ran on `startup`, `compact`, `clear` and `resume`;
  however, the donor Relay `SessionStart` hook's `startup|resume` matcher
  skipped `clear`, leaving a newly `/clear`ed session unregistered in Relay
  (HQ binding `process: null`) until a subsequent `UserPromptSubmit` or
  `PreToolUse` event.
- *Claude Code 2.1.351 requalification:* On both personal and work
  compositions, Claude Code 2.1.351 matched 2.1.348 on held shell refusal,
  waiting and automatic resumption (`prior-work`), and still performed the
  same pre-Edit read of `proof.txt` (~24 ms before `PreToolUse:Edit`
  spawned) while blocking file mutation until release. Both harnesses
  remain uncovered.

**Independent denials.** In a separate test, each of the four shell
configurations had one extra PreToolUse hook. With that hook silent, the
retry ran once. With the denial enabled before release, both harnesses
displayed its reason and the retry never executed. Neither delivered a
post for that retry. Claude reported `wait released, then turn ended`.
Codex showed `no action seen yet` in both the allowed and denied cases.
Use the native refusal and execution evidence to distinguish those outcomes.
These results apply only to the configurations with the extra test hook.

**Overlapping holds.** Releasing one hold discharges only that request. In
the same four shell configurations, a second hold opened while the session
waited on the first. After the first release the guard refused the next
attempt under the second hold. Relay showed the first hold as `released with
continuation withheld` and identified the second hold in `withheld`. The
command ran once after the second release. Both Claude rows then showed
prior work. Both Codex rows still showed `no action seen yet` despite the
successful execution. Check the remaining hold before interpreting a release
as permission to continue.

**Recipient refresh.** Post and stop events with outstanding work also look up
obligations. A failed lookup skips delivery. Otherwise, after writing the event
and releasing the lock, the guard reads plain recipient status then sends
`quiet-host.check` for each due request, with one shared 1.25 s deadline. It sends
no receipt. It requires the same recipient and lifecycle, a newer available
observation than both the baseline and the last confirmation, and the expected
facts. A concurrent verifier can supply the advance.

Schema 1 adds optional `pendingRevision` and `syncedRevision` for local changes,
`observationRevision` for confirmed Relay evidence, `closedSeen` for first absence
from a known lookup and `terminalReason` for a permanent failure. Old records
default to no pending or terminal state and zero watermarks. Old latches remain
historical. Stale completions cannot clear newer pending work. Retry transient
failures on later events, including registry outages. A pruned request or absent
recipient row ends retries. Settled closed history stays silent. A new obligation
after absence or a different process can start fresh.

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
  handle is not alive or the `/proc` scan exceeds its bound (4096 entries or 0.3 s,
  including command-line reads and resident checks in both scans).
- The scan excludes zombies and individual PIDs matching the qualification file's
  `resident` expressions. It still scans children. A persistent launcher or helper
  needs its own match, even for an idle server.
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
10. Hook refresh supplements verified reads and watches. A refresh failure never changes the guard decision.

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
  A missing pre-close refusal without a wait is a permanent evidence gap
  (`missed-refusal`). A later verified read can refresh discharge but cannot restore
  the lost refusal.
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
  while they run. Synchronous checks can record a concurrent Relay, claim or
  timing hook as busy. Plain status can retain that reading until another event,
  active watch or verified read. Relay retains the last active load after close.
- **Status is current, not a certificate.** The exempt runner's own host-load checks
  judge the measurement.

## Strong holds

A strong hold (`shared-subsystem` or `save-for-shutdown`) asks every agent session on the
host to stop writing, close out and park its Tasks claims with a request-linked park, so
the local user can change a shared subsystem or shut down. Relay records the hold
(`relay broadcast`), its rows and their milestones. HQ installs a local **fence** before
Relay opens the hold; the guard refuses covered writes while the fence stands, admits
only the closeout forms below, and the verifier reports each row's evidence. Nothing here
writes Tasks: a session parks its own work, and `hq quiesce verify` only reads Tasks. A
release never resumes a task.

### Commands

```text
hq quiesce request --id UUID --purpose shared-subsystem|save-for-shutdown --scope NAME \
    --reason TEXT --deadline WHEN [--exempt AGENT_ID --exempt-reason TEXT] \
    [--external-gap TEXT ...] [--json]
hq quiesce status ID [--json]
hq quiesce verify ID [--operation-id UUID] [--json]
hq quiesce release ID [--operation-id UUID] [--json]
```

Every Relay call is `relay broadcast VERB`. Only the local user outside every agent
session (`relay whoami` answering `outside`) installs, completes or removes a fence.

| Verb | What it does | Exit |
| --- | --- | --- |
| `request` | Refuses `--expires`, `--exempt-releaser`, `--exempt` with `save-for-shutdown`, more than four `--external-gap` and bad text (exit 2). Then: `whoami` must be `outside`; the exempt row's handle from `relay list --json`; under a per-id lock, `broadcast status ID` must answer `NOT_FOUND` (or this host's matching pending fence, a retry); the fence is written and synced as `pending` with the configuration identity; `broadcast open ID --file`; the fence turns `active` at Relay's revision. A Relay refusal (`ADMISSION_DISABLED`, `BINDING_UNCONFIRMED`, `INVALID_INPUT`, `VERIFIER_UNAVAILABLE`, `FORBIDDEN`, `HOLD_CAPACITY`, `ACQUISITION_EXPIRED`, `ID_CONFLICT`) removes the pending fence; any other failure keeps it and says how to finish or remove it. A retry reopens the stored proposal. | 0 open; 1 refused or failed; 2 usage |
| `status` | `broadcast status ID`: the fence state, the stored reason, purpose, scope, deadline, verdict, one line per row (Relay's reason or held/released, then the milestones present), `missing`, late joiners, the external gaps (Relay's `gaps`), and the coverage gaps from Relay's `coverage` evidence with `coverage: not current` when it is incomplete, or `coverage: unknown` when Relay holds none. Without Relay it prints the fence state and `Relay unavailable: the fence still refuses covered writes`. A pending fence also prints how to finish it. | 0; 1 |
| `verify` | [Park evidence](#park-evidence), then `broadcast check ID --revision R --operation-id U` per row (`--recipient FILE` for a row other than the caller's), then a fresh status. An agent sees its own row and `claims to park: ...`; the local user checks every row and sees each row's outcome. Another agent's row with no process handle is reported `no process binding; not checked`, and one row's failed check does not stop the others. `--operation-id` replays one row's check. | 0 held (agent: `quiescent` or `released`; local user: `all-held`, `ready-for-shutdown` or `released`, every row checked); 3 incomplete; 1 error or a failed check |
| `release` | Under the per-id lock: `broadcast status ID`, closing the fence from a `close` Relay already holds; a pending fence is activated when Relay has the hold, removed when Relay answers `NOT_FOUND` and the last open attempt is at least 30 s old, and otherwise kept (local user only). An active fence: `broadcast close ID --revision R --operation-id U`, then the fence closes at Relay's close revision. Then a discharge check per row (a row with no process handle is reported and not checked; a failed check does not stop the others), and `task parks remain; no task was resumed`. | 0 every row released; 3 otherwise; 1 error or a failed check |

`wait` and `extend` refuse a strong id with exit 2: a strong hold has no expiry and no
waiter.

### The fence

`<state>/hq/quiesce/fences/<id>.json`, mode 0600, where `<state>` is `$XDG_STATE_HOME`,
else `~/.local/state`. Fields: `id`, `purpose`, `scope`, `deadline`, `exemption`,
`externalGaps`, `configuration`, `state` (`pending`, `active` or `closed`), `revision`,
`closeRevision`, `installedAt`, `attemptAt`, `closedAt`. Writes are durable (file
synced, renamed, directory synced). At most eight fences are pending or active at once; closed fences do not count. A closed fence moves to
`fences/closed/` and is pruned after seven days. Per-id locks live in `fences/locks/`.

**Removing a stuck fence by hand.** A fence Relay can no longer close (Relay's state
lost, a hold Relay never opened while `release` cannot reach it) refuses every agent
session's work until it is removed. As the local user, outside any agent session,
remove `<state>/hq/quiesce/fences/<id>.json`; `hq quiesce status ID` and `release`
print that path. There is no force flag, and an agent cannot remove it because the
fence refuses the write.

### The guard under a fence

While any `pending` or `active` fence file exists, the guard reads every fence on each
call, in installation order, and drops fences whose exemption names this binding's exact
registry handle. A fence file it cannot read refuses everything but hold calls. A guard
that crashes, or a launcher that cannot load the guard, denies a `PreToolUse` while a
fence file exists (the launcher checks with the standard library only).

Every call that is not a hold or control call or a closeout form is a covered write and
is refused before Relay is asked. The refusal names each applicable hold and the steps:
`relay broadcast received ID --revision N`, accept, close out, park with
`hold:<id>` in the next step, then `hq quiesce verify ID`. On its first event under an
active fence a binding registers with Relay (`broadcast.enter` on the socket, 0.25 s
bound), and it asks again on every later event until Relay answers registered or exempt,
so while Relay is down each event spends up to 0.25 s per active fence; the reply never
changes the decision. Prompt and SessionStart events add a
notice and never block.

Closeout forms (one command, no `$`, backticks, newline or unquoted shell operators):

| Form | Admitted while |
| --- | --- |
| `hq quiesce verify|status|release ID`, `relay broadcast read|received|accept|decline|check|close|status ID`, `relay broadcast lookup` | always (hold calls); `hq quiesce verify` also records the binding's `verifyAt` |
| `tasks show|list|prime`, `tasks retained state`, Claude Code `Read`, `Grep`, `Glob`, `TaskStop` | until the binding is sealed |
| `tasks note ID ...`, `tasks attach ID ...` | not sealed, Relay recorded this row accepted at the last verification, that verification is at most 120 s old, and `ID` is among the claims it found held |
| `tasks park ID NEXT` | as for notes, and `NEXT` carries `hold:<id>` for every applicable strong fence |

A binding is **sealed** when `hq quiesce verify` finds it accepted, parked or verified
empty, drained (empty in-flight ledger, no competing process) both before and after its
Tasks read, with no guard event in between, and the binding asked for verification
itself (`verifyAt`). A sealed binding is refused everything but hold calls. A new
registry handle is a new incarnation: its strong evidence starts empty.

Overlap with a quiet-host hold: a quiet refusal stands except for a request-linked
`tasks park` that a strong fence admits and the hold calls for an applicable strong id.
Reads, notes and attachments need both gates.

### Park evidence

`hq quiesce verify` reads Tasks once per run: `tasks claims --json` (the claim store) and
`tasks list --parked --all-projects --json`, each within 15 s. A failed, timed-out,
malformed or warning-carrying read stores nothing and exits 1.

For each row it verifies, `verify` first takes a drain reading (guard event count, the
in-flight ledger, and `process.accounted`: the member's descendants and the pids in its
cgroup v2, less the member, its ancestors, zombies, resident patterns, hold commands and
hook launchers). The same per-PID resident rule applies to park verification,
seal checks and resource evidence. An unmatched child counts as work and can block
sealing or handoff. Then, for a binding whose record matches the row's process, it stores:

- `claims`: every claim on this host HQ has seen the binding hold under this fence (only
  grows). A claim is the binding's when its session is one of the binding's forms
  (Claude Code: the session UUID or `claude-code:<uuid>`; parks `claude:<uuid>`; Codex:
  the native id) or its pid is the member, a descendant or in its cgroup.
- `current`: the claims held now. Closeout writes are admitted only for these.
- `park`: `all` when every claim has a park on this host by one of the binding's forms
  whose next step carries `hold:<id>`; `empty` when the binding holds no claims; `None`
  with a reason otherwise (still claimed, started by another session, no
  request-linked park, more than 32 claims, an unattributable live claim on this host).
  `handoff` is true when every linked park's next step has at least 16 bytes besides
  hold tokens, or the set is empty.

### The verifier's strong answers

Requests with a strong purpose go to `quiet_host.strong.verifier`; any unreadable fence
or qualification file exits 1, which Relay reads as unknown.

- **authorize** is true only for the local user at revision zero, before the deadline,
  for a `pending` or `active` fence whose proposal matches the frame and whose pinned
  configuration is still current (never a `save-for-shutdown` with an exemption). The
  reply carries the fence's configuration.
- **observe** answers in order: no fence; a discharge frame (positive only for a fence
  closed at exactly the frame's revision); a closed fence for an acquire frame; a frame
  whose purpose or scope differs; no guard evidence for this incarnation (no binding
  record, another process, overflow, or no entry for this hold); a changed configuration
  (`fence: lost`, `guard coverage lost`). Otherwise `fence` is `sustained` for a sealed
  binding whose harness is qualified, else `entry`; `park` is the stored disposition when
  it was collected at most 20 s ago; `resources` is true only when sealed, the ledger is
  empty and `process.accounted` finds nothing; `handoff` needs fresh park evidence and,
  for `save-for-shutdown`, a `shutdown = true` entry. `missing` is null only when all of
  those hold. A positive park observation is stamped with its collection time. Every
  observation carries `revision` (microseconds), the fence's configuration and
  `observedAt`.
- **coverage** is complete only when the fence is active and matches, the frame's, the
  fence's and the current configuration agree, and every harness declared in
  `harnesses.toml` is qualified (`sustained = true`, no gaps; `shutdown = true` for
  `save-for-shutdown`). Otherwise it lists up to four gaps, fence and configuration first.

### Strong qualification file

`local/harnesses/strong-hold-coverage.toml`, seeded by `just setup` from
`examples/harnesses/strong-hold-coverage.toml`, which lists every declared harness
unqualified. Keys per harness: `version`, `mode`, `configuration` (text), `sustained`
and `shutdown` (booleans), `gaps` (at most four strings); no other keys. The
configuration identity is `strong:` plus the first 16 hex digits of the SHA-256 of both
qualification files' bytes (length-prefixed). `request` pins it in the fence; every
later answer for that hold carries the pinned value.

### Rulings in force

These are the plan's rulings (hq-21aaa3, plan revision 6, approved 2026-12-11), as
current behaviour.

1. The fence is installed by `hq quiesce request` before Relay opens the hold, and only
   by the local user; `authorize` is true only for a matching fence.
2. Under a strong fence every call that is not a hold, control or closeout form is a
   covered write, whatever the hold's scope.
3. Closeout is an allowlist of exact forms (above).
4. A park is request-linked when its next step contains `hold:<id>`, for every applicable
   fence.
5. Park evidence is collected by `hq quiesce verify`, not the verifier, and is accepted
   for 20 s.
6. A binding's claims only grow under a fence; attribution is by session form or pid,
   and an unattributable live claim withholds park evidence.
7. `resources` needs a sealed binding, an empty ledger and nothing competing in its
   process subtree or cgroup.
8. `handoff` needs at least 16 bytes of next step besides hold tokens, and for
   `save-for-shutdown` a `shutdown = true` qualification.
9. The evidence revision is the verifier's own microsecond clock.
10. The configuration identity covers the two qualification files and is pinned per hold.
11. Strong qualification has its own operator file.
12. The guard fails closed only while a pending or active fence file exists.
13. Entrants register with `broadcast.enter`; the reply never changes a decision.
14. Strong holds have no waiter: `wait` and `extend` refuse a strong id.
15. Executable and package names stay.
16. The Stop backstop is reused and still off.
17. A fence Relay can no longer close is removed by hand.
18. Recipients use Relay's own `relay broadcast` commands, admitted as hold calls.
19. A quiet-host hold does not refuse a request-linked park a strong fence admits, nor a
    hold call for an applicable strong id (the user's ruling at approval).
20. The fence directory follows the session's `XDG_STATE_HOME` or `HOME`.
21. A strong hold has no delegated releaser.

### Checking strong holds against Relay

`tools/strong-hold-relay-smoke --relay-tree DIR [--tasks BIN]` runs HQ's strong side
against Relay's code (a tree extracted as for the quiet-host smoke) and a disposable
Tasks project, isolated under a temporary `HOME`, `XDG_*` and `RELAY_STATE_DIR` with git
kept off the host's configuration. Before the first Tasks write it checks that the
Tasks registry it sees is empty and, after, that the project's records lie inside the
run. Its checks: fixture parity (four emitted fixture verifiers through Relay's
`validBroadcastObservation` and `applyObservation`, on one hold and row: `entry-fenced`,
`quiescent`, an invalidation carrying `fence: lost`, `released`); the lifecycle (request,
refusal, receipt and acceptance on the socket, verify, a request-linked park, a busy pid
blocking the seal, the seal, `all-held`); a Relay restart with the fence still refusing;
an entrant; release; and 50 timed `observe` calls (p95 at most 500 ms). The `hq quiesce`
verbs run through a generated copy of `tools/hq` that reads the run's temporary
qualification files, and `verify` through a generated script over the real `/proc` and
a cgroup root the tool controls.

`tools/strong-hold-relay-smoke --emit-fixture-verifier OUT --case CASE` writes, into an
empty `OUT`, the HQ state for one case of Relay's writer-hold fixture
(`tools/fixtures/writer-hold/exchange.json`, copied from relay `251de1d`) and a
FIXTURE-ONLY `OUT/verifier`. It differs from the production launcher in three ways: a
fake `/proc` and cgroup root under `OUT`; the park evidence's collection time set to
each call's time; and, for the fixture id, the recipient's `bootId` (null in the
fixture, which reads unknown to HQ and to Relay's own probe) replaced by the arranged
boot id, with the original request echoed.

### Limits

- **Park evidence age.** The verifier reads park evidence up to 20 s old.
- **Takeovers.** A task released or closed by someone else while in a binding's claim
  list reads unlinked until the hold closes. A closeout write needs a verification at
  most 120 s old. A task parked since the last verification still takes notes until the
  next `hq quiesce verify` or until that verification is 120 s old, because the claims it
  found held still list it.
- **Unattributed claims.** A live claim on this host that HQ cannot attribute withholds
  park evidence from every binding until it is parked or released. Codex workers and
  sessions of harnesses other than Claude Code and Codex cannot be attributed to Tasks
  claims. The relay-identity and Codex claim and park session forms are assumptions the
  isolated run does not exercise.
- **Processes outside the cgroup.** A process moved out of the session's cgroup (for
  example by `systemd-run`) is not accounted.
- **Nothing is qualified.** Every harness ships unqualified, so no row reads
  `sustained` and no hold reads `all-held` until a qualification task fills the strong
  file. `ready-for-shutdown` stays unreachable until a harness's resource evidence is
  qualified (`shutdown`).
- **Closeout scope.** A closeout cannot commit work in progress or restore a host
  pointer.
- **Identity scope.** The configuration identity covers the two qualification files,
  not guard code or hook wiring.
- **State root.** A session whose `HOME` or `XDG_STATE_HOME` differs sees no fence.
- **Whole host.** Under any strong hold every hooked agent session on the host stops,
  whatever the hold's scope.
- **No delegated releaser.** The spec allows one, but Relay's `closeBroadcast` admits
  only the issuer or the local user, so `request` refuses `--exempt-releaser`.
- **Overlap.** Under an overlapping quiet-host hold a note or an attachment waits for
  that hold; only the park and the hold's own calls pass.
