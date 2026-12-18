"""The turn-pause hook: one native hook call in, at most one JSON decision out.

Every event goes through engine.feed under the root's state lock. The PreToolUse
decision checks, in order: an ended root (bookkeeping only), a changed limits file or a
crossed limit (the pause), a protected path, then, while paused, the closing allowlist
with its grace. A PreToolUse
the hook cannot judge is refused with the error; no other event is ever blocked or
answered with a decision (a blocked Stop makes the agent continue). Slow work (the
notification) runs after the state is written, and its result is recorded in a second
short locked update. A session launched from another session's shell tool is a child of
that session's root (link.py): its events go to the root's record under an agent name of
its own, so it never starts a turn, sets a budget or counts a root call. Spec:
docs/turn-pause.md.

Every call pays for its imports (they were most of its latency), so this module and
those it imports keep to _json, os, sys, time, stat, fcntl and _sha2: no json, re,
dataclasses, typing, tempfile, pathlib or hashlib, and the allowlist (with shlex) loads
only for a paused or ended root. tools/test_turn_pause_hook.py checks the import set.
"""
from __future__ import annotations

import os
import sys
import time

from . import adapters, counters, engine, link, notify, spend
from .engine import Decision
from .events import Event
from .limits import DEFAULTS_FILE, duration, file_sha256, load, with_budget
from .protect import MAX_NODES, TooManyNodes, too_many_nodes, touches_protected
from .record import jdumps, jloads
from .spend import Entry
from .state import RootState, Store, Wakeup, state_path

__all__ = (
    'CHECKOUT',
    'WIRING',
    'HOME_LINKS',
    'GRACE',
    'MAX_PAYLOAD_BYTES',
    'OUTPUT_EVENTS',
    'GOAL_CLAUSE',
    'ROOT_TEXT',
    'CHILD_TEXT',
    'CHILD_ENDED_TEXT',
    'CHILD_SPEND_TEXT',
    'LIMITS_CHANGED_HEAD',
    'SPEND',
    'SPEND_ROOT_TEXT',
    'SPEND_INJECT_TEXT',
    'WARNING_TEXT',
    'COMPACTION_WARNING_TEXT',
    'BUDGET_TEXT',
    'MALFORMED_TEXT',
    'WAKE_TEXT',
    'ENDED_TEXT',
    'NODES_TEXT',
    'GRACE_TEXT',
    'HARNESS_NAMES',
    'LIMITS_CHANGED',
    'OWNER_LINE',
    'USAGE',
    'spend_measurement',
    'refusal',
    'warning',
    'protected_paths',
    'find_harness_pid',
    'harness_above',
    'is_ancestor',
    'current_harness_pid',
    'Judge',
    'decide',
    'main',
)

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The hook wiring in this checkout, and the harness home files that link to it
# (links.toml), protected with the state directory, the limits file and the facts
# snapshot (which decides, among other things, whether compactions are counted).
WIRING = ('harnesses/claude/settings.json', 'harnesses/codex/hooks.json', 'harnesses/codex/work/hooks.json', 'harnesses/claude/work/settings.json')
HOME_LINKS = ('.claude/settings.json', '.claude-work/settings.json', '.codex/hooks.json', '.codex-work/hooks.json')
GRACE = 25
# The largest PreToolUse the hook judges; a larger one is refused (fail closed). Bytes
# alone do not bound the time: just under this cap, a payload of tiny elements has some
# sixteen million JSON nodes and took the entry over 5 s to parse and walk, past the hook
# timeout. So a PreToolUse is also refused, paused or not, past protect.MAX_NODES nodes,
# counted on the raw bytes before parsing (about 0.15 s at the cap). Within both bounds
# parsing and the protected-path scan stay well inside the timeout (measured in the Task 6
# report, fix round 2). Every other event is parsed whatever its size, since only
# json.loads (linear, in C) runs over it, so an oversized PostToolUse still closes its
# call and an oversized prompt still starts a turn; only the budget directive of an
# oversized prompt is not parsed.
MAX_PAYLOAD_BYTES = 32 * 1024 * 1024
OUTPUT_EVENTS = ('PreToolUse', 'UserPromptSubmit')

GOAL_CLAUSE = (
    ', then pause an active goal only if the user explicitly requested its pause. If an active '
    'goal lacks that authorization, leave its status unchanged, name it in the pause report '
    'and include a request for the user to authorize its pause; do not claim it is paused'
)
ROOT_TEXT = (
    'turn paused: {limit} over its limit (active {a} of {A}, root calls {c}/{C}, tree spawns {s}/{S}, '
    'root compactions {k}/{K} (advisory)). Start nothing new and stop the work you already started: interrupt '
    'your subagents and the sessions you launched, stop your background calls and processes'
    + GOAL_CLAUSE
    + '. Then record the durable pause report the turn-pause rule describes with single-line '
    'tasks note calls (file writes are refused while paused; split across notes past 16,384 '
    'characters), park your task --waiting-on user --reason decision '
    '--decision-kind question --decision-origin workflow --decision-text "<the continuation decision>", '
    'and end your turn with the continuation decision and any exact budget: line in your closing message '
    '(question tools are refused while paused). If '
    'another agent launched this session, park any claim --waiting-on agent for that agent and '
    'return a short status (done, left, running) instead of a pause report. Only bookkeeping, '
    'plain reads and stopping your own work are allowed now; hq pause status shows the counts.')
