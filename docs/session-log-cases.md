# Session-log fixture cases

Type: guide; document types 1. Replay synthetic SL1–SL11 cases to verify transcript
readers and evidence interpretation. [Sessions](sessions.md) covers the picker
and episode extraction. The [decoder protocol](harness-evidence.md) describes
the records behind the cases, including evidence the picker omits.
The detailed case tables are intentionally longer than the general guide limit.

## Fixtures and replay

The records live under `tools/fixtures/session-logs/`, in each harness's native format.
Every identifier, path, task id, model name and text in them is synthetic.

The table inventories the historical SL1–SL11 replay fixtures, including their
non-JSONL inputs. [CATALOGUE.toml](../tools/fixtures/session-logs/CATALOGUE.toml)
is the canonical inventory of all JSONL samples, including the later `origin/` cases.
The corpus checks keep this table's historical coverage exact and account for every
file through the table, catalogue sample paths, the non-JSONL control and side-input
files listed below, and `CATALOGUE.toml` itself. The
catalogue checks also require exact JSONL coverage, unique paths and synthetic provenance.

| Short | File (under `tools/fixtures/session-logs/`) | Harness, home | Holds |
|---|---|---|---|
| CA | `home/.claude/projects/-w-alpha/c0000000-0000-4000-8000-00000000000a.jsonl` | Claude, personal | a denied then successful park, a request-blob copy, an async Agent dispatch with its queued notice, a typed `/tasks` command, an unknown record kind, a read of the report |
| AG | `home/.claude/projects/-w-alpha/c0000000-0000-4000-8000-00000000000a/subagents/agent-a0000000000000b01.jsonl` | Claude, personal | CA's reviewer child |
| AG meta | `home/.claude/projects/-w-alpha/c0000000-0000-4000-8000-00000000000a/subagents/agent-a0000000000000b01.meta.json` | Claude, personal | the child's dispatch metadata |
| CW | `home/.claude-work/projects/-w-beta/c0000000-0000-4000-8000-00000000000b.jsonl` | Claude, work | two pushes and their pre-push outputs, an injected mention, a request-blob copy |
| CW2 | `home/.claude-work/projects/-w-beta/c0000000-0000-4000-8000-00000000000c.jsonl` | Claude, work | a `--resume` fork of CW: lines 1–3 copied, then a third push |
| XP | `home/.codex/sessions/2026/10/08/rollout-2026-10-08T10-00-00-01900000-0000-7000-8000-0000000000a1.jsonl` | Codex, personal | the controller: injected context, the human ask, `spawn_agent`, wait |
| XC | `home/.codex/sessions/2026/10/08/rollout-2026-10-08T10-00-11-01900000-0000-7000-8000-0000000000c1.jsonl` | Codex, personal | XP's unforked child: an encrypted dispatch and a successful `tasks feedback` |
| XG | `home/.codex/sessions/2026/10/08/rollout-2026-10-08T10-00-32-01900000-0000-7000-8000-0000000000c2.jsonl` | Codex, personal | XC's depth-2 child; `session_id` names root XP, while native spawn metadata names controller XC |
| XA | `home/.codex/archived_sessions/rollout-2026-09-20T09-00-00-01900000-0000-7000-8000-0000000000a2.jsonl` | Codex, personal, archived | a human turn listing eight review findings beside an AGENTS.md injection that names them |
| XW | `home/.codex-work/sessions/2026/10/10/rollout-2026-10-10T08-00-00-01900000-0000-7000-8000-0000000000b1.jsonl` | Codex, work | a one-turn session in `/w/beta` |
| CD | `degraded/.claude/projects/-w-delta/c0000000-0000-4000-8000-00000000000d.jsonl` | Claude, personal | a malformed line 2; line 3 mentions a cleanup command clipped from absent session `c0000000-0000-4000-8000-00000000000f` (CF) |
| CU | `degraded/.claude-work/projects/-w-delta/c0000000-0000-4000-8000-00000000000e.jsonl` | Claude, work | readable in git; replay makes it unreadable |
| XD | `degraded/.codex/sessions/2026/10/11/rollout-2026-10-11T10-00-00-01900000-0000-7000-8000-0000000000d1.jsonl` | Codex, personal | ends in a partial line 3 with no newline, as a live append leaves it |
| SDK | `captures/sdk-stream.jsonl` | Claude SDK `stream-json` capture | two Agent dispatches whose child events carry `parent_tool_use_id` |
| CM | `turns/.claude/projects/-w-gamma/c0000000-0000-4000-8000-000000000021.jsonl` | Claude, personal | thirteen turns under the `turn_duration` marker rule (SL11) |
| CT1 | `turns/.claude/projects/-w-gamma/c0000000-0000-4000-8000-000000000022.jsonl` | Claude, personal | two completed turns (`CT1:1`–`CT1:7`, `CT1:8`–`CT1:11`); the task document's stamped note falls inside only the first |
| CT2 | `turns/.claude/projects/-w-gamma/c0000000-0000-4000-8000-000000000023.jsonl` | Claude, personal | a prompt that only mentions zz-000021 |
| CT3 | `turns/.claude/projects/-w-gamma/c0000000-0000-4000-8000-000000000024.jsonl` | Claude, personal | three failing `tasks start zz-000021` calls, one alone and two in `&&` chains |
| XE | `turns/.codex/sessions/2026/10/12/rollout-2026-10-12T10-00-00-01900000-0000-7000-8000-0000000000e1.jsonl` | Codex, personal | seven turns: phases, mirrors, questions, an abort, a null and a phaseless final, two unended turns, a child's report |
| XF | `turns/.codex/sessions/2026/10/12/rollout-2026-10-12T10-05-00-01900000-0000-7000-8000-0000000000f1.jsonl` | Codex, personal | XE's unforked child: its controller's dispatch and its own final |
| XK | `turns/.codex/sessions/2026/10/12/rollout-2026-10-12T11-00-00-01900000-0000-7000-8000-0000000000f2.jsonl` | Codex, personal | a forked child whose inherited thread `01900000-0000-7000-8000-0000000000f9` has no rollout: one copied turn |
| TD | `captures/tasks-show-zz-000021.json` | `tasks show zz-000021 --json` capture | task zz-000021 with one stamped note naming CT1 |
| ESC | `captures/escaped.jsonl` | Claude, explicit file | one prompt whose text `needle` is written `\u006eeedle` in the bytes |
| ESM | `captures/escaped-malformed.jsonl` | Claude, explicit file | a valid `hello` prompt, then an unclosed record holding the same escape |
| CWAIT | `captures/turn-evidence-claude.jsonl` | Claude, explicit file | synthetic conformance: all three wait tools and a non-wait tool; closing, other and absent stop reasons; readable text and thinking blocks |

