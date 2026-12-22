# Turn pause records

Type: data model; document types 1. The public history envelope and durable root records
use version 1. The hook refuses the original version-0 active-state form, which only the
offline converter `tools/turn-pause-migrate` reads. This covers the fields that
`hq pause history` and `hq pause list` return and the private state behind them. See the
[turn-pause guide](turn-pause.md) for limits, pauses, spend signals and diagnosis.

## Public history query envelope

`hq pause history --json` and `hq pause list --json` return this envelope. The
[guide](turn-pause.md#limits-and-turn-boundaries) gives their filters. Malformed state or
an unknown version fails the query.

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

## Transition records

Each event has exactly version, harness, root, generation, turn, sequence, host,
at, kind, reason, snapshot, notification and source. Version is 1; source is hook;
turn and sequence are positive integers; time is finite nonnegative epoch seconds.
Identity strings are nonempty and bounded. Each kind permits only its declared
reasons, not arbitrary event text:

| Kind | Reasons |
| --- | --- |
| `turn_start` | `genuine_user`, `implicit` |
| `warning` | `active`, `calls`, `spawns`, `compactions`, `spend` |
| `enforced_pause` | `active`, `calls`, `spawns`, `compactions`, `limits-changed`, `spend` |
| `notification` | `null` |
| `turn_reset` | `genuine_user` |
| `turn_resume` | `genuine_user` |
| `session_end` | `session_end`, `idle` |

A non-null snapshot `paused` takes an `enforced_pause` reason. A `spend` warning is used
only for prompt injections of a due, not pending, episode on the receiving turn.

## Snapshots

A snapshot is null or has active/calls/spawns/compactions `{used,limit}` pairs,
limits_sha, paused, counted and scopes. Counted metrics have finite nonnegative
usage; uncounted usage must be null. Counts/limits use integer values except active
time usage. Scope labels distinguish tree_active_seconds, root_attempts,
tree_started and root compactions. Compaction countability is a recorded boolean.

## Notifications

Notification is null or has outcome, error_code, desktop, relay, receipt and
pause_sequence. Outcomes are pending/attempted/error/unknown; error_code is null or
notify_failed. Desktop/relay/receipt are unknown: a committed notification attempt
is never a delivery acknowledgement. pause_sequence binds the attempt to its event.

## Turn summaries

`hq pause list` derives one row per turn from its retained events in the window. It
fabricates no turn for an unobserved root.

| Field | Meaning |
| --- | --- |
| `harness`, `root`, `generation`, `turn` | The turn's identity |
| `host` | Host of its last event |
| `started_at`, `origin` | Time and reason of its `turn_start`, null when not observed |
| `ended_at`, `end_kind`, `end_reason` | Its last `turn_reset`, `turn_resume` or `session_end`, null without one |
| `first_event_at`, `last_event_at`, `last_sequence` | Its first and last events |
| `event_count`, `event_kinds` | How many events, and their kinds in order |
| `warnings` | Reasons of its warnings, in order |
| `enforced_pause` | Reason of its first enforced pause, or null |
| `notification`, `snapshot` | The last non-null value of each, or null |
| `root_active`, `root_ended_at` | Whether the root is still active, and when it ended or null |
| `truncated` | Whether its start is unobserved or its events reach the root's dropped ones |

## Private durable state

State lives below XDG_STATE_HOME/hq/pause, or the home .local/state fallback,
with private directory/file permissions and locked atomic writes. These private
implementation records are validated by tools/turn_pause/state.py; public
history omits cwd, private schedule material, `spend`, `spend_cache`,
`spend_snapshot` and `.spend-host.json`.

### Root records

Version 1 roots hold version, harness, root, generation, created_at, turn_serial,
event_serial, state, ended_at, events, dropped_count, dropped_through, prompt_guards
and optional `spend` (`{episode, seen_value, delivered_value, acked_value}`). `spend`
is serialized immediately before `prompt_guards` and omitted when null, keeping
version 1 compatible with pre-spend records and preserving the
`prompt_guards`-immediately-before-`events` splice marker that `_LazyEvents` uses to
avoid parsing historical events on hot calls. Generation distinguishes root-store
lifetimes; serials order turns/events; dropped metadata records truncation instead of
pretending full retention.

### Session links

The `links/` directory holds one version-1 link per session seen (`harness`,
`session`, the harness `pid` the decision was made for, `root` as `[harness, session]`
or null, and `via`: `environ`, `hook-env` or `ancestry`, null without a root); links
unwritten for 30 days are removed at a root's session end, at most 32 per pass, and
root listing skips the directory.

### Host spend latch

Beside the root records, the dot-prefixed `.spend-host.json` (locked via
`.spend-host.lock`) holds host-level `seen_fresh` and the active `outage` latch
(`{state, alerted_at, outcome, error}` or null); root listing, pruning and
`history`/`list` skip dot-prefixed entries.

### Active state

Active state contains harness/root, current turn, paused reason, grace usage,
worker IDs/names, scheduled cron/wakeup state, harness pid/cwd, notification
status, budget note, and optional `spend_cache` (cached signal plus
`(st_mtime_ns, st_size, st_ino)` identity) and `spend_snapshot` (the paused
turn's spend entry snapshot, cleared when the next turn starts), both omitted
when null, and `other_pids` (live prompting processes beside the harness pid),
omitted when empty. A turn records started/last time, limits/digest, active/call/spawn/
compaction usage, in-flight calls/tools, spawn keys and warned metrics.

### Prompt guards

prompt_guards has cron digests and wake rows `[digest,not_before,not_after]`.
Digests are SHA-256 fingerprints of stripped prompt text, not anonymization.
Ending/idle clearing retains known guards; a genuine resume clears them until
fresh schedule evidence arrives. Expired windows/evicted records cannot establish
historical provenance.

### Retention and rejection

Ended roots expire lazily after 30 days or beyond 512 roots, with at most 32
maintenance mutations per pass. An individual root retains at most 128 events
and 131072 encoded bytes. Seven-day idle clearing ends abandoned active state;
maintenance does not make an old end look recent. Repeated/malformed JSON keys,
invalid types, private metadata leaks and unsupported versions are errors.