SPEND = 'spend'
SPEND_ROOT_TEXT = (
    "turn paused: spend. This agent tree's token spend is far outside its harness's normal "
    'range: {measurement}. Start nothing new and stop the work you already started: interrupt '
    'your subagents and the sessions you launched, stop your background calls and processes'
    + GOAL_CLAUSE
    + '. Then record the signal (value, threshold, episode) with single-line tasks note calls, '
    'park your task --waiting-on user --reason decision --decision-kind question '
    '--decision-origin workflow --decision-text "<how to proceed after the signal>" with the '
    'signal in the park note, '
    'report the signal to the user, and end your turn. Investigation starts in the next turn. '
    'If another agent launched this session, park any claim --waiting-on agent for that agent '
    'and return a short status (done, left, running) instead. Only bookkeeping, plain reads and '
    'stopping your own work are allowed now; hq pause status shows the signal.'
)
SPEND_INJECT_TEXT = (
    "turn-pause: spend signal. This agent tree's token spend went far outside its harness's "
    'normal range while it was idle: {measurement}. Report the signal to the user first, then '
    "investigate its cause in this turn (obs's growth report on the tree, the polling pattern "
    "behind it) and record it on the task, before any of the original task's work resumes. Do "
    'not park or end the turn for this. The original work resumes only with a fix or a '
    "mitigation that removes the cause, or on the user's explicit instruction."
)
CHILD_TEXT = (
    "turn paused by your controller's limit ({limit}). Start nothing new and stop the work you "
    'already started (your background calls and processes), park any claim --waiting-on agent '
    'for your controller, and return a short status (done, left, running). Do not write a '
    'pause report.')
LIMITS_CHANGED_HEAD = ('turn paused: the turn limits file changed mid-turn (active {a} of {A}, root calls {c}/{C}, '
                       'tree spawns {s}/{S}, root compactions {k}/{K} (advisory)). ')
WARNING_TEXT = ('turn-pause: warning only: {limit} at {n}% ({used} of {value}). '
                'Continue authorized work; this is not a pause or a new approval gate. '
                'Give a concise status update and prepare to stop only if a limit is exceeded '
                'or a genuine human gate is reached. hq pause status is the authoritative hook snapshot; '
                'do not add worker calls to root calls. Exact limits are allowed, including the root compaction limit.')
COMPACTION_WARNING_TEXT = (
    'turn-pause: compactions at {used} of {value} (advisory). Compaction does not pause the turn; '
    'continue authorized work while active, calls and spawns remain within their limits.')
BUDGET_TEXT = 'turn-pause: budget for this turn: active {a}, {c} root calls, {s} tree spawns, {k} root compactions (advisory).'
MALFORMED_TEXT = ('turn-pause: the first line looks like a budget but does not parse ({reason}); '
                  'the default limits apply. Mention it in your next report; do not stop for it.')
WAKE_TEXT = ('turn-pause: this prompt matches a pending scheduled prompt and was read as a scheduled '
             'wake, not a new turn; if the user typed it, ask them to rephrase.')
ENDED_TEXT = ('turn-pause: root session ended; a genuine root prompt is required to resume. '
              'Another process on the same session may have ended it. Until that prompt only '
              'single-line tasks feedback, tasks note, tasks park and hq pause status or limits run: '
              'report a wrong block with one, then tell the user what is unfinished and end the turn.')
CHILD_ENDED_TEXT = ('turn-pause: the session that launched this one has ended, and this session stays '
                    'under its turn. Only single-line tasks feedback, tasks note, tasks park and hq pause '
                    'status or limits run: park any claim --waiting-on agent for the agent that launched '
                    'you, return a short status (done, left, running) and stop.')
CHILD_SPEND_TEXT = ("turn paused: spend. This session's own token spend is far outside its harness's "
                    'normal range: {measurement}. Start nothing new and stop the work you already '
                    'started (your background calls and processes), park any claim --waiting-on agent '
                    'for the agent that launched you, and return a short status (done, left, running) '
                    'that gives the signal (value, threshold, episode). Only bookkeeping, plain reads '
                    'and stopping your own work are allowed now.')
NODES_TEXT = (f'turn-pause: the tool input has more than {MAX_NODES} JSON nodes, more than any real tool '
              'input needs and more than the hook can check in time, so the call is refused. Split the '
              'work into smaller calls.')
GRACE_TEXT = (f'the {GRACE} allowlisted reads of grace are used up; only bookkeeping and stopping your '
              'own work remain')
HARNESS_NAMES = ('claude', 'codex')
LIMITS_CHANGED = 'limits-changed'
OWNER_LINE = (
    '(owner: hq; a wrong or unclear block is feedback: '
    'tasks feedback --project hq — see Feedback in your instructions)'
)


