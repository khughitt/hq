# Turn accounting and pause diagnostics

Type: guide, data model; document types 1. The public history envelope and durable
root records use version 1; the reader/converter also handles the original version-0
active-state form. This describes current code, not every host's activation state.
See [capabilities](harness-capabilities.md) for hook coverage and
[test execution](test-execution.md) for the verification route. Quiet-host holds keep
separate state, and their release never resets a pause ([quiet-host holds](quiet-host.md)).

## Limits and turn boundaries

```text
hq pause limits [--json]
hq pause status [--session ID] [--json]
hq pause history [--session ROOT] [--harness claude-code|codex]
hq pause list [--session ROOT] [--harness claude-code|codex]
```

History and list show coverage, records and diagnostics in separate sections.
The text wraps at the available width and uses 100 columns when it is unknown.

Current defaults are 57,600 active seconds (16 hours), 2,000 root call attempts,
60 tree spawns and two root compactions. Active/calls/spawns are enforced only
when strictly above their limit; exact equality is allowed. Compactions are
advisory. Warnings start at 75% and authorize continued work within limits;
a warning alone is not a pause or request for a new budget.

Calls count the root controller's attempts, including refusals, not workers' tool
calls. Spawns count started children across the tree, deduplicated by native keys.
A session launched from a hooked session's shell tool (`codex exec`, `claude -p`) counts
under that session's root: one spawn for each launched process, no root calls, and the
root's pause refuses its tool calls ([shell-launched sessions](#shell-launched-sessions)).
The launcher's wait for it counts as the launcher's active time.
Active time advances for in-flight work and short idle gaps; user-input waits are
excluded. Countability depends on observed native hooks; an uncounted value is
unknown/null, never a guessed zero. Record manual unhooked counts separately.

A genuine root human prompt begins/resumes a turn. Worker/injected messages and
known scheduled wake prompts do not reset it. First-line budget text can scale
unnamed counts; explicit counts override that scaling. Preserve exact prompt
syntax and unknown counters; do not edit state/limits or start another controller
to avoid a crossed limit. Actual policy decisions belong to the governing global
instructions, not to inference from a warning message.

To set a turn budget, put this on its own first line of your human prompt:

```text
budget: 12h, 2000 calls, 80 agents, 4 compactions
```

This is a prompt line, not a shell command. Budget text later in the prompt or
inside quoted, fenced or pasted material sets no budget, and `budget:` lines
neither scale nor lift spend pauses.

Status first resolves an explicit/native session ID (workers and linked
shell-launched sessions map to their root; the line then ends with
`linked:<harness>:<session>-><root harness>:<root>` and the JSON carries `linked`),
then newest cwd state, then main-checkout state for a linked worktree, and
includes a `spend` diagnostic read directly from the signal file, root record
and host outage latch rather than the hook's active-state cache. Missing state
fails with what was searched. History/list instead query all local roots without
that cwd/session fallback. History is transition evidence, not proof of human
receipt or full coverage of agent-initiated stops.

## Shell-launched sessions

Both harnesses export their session id to the commands their shell tools run
(`CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`), so a session launched there starts
with its launcher's id in its harness process's environment. The hook decides once,
for a session and the harness process it runs under, whether the session is a child
of another session's root, and keeps the decision in `links/<harness>-<session>.json`
below the state directory. A session that another process resumes is decided again.

Candidates are read in this order:

1. The session variables in the harness process's initial environment
   (`/proc/<pid>/environ`). Claude Code overwrites its own variable in the
   environment its hooks see, so only the initial environment names a Claude Code
   launcher.
2. The hook's own environment, only when that file cannot be read.
3. When no token leads to a live root: the session whose link was decided for the
   nearest harness process above this one. A launch with a stripped environment
   keeps its place in the process tree.

A token naming the session itself is no parent, and neither is a candidate that
leads back to the session's own root. A candidate resolves through its own
link (a child of a child lands in the same root), its root record, or the root that
lists it as a native worker. The session links only when that root has active state
at that moment; when several candidates resolve to different live roots, the most
recently created root wins. Otherwise the session is its own root.

A linked child's events go to its root's record under the agent name
`<harness>:<session>` (its native subagents `<harness>:<session>/<agent_id>`). Its
payloads are read as its own harness shapes them; the record, history, compaction
count and spend signal are the root's. A new link is written once the root's record
holds the child's spawn, so a first call that fails is decided again. For the root
this means:

| Root's record | Effect of a linked child |
| --- | --- |
| Turn, budget, pause, spend acknowledgement | None: its prompt is an injected prompt. |
| Limit warnings | None: a due warning waits for a call that is not a linked child's. |
| Root calls, compactions | None. |
| Spawns | One for each launched process, counted when the link is decided, plus its native subagents. A child that outlives the turn is not counted again. |
| Active time | Its hook events advance the turn's clock. Its tool calls are judged but not kept in flight: a killed child fires no hook, and an open call would count idle time in full. |
| Cwd, harness pids, scheduled prompts, worker names | None. |
| Session end | None. The root's end leaves the child bound to it. |

