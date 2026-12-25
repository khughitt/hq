# Sessions and transcript evidence

Type: guide; document types 1. [Find and resume a session](#find-and-resume),
interpret its transcript and [extract episodes](#episode-extraction). For checkout
moves, use the [remap runbook](remap.md). See the
[decoder protocol](harness-evidence.md) for programmatic reads,
[capabilities](harness-capabilities.md) for observed support,
[session-log cases](session-log-cases.md) for synthetic examples and
[session archive](session-archive.md) for custody.

## Declared homes

`tools/hq homes --json` publishes the home and transcript store registry in
`homes.toml`. The output is one JSON object with `schema: 1` and a `homes`
object keyed by stable home names such as `claude-work` and `codex`.
Each entry has four fields.

- `harness` with the canonical slug `claude-code`, `codex`, `agy` or `pi`.
- `profile` with the declared value `personal` or `work`.
- `path` with the absolute harness home path.
- `stores` with absolute paths keyed by `live` and, for Codex, `archived`.

`--pretty` prints the same registry as a table. The command expands manifest paths against the current user's home. It reports
declarations even when the directories are absent, and exits nonzero with a
diagnostic on stderr if the manifest cannot be read or is invalid. Consumers can
use the home keys and profiles directly.

For checkout moves, see the [session-store remap runbook](remap.md).

## Find and resume

On a records-enrolled host, resume checks the recorded checkout and configured
workspace arguments through `ops-policy route-resume` before executing the
harness. The native agy and Pi entry points also check their local workspace.
When a checkout's records are served by another host, use an authenticated
session on that host and resume there.

```sh
tools/hq sessions --pretty --color=auto
tools/hq sessions --pretty -n 40 --harness codex --home personal --here
tools/hq sessions --pretty --task grain-68b7d2
tools/hq sessions --archived               # JSON, the default
tools/hq sessions --task grain-68b7d2 -i
tools/hq sessions -i
```

The list uses each harness's native metadata without keeping its own index.
Interactive selection uses fzf when available and otherwise a numbered prompt.
It resumes in the recorded home and cwd only after rechecking cwd and transcript;
a disappeared path refuses rather than launching elsewhere. A closed output pipe
also refuses launch. Per-home flags come from tools/hq.toml; HQ_CONFIG selects an
alternate configuration for isolated tests. Read errors or unexpected native
schema types fail visibly instead of producing an empty list.

| Adapter | Metadata | Transcript |
| --- | --- | --- |
| claude | Home history.jsonl | projects/*/SESSION.jsonl; child files under subagents/ |
| codex | Home state_5.sqlite threads | sessions/ or archived_sessions/ rollout JSONL |
| agy | conversation_summaries.db | brain/CONVERSATION/.system_generated/logs/transcript_full.jsonl |
| pi | each file's `session` header | sessions/CWD-SLUG/TIMESTAMP_SESSION.jsonl under ~/.pi/agent |
| crush | Per-project `sessions` rows and `projects.json` | Canonical Crush SQLite database |
| opencode | `session_v2` and `session` rows | Channel-specific OpenCode SQLite databases |

Personal/work homes are distinct; agy and pi have one home each. A work resume sets
the selected harness's home variable, while a personal resume clears every adapter's
override (CLAUDE_CONFIG_DIR, CODEX_HOME and PI_CODING_AGENT_DIR).
Agy's workspace, title and parent identity come from its summaries database.

Pi keeps no index: the list reads the files pi's own picker reads, `*.jsonl` directly
inside each directory under `sessions/`, and a missing `sessions/` lists nothing.
An empty file, which pi creates just before writing the header and which a kill can
leave behind, is counted as excluded (`empty`) rather than listed.
The first line must be a version-3 `session` header with an id, a zoned
timestamp and an absolute cwd; anything else stops the list, naming the file. The
label is pi's own: the latest `session_info` name (an empty name clears it), else the
first user message's text. Recency is the file's mtime, the time of its last
appended entry; pi's picker orders by the last message instead. The id column shows
the random tail of the UUIDv7. Resume runs `pi --session FILE`, which opens that file
whatever its cwd directory. Every pi session is listed: the header does not say
whether a run was interactive (`session-metadata-marks-headless` is false), and pi
has no child conversations. Sessions pi wrote elsewhere (`--session-dir`,
PI_CODING_AGENT_SESSION_DIR or a `sessionDir` setting) are not listed.

Filters include harness, home, current checkout, a tasks record (`--task <task-id>`), and archived Codex or OpenCode sessions. Missing interactive
previews and native non-interactive sessions are excluded as the adapters specify;
this list is not a complete transcript search. The footer reports omitted records,
absent homes and unresolved cwd locations.

`--task <task-id>` queries `tasks show --no-fetch --json -- <task-id>` and extracts
referenced sessions in ownership order: `claim.session` (and distinct
`claim.root_session`), `park.session`, then stamped `notes[].harness_session` (and
distinct `root_session`) newest-first, deduplicated on first appearance. Known
harness aliases (such as `claude:` in a park entry) normalize to their canonical
slug, and a bare untagged `claim.session` infers its harness from matching task
references or falls back to scanning the selected stores. Each reference is looked
up across its adapter's declared personal and work homes, and matched resumable
sessions keep ownership order ahead of recency. Unmatched or non-resumable task
sessions are reported in the footer by `<slug>:<id>` and reason (adapter exclusion
reason, `archived; pass --archived` when an archived Codex or OpenCode match exists
without `--archived`, `unknown harness slug`, `outside --here`, or `absent on this
host` with `claim.host`/`park.host` when recorded). If zero resumable sessions
match, the command exits non-zero with those diagnostics. When the task has an
active `claim.live == true`, the footer surfaces the active claim (naming this host
and pid or unverified detail, or the remote host). `--task <task-id> -i` always
opens the picker, even for a single match, so the session's home, cwd, active-claim
notice, and any unmatched or other-host diagnostics are visible before resuming
through the same guarded launch path.

### Output formats

Every `hq` command takes `--json`, `--pretty` and `--color auto|always|never`, before or
after the command, under the shared CLI contract (ops `docs/cli-conventions.md`).

| Command | Default |
| --- | --- |
| `sessions`, `usage`, `homes` | JSON |
| `pause`, `quiesce` | text |
| `remap` | text only; `--json` is refused |

`sessions -i` is always for a person: it ignores `HQ_FORMAT` and refuses `--json`.

| Setting | Values | Effect |
| --- | --- | --- |
| `HQ_FORMAT` | `json`, `pretty` | the format when no flag names one |
| `HQ_COLOR` | `auto`, `always`, `never` | the colour when no flag names one; `never` when unset |
| `HQ_TEXT_SIZING` | `auto`, `always`, `never` | scaled project names; `auto` when unset |

A nonempty `NO_COLOR` turns colour off unless `--color always` is given. Any other
value of a setting is a usage error (exit 2). For a personal default, set
`HQ_FORMAT=pretty` and `HQ_COLOR=auto` in an interactive shell only, so scripts keep JSON.
With JSON output a failure of `sessions` or `homes` is one
`{"error": {"kind", "detail"}}` object on stderr and exit 1; `usage` reports an account's
failure in its report, and `pause` and `quiesce` failures are still text. Bare `hq` prints its help on stderr and exits 2.

The JSON listing has `sessions`, `total`, `unresolved_cwds`, `warnings` and the coverage counts. `warnings` holds what `tasks list`
reported it could not read, when some task links may be missing. Each
session has `project`, `worktree`, `relpath`, `harness`, `home`, `profile`, `id`,
`updated` (null outside the calendar), `archived`, `cwd`, `cwd_missing`, `transcript`,
`task` and the whole `prompt`.

### The pretty listing

Columns are project, harness, session, time, task and prompt. `--show-home` adds the personal
or work home after the harness. A cwd outside every project shows the end of its path. A
worktree or a directory below the project root appears before the prompt as
`@worktree/path`, after `(cwd missing)` when the directory is gone. A worktree named for the
task shown is left out, and a long location is cut to leave room for the text after it.

Each session is one line, cut at the terminal width, or at 100 columns when the width is
unknown. The task title and the prompt take a column each when 60 cells remain beside the
other columns. With less room they share one, headed `title or prompt`: a session shows its
title, or its prompt when no task is linked. `--json` always has both. Only when fewer than
16 cells remain does the text go below the columns. The footer names only what was left out.

The task comes from one `tasks list --all-projects` read. The strongest evidence wins,
and JSON names it in `task.via`:

1. `claim`: the session holds the task's live claim.
2. `park`: the session parked the task; the newest park wins.
3. `worktree`: the session's worktree is named for the task.
4. `prompt`: the first prompt names exactly one open task.

The last two are inferences, so the listing dims their titles. Only open tasks are
linked, so a session whose task has closed shows none.

Project names and locations resolve through one `tasks resolve` call. A missing or
invalid answer from `tasks` stops the command, unless there is no session to show.
Project names take their registry colour. The time takes that project's hue too, vivid
for a fresh session and near gray by 90 days. RGB colours and xterm-256 indices come from
`tasks resolve` (`color` and `color_256`); a coloured project without a valid terminal
index stops the listing. In kitty, outside tmux and with colour on, names are scaled by
their project's task total as `tasks projects --pretty` does. A scaled name is two terminal
rows tall, and the session's text is drawn at normal size centred over the same two rows, so
that name and text share a midline. The picker keeps one
selectable row per session and never scales names.

### Crush registry, protected reads and resume

Run `tools/hq sessions --harness crush` to list root sessions. Crush's
`projects.json` is under `CRUSH_GLOBAL_DATA` when set, otherwise under
`$XDG_DATA_HOME/crush` or `~/.local/share/crush`. Registry entries resolve
relative data directories against the registered workspace. The picker deduplicates
canonical databases and prefers the workspace associated with the default
project database. It counts child sessions, stale database paths and ambiguous
shared workspaces. Empty root sessions with valid metadata appear in the list.
Workspace attribution comes from the registry at session scope.

The picker, archive and episode reader require Linux, Bubblewrap with `--bind-fd`
and a local filesystem with working SQLite locks and Linux file leases. With both
WAL sidecars present, SQLite opens read-only mounts of the admitted database and
sidecars inside a private namespace. Otherwise a kernel read lease protects a
copy for SQLite to open in private scratch. A containment failure, conflicting
writer or changed store identity produces a visible error. Each database has its
own SQLite read transaction. Cross-host sync does not provide SQLite lock coordination.

HQ qualifies resume against the pinned Crush v0.104.0 launch code. It checks
the resolved executable version and the selected database identity and native
root session, then sets `CRUSH_CLIENT_SERVER=false` and passes explicit
`--cwd`, `--data-dir` and `--session`. The selected canonical file must have
Crush's fixed filename `crush.db`. The default Crush flag list is empty and
HQ permits `--debug` and `-d`. An installed version outside that qualification
can still list sessions. Actual native launch opens writable state. The
qualification covers routing and the fixture launch contract. [Pinned launch routing](https://github.com/charmbracelet/crush/blob/v0.104.0/internal/cmd/root.go#L321-L470)

### OpenCode database discovery and resume

Run `tools/hq sessions --harness opencode` to list root sessions from
`opencode.db` and `opencode-local.db` under `$XDG_DATA_HOME/opencode` or
`~/.local/share/opencode`. When a database contains a migrated ID, its
`session_v2` row takes precedence over its `session` row. Use `--archived` to
include archived sessions. The list leaves untitled sessions blank and reports
absent databases in the footer. Workspace comes from the recorded directory.
OpenCode shares the protected SQLite reader described above.

The picker qualifies OpenCode v2.4.3. It pins `OPENCODE_DB` to the selected
database, checks `opencode debug paths db`, and rechecks the store identity
and session metadata. It starts the selected session in the recorded directory
with `--standalone` so it uses the selected database instead of a shared service.
A legacy-only row remains available for listing, archive and transcript review.
Resume requires a v2 row in the selected database. HQ leaves native schema
migration to OpenCode. [OpenCode CLI database and standalone routing](https://opencode.ai/docs/cli/)

## Standalone transcript decoder

To list transcript files without launching a session, run the decoder from
the checkout root. This example reads the synthetic stores.

```sh
tools/harness-evidence discover --home tools/fixtures/session-logs/home
```

Choose a [decoder profile](harness-evidence.md#choose-a-command) to inspect
the records. For Crush and OpenCode databases, use the [picker](#find-and-resume) or
[episode extraction](#episode-extraction).

## Read evidence, not mentions

The session-logs skill is the operational store/record reference. Claude records
can split one message across several API blocks and carry copied request blobs;
pair tools by call ID and distinguish a resume copy from a new ask. Codex uses
session_meta, turn_context, response_item and event_msg; runtime attribution comes
from the relevant turn context, not creation defaults or requested spawn arguments.
Agy records positional tool calls/results and later SYSTEM_MESSAGE completions.

A lifecycle note's harness_session stamp anchors task evidence. Without a stamp,
search actual successful tasks command calls and their outputs; a title, injected
instruction, command input or assistant mention does not prove ownership or success.
Parent session IDs, SDK dispatch IDs and message-thread parent fields are different
links. Missing/ambiguous parents, malformed/truncated records and unreadable stores
must remain explicit coverage limits. Empty matches with incomplete coverage mean
unknown, not proven absence. See the [SL1–SL11 cases](session-log-cases.md#cases)
before changing a reader.

Local transcripts can contain credentials, private paths and raw tool outputs.
Use synthetic fixtures for tests and keep raw investigative evidence private.
Do not copy a transcript into a public guide or assume that a pasted tool-result
block is a human instruction. Native metadata and wrappers matter to attribution.

## Episode extraction

agents/bin/session-episodes reads local stores and task records to produce the
content-free episode input consumed by obs. Invoke it by explicit path:

```text
agents/bin/session-episodes extract --out FILE [--since DAYS] [--project PREFIX]
agents/bin/session-episodes show ID --episodes FILE
agents/bin/session-episodes confirm ID yes|no --episodes FILE
agents/bin/session-episodes label ID yes|no --episodes FILE
```

Extraction writes the episode file and review sidecars; it does not mutate source
stores. Retain stderr coverage/provenance, review unconfirmed start outputs with
show/confirm, review status-question positives and a sample of negatives, then
re-extract before handing over. Passing a byte search is not enough for escaped
JSON text; an expected successful command's output must belong to that call.

The tool's default stores cover Claude Code and Codex. Select agy, pi,
Crush or OpenCode explicitly with `--harness`. The measured default applies through the
flow-trial-1 readout (2027-02-16). SESSION_LOGS_CLAUDE, SESSION_LOGS_CODEX,
SESSION_LOGS_AGY and SESSION_LOGS_PI (pi's `sessions/` directory) select isolated
roots. A non-empty pi file without a version-3 session header first stops the run;
an empty file holds no events; a later line that is not an entry counts as
malformed, as pi itself skips it. A bash call pi saved with empty arguments because
its response was aborted, failed or hit the output limit has no command; elsewhere a bash call without a
command string stops the run. A `/skill:NAME args` message, which pi stores with
the skill file expanded in a `<skill …>` block, is read as the command the person
typed. A pi call is
named `ENTRY:CALL` (its assistant entry's id, then the provider's call id), which a
`--fork` copy keeps. A pi turn ends at the next human message, at an aborted
response (interrupted), or where the next entry's parent is not the entry before it:
the person moved to another branch. A turn whose last response is an error is
unknown; an error pi retried past is not. The tool resolves its hq helpers from its
real path and refuses a detached copy without them. Episode references are private
local locators even though records contain no transcript text.

For `extract --harness crush`, `SESSION_LOGS_CRUSH` names a directory holding
`projects.json`. The normal Crush registry precedence applies when it is unset.
The stderr report includes databases and sessions scanned, missing databases,
unreadable inputs and counts for malformed, unsupported and unknown-origin
evidence. An unreadable input exits nonzero before writing episode files.
The time filter uses decoded evidence times.

Crush orders native messages by creation time and insertion order, then by
part order. Locators use
`crush:<escaped-session-id>:<escaped-absolute-db-path>#M<escaped-message-id>.<part-index>`.
Part index `-1` denotes a message boundary. The reader treats visible,
non-summary root user text as a human candidate by convention. Channel origins
remain unknown. Hidden text, separate context, bang-mode shell entries, child
dispatches and subagent reports carry their own native evidence. A successful
lifecycle action needs a uniquely paired tool result whose error flag is false.
The pairing uses the provider identifier and the recorded tool name.
An explicit assistant `end_turn` completes the turn and `canceled` interrupts
it. Observed user and tool `stop` markers describe their own messages. An
unsupported assistant finish leaves the turn outcome unknown. A native input
row starts a new invocation even when its origin is non-human. Exported episode
intervals use the recorded order when whole-second values overlap
millisecond events. [Crush v0.104.0 message parts](https://github.com/charmbracelet/crush/blob/v0.104.0/internal/message/content.go#L22-L188)

For Crush, each candidate and episode records `crush_evidence_sha256` for the
ordered evidence, paired result, turn boundary and next human candidate or its
absence. `show`, `confirm` and `label` reopen the exact DB and session through
the protected reader. When evidence changes they request re-extraction before
printing evidence or appending a review. Extraction checks the same digest
before reusing Crush confirmations and labels.

For `extract --harness opencode`, `SESSION_LOGS_OPENCODE` names a directory
containing one or both database files. The normal OpenCode data directory applies
when it is unset. Coverage reports the database and session counts, missing or
unreadable inputs, and malformed, unsupported and unknown-origin evidence.
Unreadable inputs fail extraction before output is written.

OpenCode v2 messages use `session_message.seq` order, with `session_part`
rows read by ordinal before any remaining inline parts. Legacy messages
and parts use their sortable IDs. Visible root user text is a human candidate by
convention. Native synthetic and system inputs carry no human attribution.
The episode reader takes shell input and its result from the same native tool
part. Automatic lifecycle attribution requires a recorded zero shell exit
and usable result text. Running, interrupted and unknown executions require review.
References use `opencode:<escaped-session-id>:<escaped-absolute-db-path>#M<escaped-message-id>.<part-index>`.
The `opencode_evidence_sha256` field binds evidence for the same review commands
as Crush. The generic OBS reader and index retain their file-store coverage.

## Wake probes and isolated homes

agents/bin/wake-judge takes a harness, transcript, nonce and exact prompt file. It
passes only a classified launched-child completion followed by a new controller
turn reporting the nonce after the controller had ended its prior turn. Unknown
input forms fail closed. No Codex completion form is currently recognized; judge
failure is not proof of a negative wake observation.

A bounded negative wake observation separately proves child completion and no
controller continuation during the observation interval. Inconclusive runs do not
change capability values. Probe shell and subagent completion independently.

Use private homes/state directories and synthetic inputs for probes; seed only
needed onboarding preferences. Claude's explicit config override keeps its generated
.claude.json inside that directory, not beside it. Complete onboarding and verify
that the requested prompt actually produced a transcript/tool call. Stop all owned
processes and remove copied credentials before disposing of scratch. Live desktop
use and paid model calls require their own authorization; a documented recipe is
not permission to run it.