`home/` has five of the six Claude/Codex store roots. There is no
`.codex-work/archived_sessions`. `degraded/` has only `.claude/projects`,
`.claude-work/projects` and `.codex/sessions`. The SDK capture is not a store. A reader
receives it as an explicit file. The repository's `.gitignore` re-includes the fixture
homes' dot-directories, which a global ignore of `.claude` or `.codex` would otherwise
hide from git.

`turns/` is a third home, with `.claude/projects` and `.codex/sessions` only. Its records
use the record shapes of Claude Code 2.1.304 and Codex CLI 0.164.0, with synthetic
values. These versioned fixtures do not claim to describe every later native schema. That covers the `system` `local_command`, `stop_hook_summary`, `turn_duration` and
`scheduled_task_fire` records and the `queued_command` and `hook_blocking_error`
attachments. Every `turn_duration` follows a `stop_hook_summary` with empty `hookErrors`,
as in live files, except `CM:59`: live files write none between a `<synthetic>` message
and its `turn_duration`. Codex `ordinal`s count from 0, as live ones do. TD is the output
of the real `tasks` CLI (`tasks 0.4.0`) over a scratch registry holding a `zz` project,
with the task's id and times then set to the fixture's. Its field paths are therefore the
CLI's own, `harness_session_source` included, which the CLI writes as
`CLAUDE_CODE_SESSION_ID`. The two escape files are explicit files, not a home.

The fixtures use split Claude API-block records, duplicate request blobs and
Codex native spawn call/result pairs. Some records deliberately carry both
sessionId and session_id; neither an incidental field nor a copied parent record
establishes the current session identity. Native error-result prefixes remain
part of the fixture contract. All identifiers, paths and text are synthetic.

The project's other tests build their homes under `tmp_path`. These fixtures are static
files instead, so that a reader in any language can replay them and anyone can inspect
them for private content.

