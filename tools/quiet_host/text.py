"""The refusal and notice copy a held session reads (the procedure until Lore teaches it)."""
import time

__all__ = ['notice', 'refusal', 'stop_reason']


def _expiry(ms: int) -> str:
    seconds = ms / 1000
    return f"{time.strftime('%H:%M', time.localtime(seconds))} ({time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))})"


def _wait_instruction(harness: str, request_id: str) -> str:
    command = f'`hq quiesce wait {request_id}`'
    if harness == 'claude-code':
        return (f"run {command} with the Bash tool's run_in_background set and a 600000 ms timeout; "
                "you may end your turn while it runs, and its completion resumes you.")
    if harness == 'codex':
        return f'run {command} in the foreground; it returns within ten minutes.'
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