While the root is paused, the child's calls get the child pause text and the paused
allowlist, with its own harness process as the only process tree it may stop. After
the root ends, the child's calls are refused except bookkeeping, until a genuine
prompt resumes the root.

obs measures a shell-launched session as a spend tree of its own, keyed by its own
session. A spend signal for the root's tree pauses the tree, the child included. A
fresh signal for the child's own tree refuses that child's calls under the paused
allowlist, with its own measurement, for as long as the signal stays fresh; it does
not pause the root, writes no history event and sends no notification of its own
(obs alerts the desktop), and no prompt acknowledges it.

Not linked, and so still roots with their own limits:

- a launch with a stripped environment inside a pid namespace (a Codex
  `workspace-write` sandbox), where neither a token nor the process tree shows the
  launcher; a launch recipe keeps the launcher's session variable to stay linked;
- a session whose launcher's root is unhooked or has no active state at launch;
- a launch that resumes the launching session's own id;
- a session started outside the launcher's process tree (`systemd-run`, a terminal
  another process owns).

Not probed: a Codex session hosted by the shared background server (started without
`--no-daemon`). The harness process the hook finds would be the server, whose
initial environment is that of whoever started it first, so every session it hosts
would be decided from that environment.

An interactive session a person starts in a shell that still carries a live root's
session variable links like any other child: it sets no budget, is refused while
that root is paused, and after that root ends is refused everything but bookkeeping
for the life of its process. Start it with those variables unset to keep it a root.

A link file that cannot be parsed, or is not a regular file, refuses its session's
tool calls until it is removed. It also refuses every session whose decision has to
scan the links (a stripped-environment launch, or any session with a harness
process above it); an unreadable root record does the same for a session whose
token names a session with no record of its own. The refusal names the file.

## Spend signals

On `PreToolUse` and `UserPromptSubmit`, the hook stats `spend-signals.json`
under `XDG_STATE_HOME/obs` (or the home `.local/state/obs` fallback) and parses
schema 1 only when `(st_mtime_ns, st_size, st_ino)` changes; when a fresh
resolved entry for `<harness>:<root>` (including in a `partial` run) is due and
no counter limit pauses first, `PreToolUse` pauses the turn with
reason `spend`, formatting root refusals (`turn paused: spend...`) from the
turn's snapshot to stop started work, record value/threshold/episode with
single-line `tasks note` calls, park `--waiting-on user --reason decision` with an inline `question` decision,
report the signal and end the turn, while children get the child pause text
naming `spend` (a child-only pause leaves `delivered_value` null). Only a
genuine root human prompt lifts and acknowledges a delivered pause at
`max(seen_value, delivered_value)`; an episode that opened or went undelivered
while idle is instead injected on the next genuine root prompt as
`additionalContext` (`turn-pause: spend signal...`, setting
`delivered_value = acked_value = value` and recording `warning`/`spend` on the
new turn) so the controller reports and investigates in that turn before
resuming original work, and an acknowledged episode pauses again only at
`value >= 2 * acked_value` while a new episode id replaces the record. Missing,
stale or malformed signals fail open for tool calls and appear in
`hq pause status` as `absent` (never seen fresh on the host), `vanished`
(missing after a fresh sighting), `unreadable`, `stale` or `fresh`; `vanished`,
`unreadable` and `stale` send one desktop alert per outage via the host latch
(retrying failed alerts at most hourly until a fresh signal clears it). Stopping
the producer (`systemctl --user stop obs-spend.timer`) is the immediate off
switch — the file turns stale within `stale_after_ms`, alerting once and pausing
nothing — whereas reverting code is unsupported once `spend` fields or history
reasons have been written, so defects are fixed forward.

## Public history query envelope

History/list accept --since/--until RFC 3339 timestamps with explicit UTC offsets,
forming [since, until), -n from 1–1000 (default 50), and --json. Invalid ranges,
naive timestamps, malformed state or unknown versions fail rather than yielding an
apparently empty history. Queries read no transcripts and create no state store.

| Field | Meaning |
| --- | --- |
| version | Integer 1 |
| observed_at | Observation time as UTC epoch seconds |
| host | Executing host |
| coverage | Status available/partial/unavailable, local_store scope, per_root_atomic observation, root/event bounds, dropped events, unobserved roots and disappeared files |
| window | Applied filters and requested range |
| events or summaries | Bounded matching transition records or derived per-turn rows |
| truncated | Whether retained data/limits truncate the answer |
| retention | Store bounds: 30 days, 512 ended roots, 128 events, 131072 bytes and 32 maintenance mutations |
| cleanup_debt | Remaining bounded-maintenance work |
| diagnostics | Explicit limits/errors in the observation |

