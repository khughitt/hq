"""`hq quiesce` over a fake `relay` that records its argv and prints canned replies."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hq_cli import cli, quiesce
from quiet_host import store

TOOLS = Path(__file__).resolve().parent
HQ = TOOLS / "hq"
GUIDANCE = "never resets turn or spend pauses, task halts, approval gates or another hold"
NOW = 1_800_000_000_000
ID = "73fc91e0-2c05-45a5-a048-1768fb18099b"
PROCESS = {"pid": 4242, "start": "123456", "boot": "b-1"}

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_RELAY_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\n")
replies = json.load(open(os.environ["FAKE_RELAY_REPLIES"]))
key = "list" if argv[0] == "list" else argv[1] + (" --verified" if "--verified" in argv else "")
reply = replies.get(key, {"stdout": {}, "rc": 0})
if reply.get("stderr"):
    sys.stderr.write(reply["stderr"])
sys.stdout.write(json.dumps(reply["stdout"]) + "\n")
sys.exit(reply["rc"])
'''


@pytest.fixture
def relay(tmp_path):
    (tmp_path / "home").mkdir()
    fake = tmp_path / "relay"
    fake.write_text(FAKE)
    fake.chmod(0o755)

    class Relay:
        log = tmp_path / "relay.log"
        replies = tmp_path / "replies.json"
        env = {"PATH": os.defpath, "HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"),
               "HQ_RELAY": str(fake), "FAKE_RELAY_LOG": str(tmp_path / "relay.log"),
               "FAKE_RELAY_REPLIES": str(tmp_path / "replies.json")}

        def reply(self, **verbs):
            self.replies.write_text(json.dumps(verbs))

        def calls(self):
            if not self.log.exists():
                return []
            return [json.loads(line) for line in self.log.read_text().splitlines()]

    r = Relay()
    r.reply()
    return r


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(quiesce, "now_ms", lambda: NOW)


def run(relay, *argv):
    args = cli.parser().parse_args(["quiesce", *argv])
    return quiesce.run(args, relay.env)


def request_args(*extra):
    return ("request", "--id", ID, "--purpose", "quiet-host", "--scope", "host", "--reason", "benchmark",
            "--deadline", "10m", "--expires", "30m", *extra)


def test_help_needs_no_service(tmp_path):
    env = {"PATH": os.defpath, "HOME": str(tmp_path), "COLUMNS": "100"}
    for verb in ((), ("request",), ("status",), ("verify",), ("wait",), ("release",), ("extend",)):
        out = subprocess.run([sys.executable, str(HQ), "quiesce", *verb, "--help"], env=env,
                             capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        assert GUIDANCE in out.stdout, verb


def test_pause_unchanged(tmp_path):
    env = {"PATH": os.defpath, "HOME": str(tmp_path), "COLUMNS": "100"}
    out = subprocess.run([sys.executable, str(HQ), "pause", "--help"], env=env, capture_output=True, text=True)
    assert out.stdout == (TOOLS / "fixtures/quiet-host/pause-help.txt").read_text()


def test_request_maps_to_open(relay, capsys):
    relay.reply(open={"stdout": {"id": ID, "revision": 1, "expiresAt": NOW + 1_800_000, "snapshot": "g:1"}, "rc": 0})
    assert run(relay, *request_args()) == 0
    assert relay.calls() == [["quiet-host", "open", ID, "--deadline", str(NOW + 600_000),
                              "--expires-at", str(NOW + 1_800_000)]]
    out = capsys.readouterr().out
    assert f"request {ID} queued (revision 1); not yet acquired" in out
    assert "acquired" not in out.replace("not yet acquired", "")
    assert store.read_reason(relay.env, ID) == "benchmark"


def test_request_iso_times(relay):
    relay.reply(open={"stdout": {"id": ID, "revision": 1, "expiresAt": NOW + 7_200_000, "snapshot": None}, "rc": 0})
    args = list(request_args())
    args[args.index("10m")] = "2027-01-15T08:10:00+00:00"
    args[args.index("30m")] = "2027-01-15T11:00:00+02:00"
    assert run(relay, *args) == 0
    call = relay.calls()[0]
    assert call[call.index("--deadline") + 1] == str(NOW + 600_000)
    assert call[call.index("--expires-at") + 1] == str(NOW + 600_000 + 50 * 60_000)


@pytest.mark.parametrize("change", [
    ("--purpose", "shared-subsystem"), ("--purpose", "save-for-shutdown"), ("--scope", "cwd"),
    ("--deadline", "2026-01-01T00:00:00+00:00"), ("--deadline", "0s"),
    ("--expires", "10m"), ("--expires", "5m"), ("--expires", "2027-01-15T10:00:00"),
    ("--deadline", "soon"), ("--reason", ""), ("--reason", "a\x07b"), ("--reason", "x" * 257),
])
def test_request_usage_errors(relay, change, capsys):
    args = list(request_args())
    args[args.index(change[0]) + 1] = change[1]
    assert run(relay, *args) == 2
    assert relay.calls() == []
    assert "hq quiesce:" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [
    ("--exempt", "codex:T"), ("--exempt-reason", "r"), ("--exempt-releaser",),
    ("--exempt-reason", "r", "--exempt-releaser"),
])
def test_request_exemption_usage_errors(relay, extra):
    assert run(relay, *request_args(*extra)) == 2
    assert relay.calls() == []


def test_strong_purpose_refuses_an_expiry(relay, capsys):
    args = list(request_args())
    args[args.index("quiet-host")] = "shared-subsystem"
    assert run(relay, *args) == 2
    assert "a strong hold has no expiry" in capsys.readouterr().err
    assert relay.calls() == []


def test_request_exemption_file(relay, tmp_path):
    listing = {"snapshot": {"agents": {"codex:T": {"id": "codex:T", "process": PROCESS}}}, "liveness": {}}
    seen = tmp_path / "exemption-copy.json"
    relay.reply(list={"stdout": listing, "rc": 0},
                open={"stdout": {"id": ID, "revision": 1, "expiresAt": NOW + 1_800_000, "snapshot": "g:1"}, "rc": 0})
    original = quiesce.call_relay

    def spy(env, argv):
        if argv[1:2] == ["open"]:
            seen.write_text(Path(argv[argv.index("--exemption") + 1]).read_text())
        return original(env, argv)

    quiesce.call_relay = spy
    try:
        assert run(relay, *request_args("--exempt", "codex:T", "--exempt-reason", "r", "--exempt-releaser")) == 0
    finally:
        quiesce.call_relay = original
    calls = relay.calls()
    assert calls[0] == ["list", "--json"]
    assert calls[1][:2] == ["quiet-host", "open"] and "--exemption" in calls[1]
    assert json.loads(seen.read_text()) == {"member": {"agentId": "codex:T", "process": PROCESS},
                                            "reason": "r", "releaser": True}
    assert not Path(calls[1][calls[1].index("--exemption") + 1]).exists()


def test_request_exempt_agent_absent(relay, capsys):
    relay.reply(list={"stdout": {"snapshot": {"agents": {}}, "liveness": {}}, "rc": 0})
    assert run(relay, *request_args("--exempt", "codex:T", "--exempt-reason", "r")) == 1
    assert "codex:T" in capsys.readouterr().err
    assert [c[0] for c in relay.calls()] == ["list"]


def test_request_relay_refusal_exits_1(relay, capsys):
    relay.reply(open={"stdout": {}, "rc": 1, "stderr": "relay: FORBIDDEN: no\n"})
    assert run(relay, *request_args()) == 1
    assert "FORBIDDEN" in capsys.readouterr().err


def test_request_reason_bound_evicts_oldest(relay):
    old = [f"00000000-0000-4000-8000-{i:012d}" for i in range(store.REASON_LIMIT)]
    for i, rid in enumerate(old):
        store.save_reason(relay.env, rid, "r")
        path = os.path.join(store.quiesce_dir(relay.env), "requests", f"{rid}.json")
        os.utime(path, (1_000_000 + i, 1_000_000 + i))
    relay.reply(open={"stdout": {"id": ID, "revision": 1, "expiresAt": NOW + 1_800_000, "snapshot": "g:1"}, "rc": 0})
    assert run(relay, *request_args()) == 0
    assert store.read_reason(relay.env, ID) == "benchmark"
    assert store.read_reason(relay.env, old[0]) is None
    assert store.read_reason(relay.env, old[1]) == "r"
    held = os.listdir(os.path.join(store.quiesce_dir(relay.env), "requests"))
    assert len(held) == store.REASON_LIMIT


@pytest.mark.parametrize("outcome,code,line", [
    ({"outcome": "released", "close": {"revision": 3}, "expiresAt": NOW}, 0, "released at revision 3"),
    ({"outcome": "still held", "close": None, "expiresAt": NOW + 60_000}, 3,
     f"still held until 2027-01-15T08:01:00Z: run hq quiesce wait {ID} again"),
    ({"outcome": "cancelled", "close": None, "expiresAt": NOW}, 4, "cancelled"),
    ({"outcome": "service unavailable at last known expiry", "expiresAt": NOW}, 5,
     "service unavailable at last known expiry 2027-01-15T08:00:00Z"),
    ({"outcome": "service unavailable", "expiresAt": None}, 1, "service unavailable"),
])
def test_wait_exit_codes(relay, capsys, outcome, code, line):
    rc = 1 if outcome["outcome"].startswith("service") else 0
    relay.reply(wait={"stdout": {"id": ID, **outcome}, "rc": rc})
    assert run(relay, "wait", ID) == code
    assert relay.calls() == [["quiet-host", "wait", ID, "--slice-ms", "590000"]]
    assert capsys.readouterr().out.strip() == line


def test_wait_slice_and_attachment(relay):
    relay.reply(wait={"stdout": {"id": ID, "outcome": "cancelled", "expiresAt": NOW}, "rc": 0})
    att = "11111111-2222-4333-8444-555555555555"
    run(relay, "wait", ID, "--slice", "30", "--attachment-id", att)
    assert relay.calls() == [["quiet-host", "wait", ID, "--slice-ms", "30000", "--attachment-id", att]]


@pytest.mark.parametrize("value", ["0", "601"])
def test_wait_slice_bounds(relay, value):
    assert run(relay, "wait", ID, "--slice", value) == 2
    assert relay.calls() == []


def test_wait_relay_error(relay, capsys):
    relay.reply(wait={"stdout": {}, "rc": 1, "stderr": "relay: FORBIDDEN: wait requires a bound member\n"})
    assert run(relay, "wait", ID) == 1
    assert "FORBIDDEN" in capsys.readouterr().err


def aggregate(**over):
    view = {
        "id": ID, "revision": 1, "expiresAt": NOW + 1_800_000, "close": None, "verdict": "not quiet",
        "verdictSince": NOW, "snapshot": "g:1", "issuer": {"kind": "local-user"}, "exemption": None,
        "exemptLive": None, "deadline": NOW + 600_000, "assumption": "Coverage matches by harness name, assuming X.",
        "deadlineMissed": False, "coverage": [
            {"harness": "claude-code", "version": "2.1", "mode": "interactive", "configuration": "c",
             "covered": True, "gaps": []},
            {"harness": "codex", "version": "unqualified", "mode": "unqualified", "configuration": "none",
             "covered": False, "gaps": ["exec runs without hooks"]}],
        "gaps": [], "inventoryUnavailable": False, "overflow": False,
        "rows": [
            {"agentId": "claude-code:s1", "process": PROCESS, "live": "alive", "root": None, "waits": [],
             "state": "busy", "reason": "pytest", "release": None, "withheld": None,
             "observation": {"fenced": True, "load": "busy", "stopped": True}},
            {"agentId": "codex:t2", "process": PROCESS, "live": "gone", "root": None, "waits": [],
             "state": "gone", "reason": "confirmed process death", "release": None, "withheld": None,
             "observation": None}],
        "release": None}
    view.update(over)
    return view


def test_status_renders_rows_and_assumption(relay, capsys):
    store.save_reason(relay.env, ID, "benchmark run")
    relay.reply(status={"stdout": aggregate(), "rc": 0})
    assert run(relay, "status", ID) == 0
    assert relay.calls() == [["quiet-host", "status", ID]]
    out = capsys.readouterr().out
    assert "benchmark run" in out
    assert "verdict: not quiet" in out
    assert "Coverage matches by harness name, assuming X." in out
    assert "claude-code:s1" in out and "busy" in out and "pytest" in out
    assert "codex:t2" in out and "gone" in out
    assert "exec runs without hooks" in out and "uncovered" in out


def test_status_renders_launches(relay, capsys):
    launch = {"id": "2b4c7f0e-8a1d-4c55-9e3a-6f1b2d3c4e5f", "label": "band attempt worker 1", "enteredAt": NOW,
              "live": "alive", "state": "busy", "reason": "admitted launch running"}
    relay.reply(status={"stdout": aggregate(launches=[launch]), "rc": 0})
    assert run(relay, "status", ID) == 0
    out = capsys.readouterr().out
    assert "launches:\n  band attempt worker 1 (2b4c7f0e-8a1d-4c55-9e3a-6f1b2d3c4e5f): busy (admitted launch running); " \
           f"live alive, entered {quiesce.iso(NOW)}\n" in out


@pytest.mark.parametrize("launches", [[], None])
def test_status_without_launches_renders_none(relay, capsys, launches):
    # None stands for a Relay older than launch admission, whose views have no launches field.
    view = aggregate() if launches is None else aggregate(launches=launches)
    relay.reply(status={"stdout": view, "rc": 0})
    assert run(relay, "status", ID) == 0
    assert "launches:\n  (none)\n" in capsys.readouterr().out


def test_recipient_view_has_no_launches_block(relay, capsys):
    row = aggregate()["rows"][0]
    relay.reply(status={"stdout": {"id": ID, "revision": 1, "expiresAt": NOW + 60_000, "close": None, "row": row},
                        "rc": 0})
    assert run(relay, "status", ID) == 0
    assert "launches:" not in capsys.readouterr().out


def test_status_release_progress(relay, capsys):
    view = aggregate(close={"at": NOW, "revision": 2}, verdict="released",
                     release={"requested": True, "allDischarged": False, "allContinued": False})
    relay.reply(status={"stdout": view, "rc": 0})
    run(relay, "status", ID)
    out = capsys.readouterr().out
    assert "all discharged: no" in out and "all continued: no" in out


def test_status_renders_recipient_view(relay, capsys):
    row = aggregate()["rows"][0]
    relay.reply(status={"stdout": {"id": ID, "revision": 1, "expiresAt": NOW + 60_000, "close": None, "row": row},
                        "rc": 0})
    assert run(relay, "status", ID) == 0
    out = capsys.readouterr().out
    assert "claude-code:s1" in out
    assert "verdict" not in out


def test_verify_uses_verified_read(relay):
    relay.reply(**{"status --verified": {"stdout": aggregate(), "rc": 0}})
    assert run(relay, "verify", ID) == 0
    assert relay.calls() == [["quiet-host", "status", ID, "--verified"]]


def test_status_json(relay, capsys):
    relay.reply(status={"stdout": aggregate(), "rc": 0})
    run(relay, "status", ID, "--json")
    assert json.loads(capsys.readouterr().out)["verdict"] == "not quiet"


def test_release_prints_operation_id_and_unverified(relay, capsys):
    relay.reply(**{"status --verified": {"stdout": aggregate(), "rc": 0},
                   "close": {"stdout": {"id": ID, "close": {"at": NOW, "revision": 2}}, "rc": 0}})
    assert run(relay, "release", ID) == 0
    out = capsys.readouterr().out
    first = out.splitlines()[0]
    op = first.split()[-1]
    assert first.startswith("operation id")
    close = relay.calls()[-1]
    assert close == ["quiet-host", "close", ID, "--operation-id", op]
    assert (f"release requested at revision 2; discharge and continuation not yet verified "
            f"(run hq quiesce verify {ID})") in out


def test_release_verifies_before_close(relay):
    relay.reply(**{"status --verified": {"stdout": aggregate(), "rc": 0},
                   "close": {"stdout": {"id": ID, "close": {"at": NOW, "revision": 2}}, "rc": 0}})
    op = "11111111-2222-4333-8444-555555555555"
    run(relay, "release", ID, "--operation-id", op)
    assert relay.calls() == [["quiet-host", "status", ID, "--verified"],
                             ["quiet-host", "close", ID, "--operation-id", op]]


def test_release_closes_when_verified_read_fails(relay, capsys):
    relay.reply(**{"status --verified": {"stdout": {}, "rc": 1, "stderr": "relay: SERVE_UNAVAILABLE: x\n"},
                   "close": {"stdout": {"id": ID, "close": {"at": NOW, "revision": 2}}, "rc": 0}})
    assert run(relay, "release", ID) == 0
    assert "pre-release verified read failed: refusals may be unrecorded as stopped" in capsys.readouterr().err
    assert relay.calls()[-1][:3] == ["quiet-host", "close", ID]


def test_release_close_failure_exits_1(relay):
    relay.reply(**{"status --verified": {"stdout": aggregate(), "rc": 0},
                   "close": {"stdout": {}, "rc": 1, "stderr": "relay: FORBIDDEN: no\n"}})
    assert run(relay, "release", ID) == 1


def test_extend_argv(relay, capsys):
    relay.reply(extend={"stdout": {"id": ID, "revision": 3, "expiresAt": NOW + 3_600_000}, "rc": 0})
    assert run(relay, "extend", ID, "--revision", "2", "--expires", "1h") == 0
    out = capsys.readouterr().out
    op = out.splitlines()[0].split()[-1]
    assert relay.calls() == [["quiet-host", "extend", ID, "--revision", "2", "--expires-at", str(NOW + 3_600_000),
                              "--operation-id", op]]
    assert "revision 3" in out


@pytest.mark.parametrize("verb", ["release", "extend"])
def test_json_stdout_is_one_document(relay, capsys, verb):
    relay.reply(**{"status --verified": {"stdout": aggregate(), "rc": 0},
                   "close": {"stdout": {"id": ID, "close": {"at": NOW, "revision": 2}}, "rc": 0},
                   "extend": {"stdout": {"id": ID, "revision": 3, "expiresAt": NOW + 3_600_000}, "rc": 0}})
    extra = ["--revision", "2", "--expires", "1h"] if verb == "extend" else []
    assert run(relay, verb, ID, *extra, "--json") == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["id"] == ID
    assert "operation id" in captured.err


def test_extend_past_expiry_is_usage(relay):
    assert run(relay, "extend", ID, "--revision", "2", "--expires", "2026-01-01T00:00:00+00:00") == 2
    assert relay.calls() == []


def test_hq_main_dispatches_quiesce(relay):
    relay.reply(status={"stdout": aggregate(), "rc": 0})
    out = subprocess.run([sys.executable, str(HQ), "quiesce", "status", ID], env=relay.env,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "claude-code:s1" in out.stdout