**Replay.** Copy a fixture home to a scratch directory, and set it as `HOME` for the reader
under test. For `degraded/`, also `chmod 000` CU in the copy, because git cannot store an
unreadable file. In shell:

    scratch=$(mktemp -d)
    cp -r tools/fixtures/session-logs/home tools/fixtures/session-logs/degraded "$scratch"/
    chmod 000 "$scratch"/degraded/.claude-work/projects/-w-delta/*.jsonl
    HOME="$scratch"/home <reader> …      # SL1–SL8; SL10 uses "$scratch"/degraded

`materialize()` in `tools/test_session_log_cases.py` does the same in Python. That module
also proves every expected fact and negative below from the fixture bytes alone, with
plain JSON reads; run `just test-one tools/test_session_log_cases.py`. Replay as a non-root user. Root reads a mode-0
file, so under root CU becomes a parsed match and SL10's expectation no longer holds. The
self-check then skips only its permission assertion. A reader's acceptance test replays
the fixtures, runs each case's question in its own syntax, and compares the answer with
the expectations here.

## Notation

`CA:4#0` means line 4 of CA, content block 0. Lines count from 1 and blocks from 0, in the fixture files. Roles, evidence kinds and link directions use the following terms:

- **Roles:** `human`, `assistant`, `tool_call`, `tool_output`, `injected`, `metadata`,
  plus `dispatch` for a brief delivered to a child. In Claude records, the human role
  follows `origin.kind` where it is recorded. A leading `<` is not the marker.
- **Evidence kinds:** `successful_task_command`, `tool_output_match`, `tool_call_match`,
  `native_metadata`, `textual_mention`.
- **Links:** `child_to_parent` and `parent_to_child` are session links. `sdk_dispatch`
  binds an event to a dispatching tool call, not to a session.

**Outcomes** are `found`, `not_found` (bounded by stated coverage) or `unknown`.
`unavailable` marks evidence that exists but cannot be read.

Each case states the question in the abstract, independent of CLI spelling.

## Cases

These eleven cases define expected reader behavior over the synthetic fixtures.
They are acceptance contracts, not claims of population prevalence or an
implemented general search interface.

### SL1 — calls, results and content blocks

**Question.** In CA, list each tool call, its result and their positions. Show the
records a reader does not recognise.

**Expected.**
- Five calls, each paired by call id with one result:

  | Call id | Call | Result | Error |
  |---|---|---|---|
  | `toolu_fx_park1` | `CA:4#0` | `CA:7#0` | yes |
  | `toolu_fx_status` | `CA:5#0` | `CA:6#0` | no |
  | `toolu_fx_park2` | `CA:8#0` | `CA:9#0` | no |
  | `toolu_fx_agent` | `CA:11#0` | `CA:12#0` | no |
  | `toolu_fx_show` | `CA:17#0` | `CA:18#0` | no |

- `CA:3`–`CA:5` are one message, `msg_fx_m1`, with `apiBlockIndex` 0–2: a text block,
  then two calls.
- The two results come back in the reverse record order (`CA:6` before `CA:7`). Pairing
  by position or by adjacency gets this wrong.
- Every assistant record ran `claude-model-a`, as `message.model` and `requestedModel`
  agree.
- `CA:10` is an `api-request-blob`: it re-carries the calls at `CA:10#1` and `CA:10#2`
  with the same ids, and has no uuid or timestamp. It is a copy, not two more calls.
- `CA:16` (`future-record-kind`) appears in a bounded raw or unfiltered stream with its
  line reference. It is not dropped. `CA:13` (`queue-operation`) is metadata.
- `CA:3` and `CA:6` carry native `sessionId` CA alongside `session_id`
  `c0000000-0000-4000-8000-00000000009a`. That second id is not CA's identity.

**Hard negative.** Counting tool_use blocks per file gives seven, not five.

### SL2 — what happened, from outputs rather than inputs

**Question.** Was the attempt to park zz-000001 blocked? Was the claim released
afterwards?

**Expected.** Found.
- The block is the tool output at `CA:7#0` (`is_error`, "hook denied"), paired with the
  call at `CA:4#0`.
- The release is the `successful_task_command` at `CA:8#0`, whose output at `CA:9#0`
  is `{"id":"zz-000001","warnings":[]}`.

**Hard negatives.**
- The call input at `CA:4#0` alone proves neither outcome.
- `CA:2` is an injected `isMeta` system reminder that names zz-000001. It is neither the
  human nor a claim event.
- `CA:10` is not a second attempt.
- CA's human records are `CA:1` and `CA:15`, both `origin.kind` `human`. Only `CA:1` has
  `promptSource` `typed`. `CA:15` is a
  typed `/tasks` command and begins with `<command-message>`. `CA:14` is a task
  notification (`origin.kind` `task-notification`), also beginning with `<`. A rule that
  treats every leading `<` as injected loses `CA:15`, and one that requires
  `promptSource` `typed` loses it too.

### SL3 — runtime model, creation model and controller

**Question.** Which models ran children XC and XG, and which threads control them?
For the Claude child AG, which model ran it?

**Expected.**
- **XC's models.** Runtime model `codex-model-b`, from `XC:3` `turn_context`, turn
  `turn-c1`. The creation model `codex-model-a` (`XC:1`
  `base_instructions.provenance.model`) is labelled as creation, never as runtime.
  `codex-model-b` in XP's spawn arguments (`XP:7`) is a request. XP itself ran
  `codex-model-a` (`XP:3`).
- **XC's controller.** XP, by `child_to_parent` from `XC:1`
  `source.subagent.thread_spawn.parent_thread_id` (`native_metadata`).
- **XG's model and controller.** Runtime `codex-model-c` from `XG:3`, turn `turn-g1`.
  Its controller is XC, by `child_to_parent` from `XG:1`
  `source.subagent.thread_spawn.parent_thread_id`, with depth 2 and agent path
  `/root/filer/reviewer`. Its `session_id` names XP, the root, which differs from
  both its own `payload.id` and its controller.
- **AG's models.** Runtime model `claude-model-b`, from its assistant records'
  `message.model`. Two other model values are not runtime evidence:
  - `sonnet` in the dispatch input (`CA:11#0`) and in the child's `.meta.json` is a
    requested alias;
  - `resolvedModel` `claude-model-b` in the launch result (`CA:12`) records what the
    alias resolved to. It is not proof of the model that ran.

**Hard negatives.**
- `XC:1` has `session_id` equal to XP's id. That id is inherited metadata and does not
  identify XC. XC's own id is `payload.id`.
- XC has one `session_meta`, as an unforked child does.

**Fork control.** SL11's existing XK fixture carries a second `session_meta` with the
parent's id, plus copied parent history . A reader that takes the last or every
`session_meta` gives it its parent's identity. Its missing-parent and copy-boundary
limits remain stated in SL11; no duplicate fork fixture is needed here.

### SL4 — stores, homes and coverage

**Question.** Which sessions ran in `/w/beta`, in which home? Where is XA stored?

**Expected.**
- `/w/beta` sessions: CW and CW2 (Claude, `work`, from `.claude-work`) and XW (Codex,
  `work`, from `.codex-work/sessions`). Profile comes from the home searched, not from
  the cwd or the investigating session.
- XA is in `.codex/archived_sessions` (Codex, `personal`, archived).
- The listing's coverage names five searched roots and reports
  `.codex-work/archived_sessions` as absent. An absent root is a coverage fact, not an
  error.

**Hard negative.** A reader limited to the default homes, or to sessions with an
interactive preview, misses XW, XA or the subagent AG.

### SL5 — recovering a human turn

**Question.** Recover the user's message that listed the eight review findings. Then
recover the human ask to push in `/w/beta`.

**Expected.** Found in both cases.
- **The findings.** The human match is `XA:5`, found in an archived store. `XA:4` contains
  the same phrase but begins `# AGENTS.md`, so it is `injected`: it appears under that role
  and never as human.
- **The push.** `CW:1` ("Push the branch."). `CW2:1` repeats it with the same uuid `u-w01`
  under a different `sessionId`, so it is copied history from a resume, not a second ask.
  `CW2:4` ("Push again after the fix.") is a distinct human turn.

### SL6 — an aggregate over tool outputs

**Question.** In work-profile sessions, what durations did the pre-push test-fast hook
report?

**Expected.** Three distinct outputs, deduplicated by call id:

| Call id | Session | Output | Result | Duration |
|---|---|---|---|---|
| `toolu_fx_push1` | CW | `CW:3#0` | passed | 41.2 s |
| `toolu_fx_push2` | CW | `CW:6#0` | failed (`is_error`) | 63.0 s |
| `toolu_fx_push3` | CW2 | `CW2:6#0` | passed | 38.9 s |

Five tool_result blocks match. `CW:7#0` (request blob) and `CW2:3#0` (resume copy) repeat
`toolu_fx_push1`. `CW:4` is an injected reminder that mentions pre-push and is no hook
output. `CW:6#0` starts with `Exit code 1` before the duration, so matching the duration
only at the start of the output misses this failure. The personal home holds none of
these.

The answer comes from ordinary JSON processing of the reader's records, for example
filtering to tool outputs in work homes, then grouping by call id with `jq` or Python.
It needs no aggregate verb.

### SL7 — tracing a report to its origin

**Question.** Which session and which human turn originated report zz-0000f1?

**Expected.** Found, as typed evidence links:

1. **The filing.** `successful_task_command` in XC: the call at `XC:5` (`call_fx_file`,
   `tasks feedback … "$(cat fb.txt)" …`), with output at `XC:6` (`exit_code` 0, id
   zz-0000f1). The report id appears only in the output, so a search of tool inputs
   alone cannot anchor it.
2. **The controller.** `child_to_parent`, XC → XP, from `XC:1`
   `thread_spawn.parent_thread_id` (`native_metadata`).
3. **The human turn.** The originating human turn is `XP:6`, the only human record in XP.
4. **The dispatch brief.** In XC (`XC:4`) it is `encrypted_content`, so it is
   unavailable there. Following the controller recovers it from XP's `spawn_agent` call
   (`XP:7`, `call_fx_spawn`). XP's `SubAgentActivity` `started` item (`XP:8`) binds that
   call to XC:
   - its `item.id` equals the spawn `call_id`;
   - its `agent_thread_id` is XC.

   Agent path `/root/filer` (`XP:8`, `XP:9`, `XC:1`) agrees, but that is supporting
   evidence only. A reader that cannot make the binding reports the brief as
   unavailable. It never substitutes the parent's text without the binding.

**Hard negatives.**
- `XP:4` is an AGENTS.md injection that mentions `tasks feedback`.
- `XP:13` is an assistant `textual_mention` ("The worker filed zz-0000f1.").
- `CA:17#0` is `tasks show zz-0000f1`, with the report's title in its output at `CA:18#0`.
  It is the only tool input anywhere that names the id.
- `CA:15` is a human command naming the same id. A read and a human mention are not
  ownership. A trace that returns CA as the origin fails.

### SL8 — parent to child, and fields that only look like parent links

**Question.** Did CA's reviewer finish before the controller was notified?

**Expected.** Found: the child finished 20 s before the notice was delivered, and 1 s
before it was queued.
- **The link.** `parent_to_child`, from the launch result's
  `toolUseResult.agentId` (`CA:12`) to `subagents/agent-a0000000000000b01.jsonl`. The
  child's `.meta.json` `toolUseId` names the dispatching call `toolu_fx_agent`.
- **The times.**
  - The child's last record (`AG:4`) is at 12:02:40Z.
  - The notification is queued at 12:02:41Z (`CA:13`, `queue-operation` `enqueue`).
  - It is delivered at 12:03:00Z as `CA:14`, injected, with `origin.kind`
    `task-notification` and the same content.
- **The child's first record.** `AG:1` is a `user`-type record holding the dispatch
  prompt from `CA:11#0`. Its role is `dispatch`, not `human`.
- **The child's identity.** Every AG record carries `sessionId` CA, the parent's id. The
  child is identified by its `agentId` and its path.

**Hard negatives (incidental parent fields).**
- `parentUuid` in CA's records (for example `CA:2` → `u-a01`) threads messages. It is not
  a parent session, and CA has none.
- `turn_attribution.parent_turn_id` at `XC:2` is a turn pointer, not a session link.
- XP's `session_meta` has no `parent_thread_id`: it is a root.

A parent pointer printed in a tool output is likewise text, not a recorded link .

### SL9 — SDK dispatch links

**Question.** In the SDK capture (an explicit file input), which Agent dispatch did each
child write belong to? Which write was refused?

**Expected.** Found.

| Child call | Call line | Dispatch (`sdk_dispatch`) | Result | Outcome |
|---|---|---|---|---|
| `toolu_fx_wA` | `SDK:4` | `toolu_fx_dA` (`SDK:2#0`) | `SDK:7#0` | success |
| `toolu_fx_wB` | `SDK:5` | `toolu_fx_dB` (`SDK:3#0`) | `SDK:6#0` | `is_error`, refused |

Both dispatches' own results are root events, at `SDK:8` and `SDK:9`, with
`parent_tool_use_id` null. Each event holds one content block.

**Hard negatives.**
- Every event shares one `session_id`, so the session cannot separate the children.
- An `sdk_dispatch` link names a tool call. It is never reported as `child_to_parent`.
- Results arrive in a different order from the calls.

### SL10 — empty matches carry their coverage

**Question A.** Search the degraded home for `needle-term`, in every role.

**Expected.** The outcome is `unknown`, never a bare `not_found`. There are zero parsed
matches, and coverage reports:

| Coverage | What the replay reports |
|---|---|
| Searched roots | `.claude/projects`, `.claude-work/projects`, `.codex/sessions` |
| Absent roots | `.codex/archived_sessions`, `.codex-work/sessions`, `.codex-work/archived_sessions` |
| Unreadable file | CU, mode 0 after replay |
| Malformed line | `CD:2`, a complete line that is not JSON |
| Truncated line | `XD:3`, a partial final line with no newline, which a live append can complete later |

The term is in CU, `CD:2` and `XD:3`, so the empty result is not evidence of absence.
A reader may report raw-text hits in those lines separately, labelled unparsed, but never
as parsed matches of a role.

**Question B.** Recover the complete cleanup command that a hook blocked in session CF.

**Expected.** The outcome is `unknown`.
- CF is in no searched root, so it is reported unavailable, with the coverage of
  Question A.
- The only evidence is the `textual_mention` at `CD:3` (assistant), whose command text
  was clipped.
- The answer must not present `rm -rf build/cache` as the recovered command.

### SL11 — turn-final messages and task evidence

**Question A.** List CM's turns, each with its trigger, status, final message and the
basis for each.

**Expected.** CM holds `turn_duration` records, so it follows the marker rule. Each turn
is listed with its trigger, inputs, status and final or `last_assistant`:

| Turn | Lines | Trigger | Status | Final (basis) or last assistant |
|---|---|---|---|---|
| 1 | `CM:1`–`CM:8` | `CM:1`, human | `completed` | final `CM:6#0` (`stop_reason`); `CM:2#0` is commentary; `CM:5` is the same message's thinking |
| 2 | `CM:9`–`CM:14` | `CM:11`, human; inputs `CM:9`, `CM:10` (local command and its output) | `completed` | final `CM:12#0` |
| 3 | `CM:15`–`CM:21` | `CM:15`, human; inputs also list `CM:18` (queued human) | `completed` | final `CM:19#0` |
| 4 | `CM:22`–`CM:31` | `CM:22`, human | `completed` | final `CM:29#0`; `CM:23#0` is commentary |
| 5 | `CM:32`–`CM:38` | `CM:32`, human | `completed` | final `CM:36#0` |
| 6 | `CM:39`–`CM:43` | `CM:40`, injected (`isMeta` scheduled reminder) | `completed` | final `CM:41#0` |
| 7 | `CM:44`–`CM:47` | `CM:44`, injected (`isMeta`, `origin.kind` `peer`) | `completed` | final `CM:45#0` |
| 8 | `CM:48`–`CM:52` | `CM:48`, human | `interrupted` | last assistant `CM:49#0` |
| 9 | `CM:53`–`CM:54` | `CM:53`, human | `interrupted` | none: no response |
| 10 | `CM:55`–`CM:56` | `CM:55`, human | `waiting` | none; `AskUserQuestion` at `CM:56#0` has no result |
| 11 | `CM:57`–`CM:59` | `CM:57`, human | `no_final` | none; `CM:58` is `<synthetic>`, `stop_sequence` |
| 12 | `CM:60`–`CM:63` | `CM:60`, injected (`origin.kind` `task-notification`) | `completed` | final `CM:61#0` |
| 13 | `CM:64`–`CM:65` | `CM:64`, human | `incomplete` | none; the call at `CM:65#0` has no result at end of file |

Nine turns end at a `turn_duration`: 1–7, 11 and 12. Turn 10 ends where turn 11's prompt
begins (`no_end_marker`).

**Hard negatives.**
- `CM:23` stopped for `end_turn` but is commentary. The `isMeta` Stop-hook feedback at
  `CM:24`, the `hook_blocking_error` attachment at `CM:25` and the `stop_hook_summary`
  with `hookErrors` at `CM:26` neither end turn 4 nor start a turn. This is the live order.
- The Skill-load `isMeta` record at `CM:35` carries `sourceToolUseID` `toolu_fx_cm5` and
  turn 5's `promptId`. It does not split turn 5.
- `CM:18` is a queued human message, listed in turn 3's inputs and never its trigger. As
  in live files, it follows a tool result (`CM:17`), not a pending call.
- `CM:39` (`scheduled_task_fire`) is metadata, not turn 6's trigger.
- `CM:52` and `CM:54` are interrupt markers: injected, never human.
- `CM:58` is never final and never a runtime model.
- The triggers of turns 6, 7 and 12 are injected, so their finals answer no human request.

**Question B.** List XE's, XF's and XK's turns with their status and final.

**Expected.**

| Turn | Status | Final (basis) or last assistant | Also |
|---|---|---|---|
| XE `te1` | `completed` | final `XE:7#0` (`phase`) | `XE:5` is commentary; the mirrors `XE:6` and `XE:8` collapse (`event_mirror`) |
| XE `te2` | `completed`, `asks_user` | final `XE:13#0` (`phase`) | the mirror `XE:14` carries `questions` |
| XE `te3` | `interrupted` (`turn_aborted`, reason `interrupted`) | last assistant `XE:19#0` | |
| XE `te4` | `no_final` | none: `last_agent_message` is null | call `XE:24` paired with output `XE:25` |
| XE `te5` | `completed` | final `XE:30#0` (`last_agent_message`) | `XE:30` has no `phase` |
| XE `te6` | `incomplete` | last assistant `XE:35#0`, never final | `te7` starts at `XE:36` with no `task_complete` between |
| XE `te7` | `incomplete` | none | the spawn `XE:39` binds to XF through `XE:40`; `XE:42` is XF's report, `injected` (author `/root/worker`) |
| XF `tf1` | `completed` | final `XF:5#0` (`phase`) | trigger `XF:4`, `dispatch` from `/root`, with an `encrypted` block `XF:4#1` |
| XK `tk-copied` | not `completed`: it has no final | last assistant `XK:6#0`, never final | `XK:3`–`XK:7` are `copy: ambiguous` |

XK's inherited thread `01900000-0000-7000-8000-0000000000f9` has no rollout in any fixture
home. Under the absent-parent copy rule every record after its second `session_meta` (`XK:2`) is therefore
`ambiguous`, and a turn built from that range carries `copy: ambiguous` and no `final`.
The case asserts only that the turn is not `completed`. A close-marker-only rule would give
`no_final`, since `XK:7` is a `task_complete`. The conservative rule does not decide whether a copied
`task_complete` in an ambiguous range counts as the fork turn's closing event, so the
case leaves that open.

`XK:1` carries `subagent_history_start_ordinal` 7, one past the last record's ordinal (6).
Live forks from Codex 0.150 on all carry this key. The review of this fixture found that,
in the forks it checked whose parent was present, the key named the record just before
the fork's first own `task_started`. That makes it a native copy boundary, which the conservative absent-parent copy rule does not use. The value here says the whole file is copied history. A reader that
follows the conservative rule and one that honours the key agree that `XK:6` is never XK's final.
They differ on the copy label: a reader that honours the key would label `XK:3`–`XK:7`
`fork_history` instead of `copy: ambiguous`. This case follows that conservative copy rule. Whether the
reader honours the key is open with the obs implementation task. Older forks mostly lack
the key: none from 0.110 to 0.139 and about 40% from 0.140 to 0.149 carry it.

**Hard negatives.**
- `XE:35` is a `final_answer` message but not `te6`'s final: the turn has no
  `task_complete`.
- `XK:6` is the absent parent's final answer. It is never XK's final.
- The mirrors repeat their messages. A count of assistant messages that includes them is
  wrong.

**Question C.** Which sessions hold evidence for task zz-000021, and of what kind?

**Expected.** The task record is TD, the document `tasks show zz-000021 --json` returns.
Its note at `2026-10-12T12:00:30Z` is stamped with `harness_session`
`claude-code:c0000000-0000-4000-8000-000000000022`.

| Session | Evidence | Turn | Ownership |
|---|---|---|---|
| CT1 | `provenance_stamp`, ref zz-000021 with the note's `at` | `CT1:1`–`CT1:7`, whose span holds 12:00:30 | yes |
| CT1 | `task_evidence: session`, association through the session's stamp | `CT1:8`–`CT1:11`, after the note's span | session association only: no evidence inside this turn |
| CT3 | `unsuccessful_task_command` at `CT3:2#0`: one segment, result `CT3:3#0` `is_error` (basis `result_is_error`) | `CT3:1`–`CT3:10` | no: an attempt |
| CT3 | `task_command` at `CT3:4#0` (`false && tasks start zz-000021`) and `CT3:6#0` (`tasks start zz-000021 && false`), results `is_error` | `CT3:1`–`CT3:10` | no |
| CT2 | `textual_mention` at `CT2:1`, selected only when mentions are asked for | `CT2:1`–`CT2:4` | no |

CT1's records never name zz-000021: the stamp is its only evidence. Its two typed-human
turns are completed: the first spans 12:00:00–12:01:01 and the second 12:02:00–12:02:11.
Only the first holds the note at 12:00:30. The second carries the session-level label,
which associates it with the task without claiming evidence inside that turn. Without
obs's index only the stamp is found, and coverage says so.

**Hard negatives.**
- A chain's error result belongs to the whole chain. `false && tasks start zz-000021`
  failed before `tasks` ran, and `tasks start zz-000021 && false` failed after it
  succeeded. Neither is `unsuccessful_task_command`.
- CT2's mention is never ownership evidence, and without mentions it selects nothing.

**Question D.** Search ESC and ESM, as explicit files, for `needle`.

**Expected.**
- ESC: `found` at `ESC:1`, whose text `"\u006eeedle"` decodes to `needle`. The byte string
  `needle` occurs nowhere in the file, so a byte prefilter would skip the file and miss
  the match.
- ESM: `ESM:2` is an `unparsed` object with `raw_match` true, and the outcome is
  `unknown`. `ESM:1` does not match.

## Required distinctions

| Distinction | Cases |
|---|---|
| Both harnesses; home routing (personal/work, archived) | SL3, SL4, SL5, SL6, SL7 |
| Historical outputs versus inputs | SL2, SL6, SL7 |
| Call/result pairing, split records and content-block references | SL1, SL6, SL7, SL9, SL11 |
| Human versus injected or copied history (by origin, not by a leading `<`) | SL1, SL2, SL5, SL6, SL7, SL8, SL11 |
| Runtime versus creation (and requested) model | SL1, SL3 |
| Child→parent, parent→child, SDK dispatch links | SL3, SL7, SL8, SL9 |
| Incidental and inherited parent fields | SL3, SL8, SL11 |
| Mention versus work ownership | SL2, SL7, SL11 |
| Empty match with missing, unreadable, malformed, truncated coverage | SL4, SL10 |
| Unknown outcomes preserved | SL7 (unavailable brief without binding), SL10, SL11 (escaped text in a malformed line) |
| Aggregates through ordinary JSON processing | SL6 |
| Turn boundaries, final versus commentary, and turn status in both harnesses | SL11 |
| Fork history whose inherited thread is absent | SL11 |
| Task evidence: stamp, single-segment attempt, chain error and mention | SL11 |
| Escaped text in parsed and malformed lines | SL11 |

## Frozen index controls and side inputs

The catalogue declares native JSONL transcript samples. These separate frozen oracle
inputs preserve the prior consumer’s outcomes and do not assert native emission:

- `index/old-controls.json`
- `index/task2-old-controls.json`
- `index/task2-policy-controls.json`
- `index/task2-usage-storage-controls.json`

Antigravity (`agy`) discovery and index fixtures pair their transcripts with synthetic
SQLite seed scripts loaded into a temporary `conversation_summaries.db` beside `brain/`:

- `agy/.gemini/antigravity-cli/conversation_summaries.sql`
- `agy-index/.gemini/antigravity-cli/conversation_summaries.sql`

The corpus check accounts for the historical table, catalogue, these four controls,
these two SQL side inputs and the catalogue file itself, with exact set equality. The
controls include one explicit synthetic instruction-source name under a fictitious
home; the privacy check admits that exact literal alongside the synthetic UUID
namespaces (`c0000000-0000-4000-8000-*` for Claude, `01900000-0000-7000-8000-*` for
Codex, and `a9000000-0000-4000-8000-*` and `b9000000-0000-4000-8000-*` for
Antigravity). Every other private-path or identifier pattern remains rejected. Fixture
bytes are frozen; control and side-input files are not additional transcript samples.