A missing store reports unavailable coverage, not zero interruptions. Events order
newest first by time/harness/root/generation/turn/sequence. Summaries order by last
retained event and identify incomplete or unobserved roots explicitly.

## Transition records and snapshots

Each event has exactly version, harness, root, generation, turn, sequence, host,
at, kind, reason, snapshot, notification and source. Version is 1; source is hook;
turn and sequence are positive integers; time is finite nonnegative epoch seconds.
Identity strings are nonempty and bounded. Accepted transitions are turn_start,
warning, enforced_pause, notification, turn_reset, turn_resume and session_end;
each permits only its declared reasons, not arbitrary event text. `enforced_pause`
(and snapshot `paused` when non-null) permits `active`, `calls`, `spawns`,
`compactions`, `limits-changed` and `spend`; `warning` permits `active`, `calls`,
`spawns`, `compactions` and `spend`, where `spend` is used only for prompt
injections of a due, not pending, episode on the receiving turn.

A snapshot is null or has active/calls/spawns/compactions `{used,limit}` pairs,
limits_sha, paused, counted and scopes. Counted metrics have finite nonnegative
usage; uncounted usage must be null. Counts/limits use integer values except active
time usage. Scope labels distinguish tree_active_seconds, root_attempts,
tree_started and root compactions. Compaction countability is a recorded boolean.

Notification is null or has outcome, error_code, desktop, relay, receipt and
pause_sequence. Outcomes are pending/attempted/error/unknown; error_code is null or
notify_failed. Desktop/relay/receipt are unknown: a committed notification attempt
is never a delivery acknowledgement. pause_sequence binds the attempt to its event.

Summaries identify harness/root/generation/turn and report nullable start/end,
origin, ending kind/reason, event counts/kinds, warnings, enforced pause,
notification, snapshot, root-active/ended metadata and truncation. A summary is
built only from observed transitions; it fabricates no turn for an unobserved root.

## Private durable state

State lives below XDG_STATE_HOME/hq/pause, or the home .local/state fallback,
with private directory/file permissions and locked atomic writes. Version 1 roots
hold version, harness, root, generation, created_at, turn_serial, event_serial,
state, ended_at, events, dropped_count, dropped_through, prompt_guards and
optional `spend` (`{episode, seen_value, delivered_value, acked_value}`). `spend`
is serialized immediately before `prompt_guards` and omitted when null, keeping
version 1 compatible with pre-spend records and preserving the
`prompt_guards`-immediately-before-`events` splice marker that `_LazyEvents` uses
to avoid parsing historical events on hot calls. Generation distinguishes
root-store lifetimes; serials order turns/events; dropped metadata records
truncation instead of pretending full retention. The `links/` directory holds one
version-1 link per session seen (`harness`, `session`, the harness `pid` the decision
was made for, `root` as `[harness, session]` or null, and `via`: `environ`,
`hook-env` or `ancestry`, null without a root); links unwritten for 30 days are
removed at a root's session end, at most 32 per pass, and root listing skips the
directory. Beside the root records, the
dot-prefixed `.spend-host.json` (locked via `.spend-host.lock`) holds host-level
`seen_fresh` and the active `outage` latch (`{state, alerted_at, outcome, error}`
or null); root listing, pruning and `history`/`list` skip dot-prefixed entries.

