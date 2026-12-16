"""Control-call classification under a quiet-host hold, and the refusal copy."""
import time

import pytest

from quiet_host import control, text

U = "73fc91e0-2c05-45a5-a048-1768fb18099b"
V = "11111111-2222-4333-8444-555555555555"
EXPIRY = 1_800_000_000_000   # 2027-01-15T08:00:00Z


def bash(command):
    return ("claude-code", "Bash", {"command": command})


def kind(command, harness="claude-code"):
    return control.classify(harness, "Bash", {"command": command}).kind


HOLD_FORMS = [
    f"hq quiesce wait {U}", f"hq quiesce wait {U} --slice 30 --attachment-id {V}", f"hq quiesce status {U}",
    f"hq quiesce verify {U} --json", f"hq quiesce verify {U} --operation-id {V}", f"hq quiesce release {U} --operation-id {V}",
    f"hq quiesce extend {U} --revision 2 --expires 1h", f"relay quiet-host wait {U} --slice-ms 590000",
    f"relay quiet-host status {U} --verified", f"relay quiet-host received {U}", f"relay quiet-host check {U}",
    f"relay quiet-host close {U} --operation-id {V}", f"relay quiet-host extend {U} --revision 2 --expires-at 9",
    f"relay quiet-host watch {U}",
]


@pytest.mark.parametrize("command", HOLD_FORMS)
def test_hold_forms_any_uuid(command):
    call = control.classify("claude-code", "Bash", {"command": command})
    assert call.kind == "hold"
    assert call.request_id == U
    assert control.hold_command(command.split()) == (call.verb, U)


def test_hold_form_on_codex_bash():
    assert kind(f"hq quiesce wait {U}", harness="codex") == "hold"


def test_wait_needs_obligation_under_hold():
    for command in (f"hq quiesce wait {U}", f"relay quiet-host received {U}", f"relay quiet-host check {U}"):
        call = control.classify(*bash(command))
        assert control.admitted_under_hold(call, frozenset({U}))
        assert not control.admitted_under_hold(call, frozenset({V}))


def test_release_any_uuid_under_hold():
    for command in (f"hq quiesce release {U}", f"hq quiesce status {U}", f"relay quiet-host close {U}",
                    f"hq quiesce extend {U} --revision 1 --expires 1h", f"relay quiet-host watch {U}"):
        call = control.classify(*bash(command))
        assert control.admitted_under_hold(call, frozenset({V})), command


@pytest.mark.parametrize("command", [
    f"cd x; hq quiesce wait {U}", f"hq quiesce wait {U} && make", f"/usr/bin/hq quiesce wait {U}",
    "hq quiesce wait $(cat f)", f"hq quiesce wait {U} > log", f"hq quiesce wait {U} --bogus",
    f"bash -c 'hq quiesce wait {U}'", f"hq quiesce wait {U} | tee x", f"hq quiesce wait {U}\nmake",
    f"hq quiesce wait `echo {U}`", f"hq quiesce wait {U} &", "hq quiesce wait not-a-uuid",
    f"hq quiesce wait {U.upper()}", f"hq quiesce wait {U} {V}", f"hq quiesce request {U}",
    f"hq quiesce wait {U} --slice", f"relay quiet-host lookup {U}", f"relay quiet-host open {U}",
    f"hq quiesce wait {U} --verified", f"relay quiet-host wait {U} --slice 30", f"HQ_X=1 hq quiesce wait {U}",
    f"hq quiesce wait '{U}", "",
])
def test_control_rejects_compound_forms(command):
    call = control.classify(*bash(command))
    assert call.kind == "competing"
    assert not control.admitted_under_hold(call, frozenset({U}))


def test_probed_control_tools():
    for harness, tool in (("codex", "collaborationwait_agent"), ("codex", "clocksleep"),
                          ("claude-code", "TaskOutput")):
        call = control.classify(harness, tool, {})
        assert call.kind == "control"
        assert control.admitted_under_hold(call, frozenset({U}))
    assert control.classify("claude-code", "clocksleep", {}).kind == "competing"


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "WebFetch", "mcp__server__tool", "Agent", "Write"])
def test_reads_are_competing(tool):
    call = control.classify("claude-code", tool, {"file_path": "/x"})
    assert call.kind == "competing"
    assert not control.admitted_under_hold(call, frozenset({U}))


