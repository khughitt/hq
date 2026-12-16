"""The refusal and notice copy a held session reads (the procedure until Lore teaches it)."""
import time

__all__ = ['FENCE_UNREADABLE', 'notice', 'quiet_under_strong', 'refusal', 'stop_reason', 'strong_notice',
           'strong_refusal', 'strong_stop_reason']


def _expiry(ms: int) -> str:
    seconds = ms / 1000
    return f"{time.strftime('%H:%M', time.localtime(seconds))} ({time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))})"


def _wait_instruction(harness: str, request_id: str) -> str:
    command = f'`hq quiesce wait {request_id}`'
    if harness == 'claude-code':
        return (f"run {command} with the Bash tool's run_in_background set and a 600000 ms timeout; "
                "you may end your turn while it runs, and its completion resumes you.")
    if harness == 'codex':
        # Codex yields a session id after 10 s, and fires a command's PostToolUse only once that session is polled.
        return ('first poll each command session you left running that will finish by itself, until it exits: the '
                'hold counts it as busy until you do. Leave servers, watchers and other commands that do not finish '
                f'running, and do not wait for them. Then run {command}. Codex hands back a session id while the '
                'wait is still running: poll that session until the wait reports released or still held, within '
                'ten minutes. To poll, call `write_stdin` with the session id, no input and a long '
                '`yield_time_ms` (up to 300000), in an exec cell whose own `yield_time_ms` is a little longer.')
    return f'run {command}.'


def refusal(harness: str, request_id: str, expires_at_ms: int) -> str:
    return (f'A quiet-host hold ({request_id}) is active on this host until {_expiry(expires_at_ms)}. '
            'This call was not run. Do not retry it or start other work.\n'
            'Let commands and child agents that are already running finish; do not stop them.\n'
            f'Then wait for release: {_wait_instruction(harness, request_id)}\n'
            'When the wait reports released, check whether your next action is still wanted and still '
            'authorized, then continue it. If it reports still held, run the same wait again. Other gates '
            '(turn or spend pauses, task halts, approvals) still apply after release.')


def notice(harness: str, request_ids: list[str], expires_at_ms: int) -> str:
    ids = ', '.join(request_ids)
    return (f'A quiet-host hold ({ids}) is active on this host until {_expiry(expires_at_ms)}. '
            'Tool calls that start work will be refused; do not start new work. '
            'Let commands and child agents that are already running finish; do not stop them. '
            f'Then wait for release: {_wait_instruction(harness, request_ids[0])}')


def stop_reason(harness: str, request_id: str, expires_at_ms: int) -> str:
    return (f'A quiet-host hold ({request_id}) is still active on this host until {_expiry(expires_at_ms)}, '
            'and this session was refused under it without waiting. Do not start other work. '
            f'Wait for release: {_wait_instruction(harness, request_id)}')


# Strong holds (shared-subsystem, save-for-shutdown): plan Task 3.

FENCE_UNREADABLE = ('HQ cannot read its strong-hold fence state on this host, so every write is refused until '
                    'the local user repairs it. This call was not run. Only hold commands (hq quiesce status, '
                    'hq quiesce verify, relay broadcast ...) may run; do not retry other work.')


def _tokens(fences) -> str:
    return ' '.join(f'hold:{f.id}' for f in fences)


def _held(fence, reason: str | None) -> str:
    why = reason if reason is not None else 'no reason recorded on this host'
    return f'A strong hold ({fence.purpose}, scope {fence.scope}, request {fence.id}) is active on this host: {why}.'


def strong_refusal(harness: str, fences, reasons: dict, sealed: bool, verdict_reason: str | None) -> str:
    """The refusal for a covered write under every strong hold in `fences`."""
    head = ' '.join(_held(f, reasons.get(f.id)) for f in fences)
    detail = f' ({verdict_reason})' if verdict_reason else ''
    if sealed:
        return (f'{head} This call was not run{detail}. Your work under this hold is parked and verified: '
                'end your turn now. Releasing the hold does not resume any task.')
    receive = '; '.join(f'`relay broadcast read {f.id}`, `relay broadcast received {f.id} --revision '
                        f'{f.revision or 1}`, then `relay broadcast accept {f.id} --revision {f.revision or 1} '
                        '--receipt-id <the receipt operation id>`' for f in fences)
    verify = ', '.join(f'`hq quiesce verify {f.id}`' for f in fences)
    return (f'{head} This call was not run{detail}. Save your work and park, in this order:\n'
            f'1. Read and receive each request, then decide (or decline with --reason): {receive}.\n'
            f'2. Run {verify}; it lists the claims you must park.\n'
            f"3. Park each listed claim: `tasks park <task> '<actionable next step> {_tokens(fences)}'`, "
            'with one hold token for every strong hold here.\n'
            f'4. Run {verify} again.\n'
            '5. End your turn.\n'
            'Releasing the hold does not resume any task; parked tasks stay parked.')


def strong_notice(harness: str, fences) -> str:
    ids = ', '.join(f.id for f in fences)
    return (f'A strong hold ({ids}) is active on this host. Every write except saving and parking your own '
            f'work will be refused. Receive it with `relay broadcast read {fences[0].id}` and the steps the '
            f"refusal gives, then park each of your claims with `tasks park <task> '<next step> "
            f"{_tokens(fences)}'` and end your turn. Releasing the hold does not resume any task.")


def strong_stop_reason(harness: str, fence) -> str:
    return (f'A strong hold ({fence.id}) is still active on this host and this session\'s work is not parked. '
            f'Do not start other work: receive and accept the request, run `hq quiesce verify {fence.id}`, park '
            f'each listed claim with hold:{fence.id} in its next step, run the verify again, then end your turn.')


def quiet_under_strong(quiet_refusal: str, fences) -> str:
    """A quiet-host refusal of a closeout read, note or attachment (plan ruling 19)."""
    return (f'{quiet_refusal}\nA strong hold is also active here: save your actionable next step in the park '
            f"instead (`tasks park <task> '<next step> {_tokens(fences)}'`), which this quiet hold admits.")