def _deny(reason: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': f'{reason}\n{OWNER_LINE}'}}


def _context(event: str, text: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}


def _turn(rs: RootState):
    if rs.turn is None:
        raise ValueError(f'{rs.harness} {rs.root} has no turn')
    return rs.turn


def _counts(rs: RootState) -> dict:
    t = _turn(rs)
    lim = t.limits
    return dict(a=duration(t.active), A=duration(lim.active_seconds), c=t.calls, C=lim.calls, s=t.spawns,
                S=lim.spawns, k=t.compactions, K=lim.compactions)


def spend_measurement(entry: Entry, harness: str) -> str:
    credits = (
        f'; credits drawn in 24 h: {entry.credits_drawn_24h:g}'
        if entry.credits_drawn_24h is not None and entry.credits_drawn_24h > 0
        else ''
    )
    return (
        f'obs measured {entry.value / 1_000_000:.1f}M tokens in {entry.window_hours} h '
        f'against a threshold of {entry.threshold / 1_000_000:.1f}M '
        f'(ratio {entry.ratio:.2f}; episode {entry.episode}{credits})'
    )


def refusal(rs: RootState, agent: str | None) -> str:
    if agent is not None:
        return CHILD_TEXT.format(limit=rs.paused)
    if rs.paused == SPEND:
        if rs.spend_snapshot is None:
            raise ValueError(f'{rs.harness} {rs.root} is spend-paused without spend_snapshot')
        return SPEND_ROOT_TEXT.format(measurement=spend_measurement(rs.spend_snapshot, rs.harness))
    if rs.paused == LIMITS_CHANGED:
        return LIMITS_CHANGED_HEAD.format(**_counts(rs)) + ROOT_TEXT[ROOT_TEXT.index('Start nothing new'):]
    return ROOT_TEXT.format(limit=rs.paused, **_counts(rs))


def warning(rs: RootState, name: str) -> str:
    t = _turn(rs)
    used = t.active if name == 'active' else getattr(t, name)
    limit = t.limits.active_seconds if name == 'active' else getattr(t.limits, name)
    shown = duration if name == 'active' else (lambda v: str(int(v)))
    if name == 'compactions':
        return COMPACTION_WARNING_TEXT.format(used=shown(used), value=shown(limit))
    label = {'active': 'active time', 'calls': 'root calls', 'spawns': 'tree spawns'}[name]
    return WARNING_TEXT.format(limit=label, n=int(used * 100 // limit) if limit > 0 else 100, used=shown(used), value=shown(limit))


def protected_paths(store_dir, limits_path, env: Mapping[str, str]) -> dict[str, str]:
    """Every protected path, each with the category a refusal names it by."""
    paths = {os.fspath(store_dir): 'pause-state', os.fspath(limits_path): 'turn-limits',
             DEFAULTS_FILE: 'turn-limits', adapters.SNAPSHOT: 'facts-snapshot'}
    wiring = [os.path.join(CHECKOUT, w) for w in WIRING]
    if env.get('HOME'):
        wiring += [os.path.join(env['HOME'], h) for h in HOME_LINKS]
    paths.update(dict.fromkeys(wiring, 'hook-wiring'))
    paths.update(dict.fromkeys(spend.protected_paths(env), 'spend-state'))
    return paths


def _deny_protected(harness: str, tool: str, tool_input, protected: dict[str, str]) -> dict:
    from .diagnosis import explain  # with the allowlist: only a refused call needs it
    return _deny(explain(harness, tool, tool_input, protected))


def _spend_path(env: Mapping[str, str]) -> str:
    try:
        return os.path.join(spend.obs_state_dir(env), spend.SIGNAL_NAME)
    except ValueError:
        return spend.SIGNAL_NAME


def _status(pid: int, proc) -> dict | None:
    try:
        with open(os.path.join(os.fspath(proc), str(pid), 'status')) as f:
            text = f.read()
    except OSError:
        return None
    return dict(line.split(':', 1) for line in text.splitlines() if ':' in line)


def _parent(fields: dict) -> int:
    try:
        return int(fields.get('PPid', '0').strip())
    except ValueError:
        return 0


def find_harness_pid(start: int, proc='/proc') -> int | None:
    """The nearest ancestor (from start) named claude or codex; failing that, the nearest
    node running either; None when neither is found or /proc cannot be read."""
    node = None
    pid, seen = start, set()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        fields = _status(pid, proc)
        if fields is None:
            break
        name = fields.get('Name', '').strip()
        if name in HARNESS_NAMES:
            return pid
        if name == 'node' and node is None:
            import re
            try:
                with open(os.path.join(os.fspath(proc), str(pid), 'cmdline'), 'rb') as f:
                    argv = f.read().decode(errors='replace').split('\0')
            except OSError:
                argv = []
            if any(re.search(r'(^|/)(claude|codex)([-./]|$)', a) for a in argv[1:]):
                node = pid
        pid = _parent(fields)
    return node


def harness_above(pid: int, proc='/proc') -> int | None:
    """The nearest harness process above pid (find_harness_pid from its parent)."""
    fields = _status(pid, proc)
    return None if fields is None else find_harness_pid(_parent(fields), proc)


def is_ancestor(pid: int, start: int, proc='/proc') -> bool:
    """Whether pid is start or one of its ancestors."""
    current, seen = start, set()
    while current > 0 and current not in seen:
        if current == pid:
            return True
        seen.add(current)
        fields = _status(current, proc)
        if fields is None:
            return False
        current = _parent(fields)
    return False


def current_harness_pid(recorded: int | None, start: int, proc='/proc') -> int | None:
    """The recorded harness pid while it is still an ancestor of start; otherwise (a
    resumed session runs under a new process) the one found again."""
    if recorded is not None and is_ancestor(recorded, start, proc):
        return recorded
    return find_harness_pid(start, proc)


def _live_prompters(rs: RootState, leaving: int | None) -> set[int]:
    """The processes with a genuine prompt in this root that still run, without `leaving`.
    A session resumed in a second process has one root in two processes."""
    return {p for p in rs.other_pids | {rs.harness_pid}
            if p is not None and p != leaving and find_harness_pid(p) == p}


def _take(rs: RootState) -> None:
    """Record the process of a genuine prompt, beside the other live prompters."""
    pid = find_harness_pid(os.getppid())
    rs.other_pids = _live_prompters(rs, pid)
    rs.harness_pid = pid


def _leave(rs: RootState, ending: int | None) -> bool:
    """Drop an ending process; whether another live prompter keeps the root. An ending
    process that cannot be identified ends the root."""
    left = set() if ending is None else _live_prompters(rs, ending)
    if left:
        rs.harness_pid = rs.harness_pid if rs.harness_pid in left else min(left)
        rs.other_pids = left - {rs.harness_pid}
    return bool(left)


def _ended(harness: str, payload: dict, protected: dict[str, str], child: bool = False) -> dict | None:
    """The answer to a tool call on an ended root, from the root or (child) a session
    linked to it: bookkeeping passes, so a wrong block can be reported; every other call
    is refused."""
    from . import allowlist  # with shlex: only a paused or ended root needs it
    tool_input = payload.get('tool_input')
    owned = allowlist.Owned(frozenset(), frozenset(), None)
    verdict = allowlist.classify(harness, payload.get('tool_name'), tool_input, owned)
    if verdict.klass != 'bookkeeping':
        return _deny(f'{CHILD_ENDED_TEXT if child else ENDED_TEXT} This call: {verdict.reason}.')
    if touches_protected(tool_input, protected):
        return _deny_protected(harness, payload.get('tool_name'), tool_input, protected)
    return None


class Judge:
    """The real decision for one PreToolUse's tool_start."""

    def __init__(self, harness: str, payload: dict, limits_sha: str, protected: dict[str, str],
                 record=None, entry: Entry | None = None, child: link.Link | None = None,
                 own: Entry | None = None):
        """harness: the calling session's, which shapes its tool input. child: the link of
        a calling session that is a linked child of the root being judged. own: that
        child's fresh spend entry for its own tree (obs measures a shell-launched session
        as a tree of its own)."""
        self.harness, self.payload, self.limits_sha, self.protected = harness, payload, limits_sha, protected
        self.record = record
        self.entry = entry
        self.child = child
        self.own = own

    def __call__(self, rs: RootState, ev: Event) -> Decision:
        tool_input = self.payload.get('tool_input')
        turn = _turn(rs)
        if (rs.paused == SPEND and self.entry is not None
                and rs.spend_snapshot is not None
                and self.entry.episode == rs.spend_snapshot.episode
                and self.entry.measured_at >= rs.spend_snapshot.measured_at):
            rs.spend_snapshot = self.entry
        if rs.paused is None:
            limit = LIMITS_CHANGED if self.limits_sha != turn.limits_sha else counters.crossed(turn)
            if limit is not None:
                rs.paused = limit
                return Decision(False, _deny(refusal(rs, ev.agent)), limit)
            if self.record is not None and spend.is_due(self.record.spend, self.entry):
                rs.paused = SPEND
                rs.spend_snapshot = self.entry
                if ev.agent is None:
                    self.record.spend = spend.deliver(self.record.spend, self.entry.value)
                return Decision(False, _deny(refusal(rs, ev.agent)), SPEND)
        try:
            if touches_protected(tool_input, self.protected):
                from .allowlist import protected_read  # parse only a protected-path match
                if not protected_read(self.harness, ev.tool, tool_input):
                    return Decision(False, _deny_protected(self.harness, ev.tool, tool_input, self.protected), None)
        except TooManyNodes:
            return Decision(False, _deny(NODES_TEXT), None)
        if rs.paused is not None or self.own is not None:
            return self._paused(rs, ev, tool_input)
        # A warning is the controller's to act on: it waits for a call that is not a
        # linked child's.
        due = counters.due_warnings(turn) if self.child is None else None
        if due:
            turn.warned.update(due)
            return Decision(True, _context('PreToolUse', '\n'.join(warning(rs, n) for n in due)), None)
        return Decision(True, None, None)

    def _paused(self, rs: RootState, ev: Event, tool_input) -> Decision:
        from . import allowlist  # with shlex: only a paused turn needs it
        if self.child is not None:
            # A linked child stops only what runs under its own harness process: the
            # root's workers, scheduled prompts and processes are not its to cancel.
            owned = allowlist.Owned(frozenset(), frozenset(), self.child.pid)
        else:
            owned = allowlist.Owned(frozenset(rs.worker_names), frozenset(rs.cron_jobs),
                                    current_harness_pid(rs.harness_pid, os.getppid()))
        verdict = allowlist.classify(self.harness, ev.tool, tool_input, owned)
        if verdict.klass in ('bookkeeping', 'cancellation'):
            return Decision(True, None, None)
        if verdict.klass == 'read':
            session = ev.agent or 'root'
            used = rs.grace_used.get(session, 0)
            if used < GRACE:
                rs.grace_used[session] = used + 1
                return Decision(True, None, None)
            why = GRACE_TEXT
        else:
            why = verdict.reason
        if rs.paused == SPEND and ev.agent is None and self.record is not None:
            if rs.spend_snapshot is None:
                raise ValueError(f'{rs.harness} {rs.root} is spend-paused without spend_snapshot')
            if self.record.spend is not None and self.record.spend.episode == rs.spend_snapshot.episode:
                self.record.spend = spend.deliver(self.record.spend, rs.spend_snapshot.value)
        if rs.paused is None:
            # Not a pause of the root: only this child's own tree is over its threshold,
            # so only its calls are refused, for as long as the signal is fresh.
            head = CHILD_SPEND_TEXT.format(measurement=spend_measurement(self.own, self.harness))
        else:
            head = refusal(rs, ev.agent)
        return Decision(False, _deny(f'{head} This call: {why}.'), None)


def _never(rs: RootState, ev: Event) -> Decision:
    raise AssertionError(f'{ev.kind} needs no decision')


def _prompt(rs: RootState, harness: str, payload: dict, now: float, limits_path, agent: str | None,
            oversized: bool, record, counted: bool, entry: Entry | None = None) -> dict | None:
    from . import history
    from .prompt import Budget, Malformed, empty_guards, is_genuine, parse_budget
    text = payload.get('prompt')
    if not isinstance(text, str):
        raise ValueError('UserPromptSubmit payload has no prompt string')
    kind = engine.prompt_kind(rs, harness, text, now, agent)
    if kind == 'turn':
        record.spend = spend.reconcile(record.spend, entry)
        pending = spend.is_pending(record.spend)
        due = (not pending) and spend.is_due(record.spend, entry)
        before = history.snapshot(rs, compactions_counted=counted)
        if before is None and record.ended_at is not None:
            before = next((e['snapshot'] for e in reversed(record.events)
                           if e['turn'] == record.turn_serial and e['snapshot'] is not None), None)
        limits, sha = load(limits_path)
        budget = None if oversized else parse_budget(text)
        note = None
        if isinstance(budget, Budget):
            limits = with_budget(limits, budget)
            note = BUDGET_TEXT.format(a=duration(limits.active_seconds), c=limits.calls, s=limits.spawns,
                                      k=limits.compactions)
        elif isinstance(budget, Malformed):
            note = MALFORMED_TEXT.format(reason=budget.reason)
        engine.start_turn(rs, now, limits, sha, note)
        _take(rs)
        after_snap = history.snapshot(rs, compactions_counted=counted)
        history.start_turn(record, now, origin='genuine_user', before=before, after=after_snap)
        record.ended_at = None
        record.prompt_guards = empty_guards()
        if pending:
            record.spend = spend.acknowledge(record.spend)
        elif due:
            record.spend = spend.inject(record.spend, entry.value)
            history.append_event(record, 'warning', now, reason=SPEND, snapshot=after_snap)
            spend_note = SPEND_INJECT_TEXT.format(measurement=spend_measurement(entry, harness))
            note = spend_note if note is None else f'{note}\n{spend_note}'
        return None if note is None else _context('UserPromptSubmit', note)
    if rs.turn is None:
        engine.start_turn(rs, now, *load(limits_path))
        history.start_turn(record, now, origin='implicit', before=None,
                           after=history.snapshot(rs, compactions_counted=counted))
    engine.feed(rs, [Event(now, agent, 'tick')], _never)
    if kind == 'wake' and is_genuine(text, harness):
        return _context('UserPromptSubmit', WAKE_TEXT)
    return None


def _response(payload: dict):
    """A tool_response, decoded when Codex sends it as JSON text."""
    response = payload.get('tool_response')
    if isinstance(response, str):
        try:
            return jloads(response)
        except ValueError:
            return response
    return response


def _record(rs: RootState, harness: str, event: str, payload: dict, now: float, allowed: bool) -> list[str]:
    """Ownership and scheduled-prompt records (Task 5 checks the former). Returns the
    payload shapes it could not read, for the caller to raise once the state is written:
    raising here would discard the event's counter update with it."""
    problems = []
    agent = adapters.agent_of(payload)
    if agent is not None and not adapters.is_summarizer(harness, event, payload):
        rs.workers.add(agent)
    if isinstance(payload.get('cwd'), str):
        rs.cwd = payload['cwd']
    tool = payload.get('tool_name')
    tool_input = payload.get('tool_input') if isinstance(payload.get('tool_input'), dict) else {}
    if event == 'PreToolUse' and allowed:
        if harness == 'codex' and tool == 'collaborationspawn_agent':
            name = tool_input.get('task_name')
            if isinstance(name, str) and name:
                rs.worker_names.add(name)
        if harness == 'claude-code' and tool == 'ScheduleWakeup':
            if tool_input.get('stop') is True:
                rs.wakeups.clear()
            elif isinstance(tool_input.get('prompt'), str):
                # Provisional window from the requested delay; PostToolUse sets the real one.
                delay = tool_input.get('delaySeconds')
                fire = now + (delay if isinstance(delay, (int, float)) and not isinstance(delay, bool) else 0)
                rs.wakeups.append(Wakeup(tool_input['prompt'], fire - engine.WAKE_BEFORE, fire + engine.WAKE_AFTER))
    elif event == 'PostToolUse':
        response = _response(payload)
        if harness == 'codex' and tool == 'collaborationspawn_agent':
            if isinstance(response, dict) and isinstance(response.get('task_name'), str):
                rs.worker_names.add(response['task_name'])
            else:
                problems.append(f'spawn_agent response has no task_name: {str(response)[:200]!r}')
        elif harness == 'claude-code' and tool == 'ScheduleWakeup' and isinstance(response, dict):
            fire = response.get('scheduledFor')
            wake = _last_wakeup(rs, tool_input.get('prompt'))
            if isinstance(fire, (int, float)) and wake is not None:
                wake.not_before = fire / 1000 - engine.WAKE_BEFORE
                wake.not_after = fire / 1000 + engine.WAKE_AFTER
        elif harness == 'claude-code' and tool == 'CronCreate':
            job = response.get('id') if isinstance(response, dict) else None
            text = tool_input.get('prompt')
            if isinstance(job, str) and isinstance(text, str):
                rs.cron_jobs[job] = text
            else:
                problems.append(f'CronCreate response has no id or input no prompt: {str(response)[:200]!r}')
        elif harness == 'claude-code' and tool == 'CronDelete':
            rs.cron_jobs.pop(tool_input.get('id'), None)
    elif event == 'PostToolUseFailure':
        if harness == 'claude-code' and tool == 'ScheduleWakeup':
            wake = _last_wakeup(rs, tool_input.get('prompt'))
            if wake is not None:
                rs.wakeups.remove(wake)
    elif event == 'Stop' and harness == 'claude-code' and 'session_crons' in payload:
        crons = payload['session_crons']
        if isinstance(crons, list) and all(
                isinstance(c, dict) and isinstance(c.get('id'), str) and isinstance(c.get('prompt'), str) for c in crons):
            rs.cron_jobs = {c['id']: c['prompt'] for c in crons}
        else:
            problems.append(f'Stop session_crons is not a list of {{id, prompt}}: {str(crons)[:200]!r}')
    return problems


def _last_wakeup(rs: RootState, text) -> Wakeup | None:
    for wake in reversed(rs.wakeups):
        if wake.text == text:
            return wake
    return None


def _notice(rs: RootState, harness: str, root: str, limit: str) -> tuple[str, str]:
    if limit == SPEND:
        if rs.spend_snapshot is None:
            raise ValueError(f'{harness} {root} is spend-paused without spend_snapshot')
        body = (
            f'{harness} session {root} in {rs.cwd or "an unknown directory"}: '
            f'{spend_measurement(rs.spend_snapshot, harness)}. Reply in the session to resume.'
        )
        return f'turn paused ({limit})', body
    c = _counts(rs)
    body = (f'{harness} session {root} in {rs.cwd or "an unknown directory"}: active {c["a"]} of {c["A"]}, root calls {c["c"]}/{c["C"]}, '
            f'tree spawns {c["s"]}/{c["S"]}, root compactions {c["k"]}/{c["K"]} (advisory). Reply in the session to resume.')
    return f'turn paused ({limit})', body


def decide(harness: str, event: str, payload: dict, now: float, store: Store, limits_path,
           env: Mapping[str, str], *, oversized: bool = False) -> dict | None:
    """The decision JSON (a deny, or added context) or None. A PreToolUse that cannot be
    judged is denied with the error; any other event's error is raised to the entry.
    oversized: the payload was over MAX_PAYLOAD_BYTES, so a prompt's budget is not parsed."""
    limits_path = os.fspath(limits_path)
    if event != 'PreToolUse':
        return _decide(harness, event, payload, now, store, limits_path, env, oversized)
    try:
        return _decide(harness, event, payload, now, store, limits_path, env, oversized)
    except Exception as e:
        return _deny(f'turn-pause could not judge this call, so it is refused: {type(e).__name__}: {e}')


def _owner(harness: str, session: str, store: Store, env: Mapping[str, str]) -> tuple[link.Link, bool]:
    """The session's link for the harness process this call runs under, and whether this
    call decided it. A link decided for another process (the session was resumed) is
    decided again. A new link to a root is not written here: the caller writes it once
    the root's record holds the child's spawn, so a call that fails is decided again."""
    pid = find_harness_pid(os.getppid())
    links = link.Links(store.dir)
    found = links.read(harness, session)
    if found is not None and found.pid == pid:
        return found, False
    found = link.evaluate(store, links, harness, session, pid, env, above=lambda: harness_above(pid))
    if found.root is None:
        links.write(harness, session, found)
    return found, True


def _as_child(events: list[Event], tag: str) -> list[Event]:
    """A linked child's events under its own names in the root's record: the session
    itself is agent `tag`, its native subagents `tag/<agent_id>`, and its spawn keys
    cannot meet the root's."""
    return [Event(ev.t, tag if ev.agent is None else f'{tag}/{ev.agent}', ev.kind, ev.call_id, ev.tool,
                  None if ev.key is None else f'{tag}/{ev.key}') for ev in events]


def _decide(harness, event, payload, now, store, limits_path, env, oversized):
    facts = adapters.load_facts()
    session, events = adapters.normalize(harness, event, payload, now, facts)
    agent = adapters.agent_of(payload)
    owner, fresh = _owner(harness, session, store, env)
    child = owner if owner.root is not None else None
    if child is None:
        root_harness, root = harness, session
    else:
        # The root's harness owns the record, its history, its compaction count and its
        # spend signal; the payload is still read as the calling session's harness shapes it.
        root_harness, root = child.root
        tag = f'{harness}:{session}'
        events = _as_child(events, tag)
        agent = tag if agent is None else f'{tag}/{agent}'
    counted = bool(facts.compact_events.get(root_harness))
    if event == 'SessionEnd':
        # A child's end ends nothing: its calls were never in flight in the root's turn.
        if agent is None:
            ending = find_harness_pid(os.getppid())
            store.end(harness, root, now, compactions_counted=counted,
                      held=lambda rs: _leave(rs, ending))
            store.prune(now, compactions_counted={h: bool(v) for h, v in facts.compact_events.items()})
            link.Links(store.dir).prune(now)
        return None
    limits_sha = file_sha256(limits_path) if event == 'PreToolUse' else None
    protected = protected_paths(store.dir, limits_path, env) if event == 'PreToolUse' else None
    pause = None
    sig = before_sig = None
    now_ms = int(now * 1000)
    with store.locked(root_harness, root, create=child is None) as record:
        rs = None if record is None else record.state
        if rs is None:
            if child is not None:
                # The root has ended (or its record is gone): the child stays under it.
                return _ended(harness, payload, protected, child=True) if event == 'PreToolUse' else None
            if event == 'UserPromptSubmit':
                from .prompt import guarded_prompt_kind, is_genuine
                text = payload.get('prompt')
                if not isinstance(text, str):
                    raise ValueError('UserPromptSubmit payload has no prompt string')
                if agent is not None or not is_genuine(text, harness):
                    return None
                if guarded_prompt_kind(record.prompt_guards, text, now) == 'wake':
                    return _context('UserPromptSubmit', WAKE_TEXT)
                rs = record.state = RootState(harness, root, None)
            elif event == 'PreToolUse':
                return _ended(harness, payload, protected)
            else:
                return None
        if child is None:
            if isinstance(payload.get('cwd'), str):
                rs.cwd = payload['cwd']
            if rs.harness_pid is None and (rs.turn is None or event == 'UserPromptSubmit'):
                rs.harness_pid = find_harness_pid(os.getppid())
        if rs.turn is None and (event != 'UserPromptSubmit' or child is not None):
            from . import history
            engine.start_turn(rs, now, *load(limits_path))
            history.start_turn(record, now, origin='implicit', before=None,
                               after=history.snapshot(rs, compactions_counted=counted))
        if child is not None and fresh:
            # One spawn for each launched process, counted when its link is decided.
            engine.feed(rs, [Event(now, tag, 'spawn', key=f'shell:{tag}:{child.pid}')], _never)
        entry = own = None
        if event in ('PreToolUse', 'UserPromptSubmit'):
            before_sig = rs.spend_cache
            sig = spend.read(env, root_harness, root, before_sig)
            rs.spend_cache = sig
            entry = spend.fresh_entry(sig, now_ms)
            if child is not None and event == 'PreToolUse' and sig.identity is not None:
                # obs keys a shell-launched session as a tree of its own: its signal is
                # read under its own name and refuses only its own calls.
                own = spend.fresh_entry(spend.read(env, harness, session, None), now_ms)
        output = None
        allowed = False
        if event == 'UserPromptSubmit':
            output = _prompt(rs, harness, payload, now, limits_path, agent, oversized, record, counted, entry)
        elif event == 'PreToolUse':
            record.spend = spend.reconcile(record.spend, entry)
            warned = set(rs.turn.warned)
            # A child's calls are judged but not kept in flight: a child that is killed
            # fires no hook, and a call left open would count idle time in full.
            decision = engine.feed(rs, events,
                                   Judge(harness, payload, limits_sha, protected, record, entry, child, own),
                                   in_flight=child is None)
            output, allowed = decision.output, decision.allow
            new_warned = rs.turn.warned - warned if rs.turn.warned != warned else None
            if new_warned or (decision.paused is not None and not rs.notified):
                from . import history
                snap = history.snapshot(rs, compactions_counted=counted)
                if new_warned:
                    for metric in sorted(new_warned):
                        history.append_event(record, 'warning', now, reason=metric, snapshot=snap)
                if decision.paused is not None and not rs.notified:
                    rs.notified = True
                    notice = dict(outcome='pending', error_code=None, desktop='unknown', relay='unknown',
                                  receipt='unknown', pause_sequence=record.event_serial + 1)
                    transition = history.append_event(record, 'enforced_pause', now, reason=decision.paused,
                                                      snapshot=snap, notification=notice)
                    pause = (_notice(rs, root_harness, root, decision.paused), record.generation,
                             record.turn_serial, transition['sequence'], snap)
        else:
            engine.feed(rs, events, _never, in_flight=child is None)
        if child is None:
            problems = _record(rs, harness, event, payload, now, allowed)
        else:
            # Only its names: the root's cwd, schedule and worker records stay the root's.
            rs.workers.add(agent)
            problems = []
        cwd = rs.cwd
    if child is not None and fresh:
        link.Links(store.dir).write(harness, session, child)
    if pause is not None:
        from . import history
        message, generation, turn, sequence, snap = pause
        error = notify.send(*message, env=env, agent=f'{root_harness}:{root}', cwd=cwd)
        with store.locked(root_harness, root, create=False) as record:
            if record is None or record.generation != generation:
                print('turn-pause: notification outcome unknown; original root generation unavailable', file=sys.stderr)
            else:
                notice = dict(outcome='error' if error else 'attempted', error_code='notify_failed' if error else None,
                              desktop='unknown', relay='unknown', receipt='unknown', pause_sequence=sequence)
                history.append_event(record, 'notification', now, reason=None, snapshot=snap,
                                     notification=notice, turn=turn)
                if record.state is not None and record.turn_serial == turn:
                    record.state.notify_error = error
    if sig is not None and (spend.state_of(sig, now_ms, False) != 'fresh' or sig is not before_sig):
        alert = spend.observe(store.dir, sig, _spend_path(env), now)
        if alert is not None:
            _, alerted_at, title, body = alert
            err = notify.desktop(title, body, env=env)
            if err:
                spend.record_alert(store.dir, alerted_at, err)
    if problems:
        raise ValueError(f'{event}: state written, records skipped: ' + '; '.join(problems))
    return output


USAGE = (f'usage: turn-pause --harness {"|".join(adapters.HARNESSES)} [--limits PATH] EVENT\n'
         '       turn-pause --write-facts-snapshot [PATH]')


def _args(argv: list[str]) -> tuple[str, str, str]:
    harness, limits_path, rest = None, DEFAULTS_FILE, []
    i = 0
    while i < len(argv):
        if argv[i] in ('--harness', '--limits') and i + 1 < len(argv):
            if argv[i] == '--harness':
                harness = argv[i + 1]
            else:
                limits_path = argv[i + 1]
            i += 2
        else:
            rest.append(argv[i])
            i += 1
    if harness not in adapters.HARNESSES or len(rest) != 1:
        raise ValueError(f'{USAGE}; got {argv!r}')
    return harness, limits_path, rest[0]


def main(argv: list[str], stdin=None, stdout=None, stderr=None, env: Mapping[str, str] = os.environ) -> int:
    """Run one hook call. Prints at most one JSON object and always exits 0: a PreToolUse
    that fails is refused, every other event's failure goes to stderr. With
    --write-facts-snapshot it instead regenerates the facts snapshot (exit 1 on failure)."""
    stdin = stdin or sys.stdin.buffer
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    if argv[:1] == ['--write-facts-snapshot']:
        if len(argv) > 2:
            print(USAGE, file=stderr)
            return 2
        target = argv[1] if len(argv) == 2 else adapters.SNAPSHOT
        adapters.write_snapshot(target)
        print(f'wrote {target}', file=stderr)
        return 0
    event = argv[-1] if argv else ''
    output = None
    try:
        harness, limits_path, event = _args(argv)
        raw = stdin.read()
        oversized = len(raw) > MAX_PAYLOAD_BYTES
        if oversized and event == 'PreToolUse':
            raise ValueError(f'the hook payload is {len(raw)} bytes, over the {MAX_PAYLOAD_BYTES} byte cap; '
                             'split the work into smaller calls')
        if event == 'PreToolUse' and too_many_nodes(raw):
            output = _deny(NODES_TEXT)
            return _emit(output, event, stdout)
        payload = jloads(raw)
        del raw
        output = decide(harness, event, payload, time.time(), Store(state_path(env)), limits_path, env,
                        oversized=oversized)
    except BaseException as e:  # nothing escapes: a crashing hook lets the call through
        if event == 'PreToolUse':
            output = _deny(f'turn-pause could not judge this call, so it is refused: {type(e).__name__}: {e}')
        else:
            print(f'turn-pause: {event or "?"}: {type(e).__name__}: {e}', file=stderr)
            output = None
    return _emit(output, event, stdout)


def _emit(output: dict | None, event: str, stdout) -> int:
    if output is not None and event in OUTPUT_EVENTS:
        stdout.write(jdumps(output) + '\n')
        stdout.flush()
    return 0
