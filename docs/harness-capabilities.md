# Harness capabilities and integration

Type: guide, data model; document types 1. Capability facts use schema 1. This
covers their validated read interface, integration boundaries and re-probing.
See [home links](home-links.md), [sessions](sessions.md), the
[decoder protocol](harness-evidence.md) and [adding a harness](runbooks/adding-a-harness.md).
The [relay runbook](runbooks/relay-runtime.md) covers runtime installation and hook images,
and [shell-launched sessions](turn-pause.md#shell-launched-sessions) covers how a launched
session is linked to its launcher.

## Three distinct layers

A native harness event/refusal mechanism, relay's event mapping, and hq's installed
hook/subscriber policy are separate capabilities. An unmapped event does not prove
the native harness lacks it; an installed launcher does not establish a session
reader, refusal channel, durable runtime or automatic controller wake.

| Runtime | Declared integration |
| --- | --- |
| claude-code | Personal/work homes; live picks; lifecycle/guard wiring; session adapter |
| codex | Personal/work homes; picks/trust; Stop and SubagentStop claim checks; session adapter |
| agy | Two home/config roots; anchored atomic-save adoption; relay translation; session adapter with store limits |
| pi | Pinned CLI/RPC runtime and picker extension; native skill discovery |
| pi-durable | Separate pinned SDK runtime; caller-supplied context and lifecycle |
| crush | Session picker, transcript snapshots and opt-in episodes; no home or hook wiring |
| opencode | Configured home surface, session picker, transcript snapshots and opt-in episodes |

Pi CLI and pi-durable are separate fact columns: an SDK recovery guarantee never
applies to the CLI merely because they share a package version. Session adapters
(`tools/harness_stores/`) cover Claude Code, Codex, agy, the pi CLI, Crush and OpenCode;
pi-durable has none. An adapter does not give every store the same support:

- The [decoder](harness-evidence.md)'s file discovery and index decoding cover Claude Code,
  Codex, agy and pi files. Crush and OpenCode keep SQLite databases, which hq reads through
  its protected SQLite reader and archives as versioned snapshots.
- `session-episodes` reads Claude Code and Codex by default. Every other store needs an
  explicit `--harness`.
- The picker's resume routing is qualified for Crush v0.104.0 and OpenCode v2.4.3 only
  ([sessions](sessions.md)). Whether a resumed session behaves as expected there has not
  been observed.

Agy transcripts lack workspace/title/parent metadata and stable call IDs;
summaries and positional pairing are required. Its archive is not a complete
capture of every private file. A pi session file carries its own cwd, but nothing
in it marks a headless run, and the pi archive misses spilled bash output.

Relay's adapter docs define normalized events, refusal/context support and budgets.
Installed wiring lives in the operator's hook files and subscriber templates under `local/`.
The pinned [runtime guide](runbooks/relay-runtime.md) describes upgrade ordering.
Guard subscribers require a real refusal channel; observers do not create one.
Current CLI scope wrapping through host-budget depends on the declared host option;
a failed scope launch stops rather than silently running unmanaged.

## Installed hook wiring

Codex personal/work hooks each register ops's claim guard on root Stop and worker
SubagentStop. A worker's agent_id selects its own claim; root metadata grants no
foreign closure authority. After a definition change, inspect and trust the exact
definition through native /hooks in each home. Trust restoration follows the
[runtime upgrade procedure](runbooks/relay-runtime.md).

The personal Claude Code home runs SessionStart and Stop through relay v0.16.0 with
its own subscriber file, `claude-v0.16.0`. SessionStart runs the tasks halt notice, lore's stale and
profile notices, the git index repair and the mindful capture notice. Stop runs the
tasks claim guard and the harness state refresh. The owner commands resolve in that file's search path.
A native SessionStart line runs `tasks notices --pretty` for unregistered synced projects
and unadopted renames.
The work Claude Code home still runs its profile notice and state refresh natively.

Agy's SessionStart and Stop each run `harness-state-refresh` natively, which heals detached
settings, and then relay with its own subscriber file, `agy-v0.16.0`. SessionStart runs the
lore profile notice and the mindful capture notice; Stop runs the tasks claim guard; both, and
PreToolUse, run the familiar observer. The local hook `harnesses/agy/hook` heals detached
settings before run_command and emits empty stdout, keeping native permission prompts intact.
Relay translates run_command to Bash. Its agy handler timeout is 60 seconds with
`--outer-ms 60000`. Relay lets an agy turn end when the claim guard cannot run.

## Decoder capability evidence

`tools/harness-evidence capabilities` shows the standalone decoder's catalogued
evidence as a table; `capabilities --json` returns the same content with the running
decoder's version and revision. Both read only the package's committed
`tools/harness_evidence/capabilities.json`, so a pinned package needs no fixtures.
Rebuild it explicitly with `tools/harness-evidence capabilities --build` in an hq
checkout after changing decoder behavior, declarations, or catalogued samples.
The artifact hashes `tools/fixtures/session-logs/CATALOGUE.toml` and every listed
sample, plus the separate index-only catalogue and its samples under
`tools/fixtures/harness-evidence/`. Index-only controls establish native index
facts without requiring reader role labels. Builds read no metadata sidecars or uncatalogued sibling transcripts.

The `fields` map names decoded paths (`header.*` and `links[].*` for session
evidence); each `provenance` list names native JSON paths, where `[]` visits array
items. `fields_seen` requires a decoded value and native source evidence, excluding
nulls, empty evidence containers, and defaults with no source. Explicit false and
zero values can be evidence. Record kinds and role-label bases are listed separately.
Synthetic samples establish decoder conformance; observed samples or probes establish
emission. The catalogue includes synthetic fixtures and the sanitized observed Pi
sample `pi/sanitized-observed.jsonl`, whose harness version is unknown. Synthetic
fixtures establish no emission claims for their modeled versions. An unspecified or
unlisted version is untested, and an absent field is unobserved. Native index field
provenance and coverage declarations are published separately from reader declarations.
The agy block has no reader fields (agy has no reader decode): its `fields` are its
index declarations, its `index.absent` names each field agy declares absent with the
reason, and `side_inputs.agy_conversation_summaries` declares the summaries database
the agy path facts read (path relative to the agy home, table, key, columns, open mode
and fingerprint rule). A consumer that caches decoded agy files must treat that
fingerprint as part of each file's identity. Pi's
`side_inputs.pi_parent_sessions` declares the ancestry fingerprint over complete-line
ancestor snapshots and their resolution status.

All four harnesses publish `header` support with a general fifty-physical-line
bound. Claude and Codex CWD selection stops at the first truthy top-level CWD or
session metadata record, including an empty metadata CWD. Optional identity from
that scan does not replace the ordinary reader's independent identity window. agy
takes the first timezone-aware `created_at` within the bound and reads CWD from
the summaries database. Pi's v3 header uses the first physical line and requires
it to be complete. `discovery.default_roots` lists home-relative store locations for
Claude Code, Codex, agy and Pi, including Pi's `.pi/agent/sessions`. Consumers can
apply their overrides before enumeration. Codex filename identity includes the
ordinary thread/segment claim and
`index_thread`, the stricter lowercase rollout claim used by index readiness;
these convention facts remain available even when source bytes are missing.

## Fact schema and lookup

Use only the supported reader, not a hand-written TOML reader:

```text
tools/harness-facts check
tools/harness-facts list [--pretty]
tools/harness-facts get FACT HARNESS
tools/harness-facts stale
```

The root has schema=1 and facts keyed by lowercase hyphenated names. Declared
harness names come from harnesses.toml. Each fact has:

| Field | Allowed content |
| --- | --- |
| type | boolean or set |
| description | Nonempty explanatory string |
| probe | Optional existing relative file inside this checkout |
| harness | Optional table of entries keyed only by declared harness names |

An entry is either unknown (status and optional nonempty note only) or probed
(status, value, version, date, evidence and optional note). Boolean values must be
booleans; set values are lists of unique strings. Version and evidence are nonempty
strings; date is a local TOML date, not a timestamp. Unknown fields, undeclared
harnesses, invalid probe paths/types and malformed files are refused. A missing
entry for a declared harness is unknown, never a default value.

Get returns fact, harness, type and status, plus value/version/date/evidence for
probed entries and note when present. Sets are sorted for display. List adds root
schema/harnesses and a facts map with description/probe and a complete harness view.
Invalid input or an undeclared name exits 2; probed and unknown lookups exit 0.

Python callers can load tools/harness-facts as a source module and call
lookup(fact, harness, path=None, manifest=None). The entire fact file and declared
manifest are validated before returning an entry. Invalid raises Invalid with
problems; undeclared fact/harness raises Undeclared (a LookupError). A reader that
must leave the checkout untouched disables bytecode writes before loading.

## Evidence and unknowns

False and an empty set are observed negative values. Unknown means no conclusive
probe. Consumers own freshness and failure policy.

`tools/harness-facts stale` validates the inputs, then runs `--version` once per
probed CLI on PATH. It warns on stderr for each probed fact whose version differs
from the installed version, including patch changes and downgrades. An unavailable
comparison also warns, including missing commands, timeouts, failed commands,
unrecognized output and runtimes without a standalone CLI such as pi-durable.
Matches and unknown entries are silent. Warnings exit 0 and invalid fact data
exits 2. `just test` runs the advisory when the local suite runs. Use `stale`
directly to check without running tests. `check`, `list`, `get` and `lookup` read
the validated recorded evidence without invoking any harness.

A mismatch identifies a difference in versions. Follow the re-probe procedure
below when you need evidence for the installed version.

Private provenance may use `records@FULL_SHA:hq/docs/notes/FILE` locators in the
fact file. Access to that records repository and git show at the pinned commit
is needed to inspect the original bytes; normal capability lookup does not require
it. Public guides describe the procedure without duplicating private transcripts.

## Re-probing a fact

Read the fact's probe and existing record, isolate the harness home/state and run
only within the approved spend/host-use scope. Keep raw results private. Update
value, version, date and evidence together only for a conclusive observation.
Inconclusive results change no value. Record a negative observation's bounded
coverage; wake-judge failure alone is not a conclusive no-wake result.

For controller wake, test shell and subagent completion independently. Both waking
permits true; either inconclusive leaves the old entry; a conclusive failure of
one kind permits false with only the proven waking kinds listed. Record actual
completion output and controller behavior, not a terminal indicator.

Answer-route probes exercise delayed answer, restart while pending, duplicate
answer and cancellation. Temporary Codex/Claude/OpenCode/agy state must not attach
to live homes or daemons. An available route is probed true only if the answer
actually reaches the waiting turn/continuation with the documented surface.

## Re-probing shell-launched session linkage

The turn-pause hook links a session launched from a shell tool to its launcher's
root by the facts `shell-tool-session-env` and `shell-child-keeps-launcher-env`
([shell-launched sessions](turn-pause.md#shell-launched-sessions)). From a session
of the launching harness, run the probe's child verb once per child harness:

```text
harnesses/probes/child-linkage-probe.py child claude|codex OUT-DIR
harnesses/probes/child-linkage-probe.py summarize OUT-DIR/hooks.jsonl
```

Each child runs in temporary home and config directories under OUT-DIR and its
prompt is blocked by a hook, so it makes no model call. `PROBE_ENV=clean` launches
with a named environment only. The `parent-codex` verb runs a Codex launcher, which
makes model calls and links the live Codex login into a temporary home: it needs
its own spend approval.

With `PROBE_TURN_PAUSE` set to a `tools/turn-pause` entry and `XDG_STATE_HOME` set
to a temporary directory, the child's prompt also runs that entry, so the link file
and the launcher root's spawn count can be read from the temporary state. Seed the
launcher's root there first with one `UserPromptSubmit` call of the same entry
carrying the launching session's id. Never point this check at the live state.

## Re-probing hook context and notice delivery

One driver covers `hook-tool-context`, `busy-turn-delivery`, `busy-only-send`,
`blocked-wait-delivery`, the Claude Code and Codex entries of `hook-stop-continue`, and
the current-version part of Codex's `external-wake`. It runs real interactive sessions
against a scripted loopback model and saves every model request, so it shows what the
model is sent and when, not how a model acts on it:

```text
harnesses/probes/notice-context-probe.py run claude-code|codex CASE OUT-DIR
harnesses/probes/notice-context-probe.py report OUT-DIR
```

Each run takes under 20 seconds, uses fresh homes, a private tmux server and a network
namespace that holds only loopback, and needs no account or key. The driver's docstring
lists the cases. The relay cases (`presenter`, `replaced`, `fallback`, `child`) also run a
disposable relay service with notice admission on, and need `RELAY_ENTRY` set to the
`bin/relay.js` of the relay version under test. Cases may run at the same time in
separate output directories.

The driver exits nonzero, with the reason in the report's `errors`, when a session does
not make every scripted request or a scripted command fails. A context, pointer or
message that no request held is a result, not an error: read `seen` and
`pointer_first`. Keep the raw requests out of the repository.

## Re-probing Crush

HQ's version check reads `crush --version` in the form `crush version vX.Y.Z`.
For a new version, check the pinned executable's local-mode, cwd, data-directory
and session lookup routing before enabling resume for that version. Use a fake
launcher to check HQ's argument and environment contract. An actual resume
touches writable native state and has its own authorization. The registry
supplies workspace attribution. The archive covers the registry and database
snapshots, while external files need separate custody. Headless classification
and actual resume observations remain unknown in the capability facts.
[Crush picker and reader](sessions.md#crush-registry-protected-reads-and-resume)

## Re-probing OpenCode

For a new CLI version, check `opencode --version`, source-qualified
`debug paths db` resolution and the semantics of `--standalone --session`.
Read each supported database through the protected worker. Check native row
shapes and the archived table and column inventory. Run recovery and resume
routing fixtures with synthetic data and use separate authority for an actual
native resume. Treat credentials and account state as outside the transcript
archive. [OpenCode picker and reader](sessions.md#opencode-database-discovery-and-resume)

## Re-probing pi

A pin change in harnesses/pi/package.json starts a new capability epoch. Under the
upgrade's explicit authorization, install the lock, run RPC and durable probes
separately, and refresh applicable rows in one change before unattended reliance.
The first interactive run may write tracked lastChangelogVersion; account for it.

Run the picker-extension probe in its scratch agent directory, starting with
--check P1a, then its remaining cases. That local dummy-provider probe makes no
API calls. The separate loopback driver attached to hq-f1aff0 covers the RPC
exit status, session directory, extension API and context-file reporting facts
with synthetic credentials.

With the checkout's pinned install in place, run the offline recovery probe
from the checkout root:

```sh
node harnesses/pi/probes/recovery-probe.mjs
```

The probe honors `PI_INSTALL_ROOT` and checks the installed lock against the
checkout. It requires Linux with Bubblewrap's network and PID namespace support.
It uses a temporary home and a loopback Anthropic Messages fixture with a
synthetic key. A passing run checks pi-durable generation replay and request ID
deduplication after SIGKILL, safe and unsafe tool replay, and a delayed answer
delivered as a new turn after the question process exits. It also checks the
bundled `pi-mcp` client's handshake rejection against a stateless MCP 2026-07-28
fixture, and verifies that reopening a Pi RPC session preserves its session ID
while a repeated RPC prompt ID starts a second turn. Each case reports a verdict
and any failure exits nonzero.

The offline capability probe covers pi's shell-tool-selection, skill-loading and
controller-wake facts under the same isolation, with SHELL naming zsh (it
needs /bin/bash and /bin/zsh):

```sh
node harnesses/pi/probes/capability-probe.mjs
```

It prints one JSON line per case (shell with and without shellPath, skill loading
through the read tool, bash, a /skill: prompt and --no-skills with and without an
explicit --skill, and a backgrounded shell child after the turn settles) with
scratch paths written as `<scratch>`, and exits nonzero on an unexpected
observation. The shell child's negative wake is a bounded watch, not a judge verdict.

The general RPC and durable probes for model behavior need a real model key and
paid calls. Documentation and a pin change do not authorize that spend. MCP protocol revisions require
checking the pinned client construction too; the probe server's acceptance alone
does not establish the requested revision. Changes to the external analyst
runtime/tool epoch need their owning project's requalification independently.

For a stateful execution profile, `index.execution_origin_tools` names native call
identities that originate execution envelopes. It is derived from the same grammar
constants used by the run parser. Poll/resume tools and generic shell-like tools are
not origins merely because of their kind; `tool_kinds` keeps that separate fact.
Consumers choose their measurement population from these declarations.