def test_unknown_tool_is_competing():
    assert control.classify("codex", "brand_new_tool", {"x": 1}).kind == "competing"
    assert control.classify("pi", "Bash", {"command": f"hq quiesce wait {U}"}).kind == "competing"
    assert control.classify("claude-code", "Bash", {"command": 7}).kind == "competing"
    assert control.classify("claude-code", "Bash", {}).kind == "competing"


def test_hold_command_on_process_argv():
    assert control.hold_command(["hq", "quiesce", "wait", U, "--slice", "590"]) == ("wait", U)
    assert control.hold_command(["relay", "quiet-host", "wait", U, "--slice-ms", "590000"]) == ("wait", U)
    assert control.hold_command(["hq", "quiesce", "request", "--id", U]) is None
    assert control.hold_command(["python3", "tools/hq", "quiesce", "wait", U]) is None
    assert control.hold_command([]) is None


@pytest.fixture
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


GOLDEN_HEAD = (f"A quiet-host hold ({U}) is active on this host until 08:00 (2027-01-15T08:00:00Z). "
               "This call was not run. Do not retry it or start other work.\n"
               "Let commands and child agents that are already running finish; do not stop them.\n"
               "Then wait for release: ")
GOLDEN_TAIL = ("\nWhen the wait reports released, check whether your next action is still wanted and still "
               "authorized, then continue it. If it reports still held, run the same wait again. Other gates "
               "(turn or spend pauses, task halts, approvals) still apply after release.")


# Codex hands back a session id after 10 s by default, and reports a command's end to hooks only
# when that session is polled (relay-b65f84, codex 0.178.0).
CODEX_WAIT = ("first poll each command session you left running that will finish by itself, until it exits: the "
              "hold counts it as busy until you do. Leave servers, watchers and other commands that do not finish "
              f"running, and do not wait for them. Then run `hq quiesce wait {U}`. Codex hands back a session id "
              "while the wait is still running: poll that session until the wait reports released or still held, "
              "within ten minutes. To poll, call `write_stdin` with the session id, no input and a long "
              "`yield_time_ms` (up to 300000), in an exec cell whose own `yield_time_ms` is a little longer.")


@pytest.mark.parametrize("harness,instruction", [
    ("claude-code", f"run `hq quiesce wait {U}` with the Bash tool's run_in_background set and a 600000 ms "
                    "timeout; you may end your turn while it runs, and its completion resumes you."),
    ("codex", CODEX_WAIT),
    ("pi", f"run `hq quiesce wait {U}`."),
])
def test_refusal_text_exact(utc, harness, instruction):
    assert text.refusal(harness, U, EXPIRY) == GOLDEN_HEAD + instruction + GOLDEN_TAIL


def test_notice_names_requests_and_wait(utc):
    notice = text.notice("codex", [U, V], EXPIRY)
    assert U in notice and V in notice and "2027-01-15T08:00:00Z" in notice
    assert f"hq quiesce wait {U}" in notice
    assert "will be refused" in notice


def test_every_codex_copy_asks_for_both_polls(utc):
    assert text.notice("codex", [U, V], EXPIRY).endswith(CODEX_WAIT)
    assert text.stop_reason("codex", U, EXPIRY).endswith(CODEX_WAIT)


BROADCAST_FORMS = [
    "relay broadcast lookup", f"relay broadcast read {U}", f"relay broadcast status {U}",
    f"relay broadcast received {U} --revision 1 --operation-id {V}",
    f"relay broadcast accept {U} --revision 1 --operation-id {V} --receipt-id {V}",
    f"relay broadcast decline {U} --revision 1 --operation-id {V} --receipt-id {V} --reason busy",
    f"relay broadcast check {U} --revision 1 --operation-id {V}", f"relay broadcast close {U} --revision 1",
]


@pytest.mark.parametrize("command", BROADCAST_FORMS)
def test_relay_broadcast_forms(command):
    call = control.classify("claude-code", "Bash", {"command": command})
    assert call.kind == "hold"
    assert call.request_id == (None if command.endswith("lookup") else U)


@pytest.mark.parametrize("command", [
    f"relay broadcast lookup {U}", f"relay broadcast read {U} --json", f"relay broadcast open {U} --file x",
    f"relay broadcast check {U} --recipient f", f"relay broadcast accept {U} --reason r",
    f"relay broadcast enter {U}", "relay broadcast read",
])
def test_relay_broadcast_other_forms_compete(command):
    assert kind(command) == "competing"