Active state contains harness/root, current turn, paused reason, grace usage,
worker IDs/names, scheduled cron/wakeup state, harness pid/cwd, notification
status, budget note, and optional `spend_cache` (cached signal plus
`(st_mtime_ns, st_size, st_ino)` identity) and `spend_snapshot` (the paused
turn's spend entry snapshot, cleared when the next turn starts), both omitted
when null, and `other_pids` (live prompting processes beside the harness pid),
omitted when empty. A turn records started/last time, limits/digest, active/call/spawn/
compaction usage, in-flight calls/tools, spawn keys and warned metrics. Alongside
the pause state directory, turn limits, capabilities snapshot and hook wiring,
the four `obs` spend files under `XDG_STATE_HOME/obs` (or the home
`.local/state/obs` fallback) — `spend-signals.json`, `spend-baseline.json`,
`spend-state.json` and `spend.lock` — are protected paths. These private
implementation records are validated by tools/turn_pause/state.py; public
history omits cwd, private schedule material, `spend`, `spend_cache`,
`spend_snapshot` and `.spend-host.json`.

prompt_guards has cron digests and wake rows `[digest,not_before,not_after]`.
Digests are SHA-256 fingerprints of stripped prompt text, not anonymization.
Ending/idle clearing retains known guards; a genuine resume clears them until
fresh schedule evidence arrives. Late tool calls on an ended root are refused,
except the bookkeeping class below (so a wrong refusal can be reported).
A session resumed in a second process has one root in both, sharing its turn,
counters and any pause. The root keeps the live processes with a genuine prompt in
it, and one's SessionEnd ends the root only when no other is left running.
Expired windows/evicted records cannot establish historical provenance.

Ended roots expire lazily after 30 days or beyond 512 roots, with at most 32
maintenance mutations per pass. An individual root retains at most 128 events
and 131072 encoded bytes. Seven-day idle clearing ends abandoned active state;
maintenance does not make an old end look recent. Repeated/malformed JSON keys,
invalid types, private metadata leaks and unsupported versions are errors.

## Diagnosis and protected reads

A recorded pause proves a prepared refusal, not that an unhooked tool obeyed it.
Use status/limits for bookkeeping; history/list are reads and spend the paused
read grace (25), as do permitted literal filesystem inspections. Read-only access
never authorizes writes or clears a pause. Allowed readers use concrete paths and
restricted options; wrappers, redirection, glob expansion and compound actions
are not equivalent to a validated single read.

A call that names a protected path without being a validated read is refused, paused
or not. The refusal names, never repeating a path or host:

| Part | Values |
| --- | --- |
| Category | `pause-state`, `turn-limits`, `facts-snapshot`, `hook-wiring` or `spend-state`; every one that matched. |
| Input key | The tool and its top-level input key, such as `Bash.command` or `Write.content`, with the line of the first match in a multi-line command. |
| Rule | What kept it from being a validated read: compound shell syntax, a tilde path, an unsupported program, a disallowed option, extra Bash metadata, remote ssh, a non-reader tool and the like. Where it can see past an operator or a tilde it names the program too. |
| Advice | The route for that kind of call, below. |

A tool, input key or program outside the diagnosis's own lists goes unnamed, since any
name can also be a private host's. A call over 1,048,576 decoded characters, counted over
its keys and values, or over 20,000 JSON nodes, keys included, gets a fixed refusal
without these parts: a hook slower than the harness's timeout would let the call run.

Supported routes:

- **Batches.** Give the protected read its own call. One `cat` or `readlink -f` takes
  several paths, and Codex can run several `exec_command` calls in parallel. Claude Code
  also has native Read, Grep and Glob.
- **Host-pointer audits.** Split the audit instead of dropping the protected files from
  it: run `rg` or `find` over the unprotected directories (launchers, user units, the
  Codex `config.toml`), then `readlink -f` and `cat` the concrete harness hook and
  settings files in calls of their own. Claude Code can search those with native Grep.
- **Text that mentions a path.** The guard matches every string of every tool's input,
  paused or not: an agent prompt, a message, file content, an edit's old or new text, a
  Bash description, a heredoc, the text of a `tasks` note. Reword it without the literal
  path. Only the protected files are closed to mutation, not the record or document the
  call was writing.
- **Digests and pins.** No validated read gives the digest of a deployed protected file
  (`sha256sum`, `relay pairs --target`). Cite the source revision it comes from, which
  shows what was committed and not the deployed bytes, or hand the command to the
  operator.
- **Other hosts.** Validated reads are local-only; `ssh` is refused when its command
  names a protected path. Hand the check to the operator of that host or report the
  host as unresolved.

A handoff sent through a tool is scanned like any other input, so it cannot carry the
exact path: describe the file there, or put the command in the reply text.

Single-line tasks note, tasks park and tasks feedback commands remain bookkeeping
after read grace is exhausted. Their command text is limited to 16,384 characters;
split longer pause reports across note calls. Workspace file writes and structured
question tools remain refused while paused. Put the durable handoff in task notes
and the continuation decision, including any exact budget first line, in the
closing assistant message. Other task mutations remain refused.

Before worktree disposal inspect declared launchers, user units and config includes
for targets into the worktree, including embedded paths. Resolve literal entries;
unreadable or uninspected pointers are unresolved, not clean. Never repoint a
shared launcher for a test. State conversion/live activation requires its own
approved quiescent window and exact backups; inspect current main and owner
records instead of running a historical activation document as a live recipe.

## Historical replay

`tools/turn-pause-replay` accepts a start and end timestamp or `--all`.
It reads Claude Code root transcripts and their subagents, and Codex root
rollouts from the personal live and archived stores. Native Codex session
headers link descendants across personal and work stores, including archives.
Descendant discovery uses the indexed population of physical files and skips
transcript aliases and linked subdirectories.
Replay resolves the whole ancestry before applying the file modification-time
window, so a recent grandchild can still belong to a root through an older
worker. The command feeds decoded records through the hook's turn engine.
