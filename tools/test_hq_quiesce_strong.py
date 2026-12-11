"""`hq quiesce` for strong holds over a fake `relay` that records argv and the fence
directory at call time (plan Tasks 1, 4 and 6)."""
import json
import os

import pytest

from hq_cli import cli, quiesce, quiesce_strong
from quiet_host import fence
from quiet_host.testing import strong_paths

NOW = 1_800_000_000_000
ID = "73fc91e0-2c05-45a5-a048-1768fb18099b"
HANDLE = {"platform": "linux", "host": "h", "bootId": "b", "pid": 4242, "start": "123456"}

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
fences = os.environ["FAKE_FENCES"]
seen = {}
if os.path.isdir(fences):
    for name in sorted(os.listdir(fences)):
        if name.endswith(".json"):
            seen[name] = json.load(open(os.path.join(fences, name)))["state"]
entry = {"argv": argv, "fences": seen}
if "--file" in argv:
    entry["file"] = json.load(open(argv[argv.index("--file") + 1]))
if "--recipient" in argv:
    entry["recipient"] = json.load(open(argv[argv.index("--recipient") + 1]))
with open(os.environ["FAKE_RELAY_LOG"], "a") as log:
    log.write(json.dumps(entry) + "\n")
key = argv[0] if argv[0] in ("whoami", "list") else " ".join(argv[:2])
replies = json.load(open(os.environ["FAKE_RELAY_REPLIES"]))
reply = replies.get(key, {"stdout": {}, "rc": 0})
if isinstance(reply, list):
    counts_path = os.environ["FAKE_RELAY_LOG"] + ".counts"
    counts = json.load(open(counts_path)) if os.path.exists(counts_path) else {}
    n = counts.get(key, 0)
    counts[key] = n + 1
    json.dump(counts, open(counts_path, "w"))
    reply = reply[min(n, len(reply) - 1)]
if reply.get("stderr"):
    sys.stderr.write(reply["stderr"])
if reply.get("stdout") is not None:
    sys.stdout.write(json.dumps(reply["stdout"]) + "\n")
sys.exit(reply.get("rc", 0))
'''

OUTSIDE = {"stdout": {"schema": 1, "status": "outside"}, "rc": 0}
NOT_FOUND = {"stdout": None, "stderr": "relay: NOT_FOUND: no such broadcast\n", "rc": 1}
OPENED = {"stdout": {"id": ID, "revision": 1, "deadline": NOW + 600_000, "snapshot": "g:1"}, "rc": 0}


@pytest.fixture
def relay(tmp_path):
    (tmp_path / "home").mkdir()
    fake = tmp_path / "relay"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    env = {"PATH": os.defpath, "HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"),
           "HQ_RELAY": str(fake), "FAKE_RELAY_LOG": str(tmp_path / "relay.log"),
           "FAKE_RELAY_REPLIES": str(tmp_path / "replies.json")}
    env["FAKE_FENCES"] = fence.fences_dir(env)

    class Relay:
        log = tmp_path / "relay.log"
        replies = tmp_path / "replies.json"
        paths = strong_paths(str(tmp_path / "qualification"))

        def reply(self, **verbs):
            self.replies.write_text(json.dumps({k.replace("_", " "): v for k, v in verbs.items()}))
            counts = tmp_path / "relay.log.counts"
            if counts.exists():
                counts.unlink()

        def calls(self):
            if not self.log.exists():
                return []
            return [json.loads(line) for line in self.log.read_text().splitlines()]

        def verbs(self):
            return [" ".join(c["argv"][:2]) if c["argv"][0] == "broadcast" else c["argv"][0] for c in self.calls()]

    r = Relay()
    r.env = env
    r.reply(whoami=OUTSIDE, broadcast_status=NOT_FOUND, broadcast_open=OPENED)
    return r


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(quiesce, "now_ms", lambda: NOW)


def run(relay, *argv):
    args = cli.parser().parse_args(["quiesce", *argv])
    return quiesce.run(args, relay.env, relay.paths)


def strong_args(*extra, purpose="shared-subsystem"):
    return ("request", "--id", ID, "--purpose", purpose, "--scope", "records", "--reason", "migrate records",
            "--deadline", "10m", *extra)


def no_fence(relay):
    return fence.read(relay.env, ID) is None


def test_request_installs_fence_before_open(relay, capsys):
    assert run(relay, *strong_args("--external-gap", "europa writes records")) == 0
    opened = [c for c in relay.calls() if c["argv"][:2] == ["broadcast", "open"]]
    assert len(opened) == 1 and opened[0]["fences"] == {f"{ID}.json": "pending"}
    assert opened[0]["file"] == {"purpose": "shared-subsystem", "deadline": NOW + 600_000, "scope": "records",
                                 "exemption": None, "externalGaps": ["europa writes records"]}
    record = fence.read(relay.env, ID)
    assert record.state == "active" and record.revision == 1 and record.attemptAt == NOW
    assert f"request {ID} open (revision 1); fence installed; not yet held" in capsys.readouterr().out
    assert relay.verbs() == ["whoami", "broadcast status", "broadcast open"]


def test_request_refuses_expires_and_shutdown_exemption(relay):
    assert run(relay, *strong_args("--expires", "30m")) == 2
    assert run(relay, *strong_args("--exempt", "claude-code:x", "--exempt-reason", "r",
                                   purpose="save-for-shutdown")) == 2
    assert run(relay, *strong_args(*sum((("--external-gap", f"g{n}") for n in range(5)), ()))) == 2
    assert run(relay, "request", "--id", ID, "--purpose", "shared-subsystem", "--scope", "", "--reason", "r",
               "--deadline", "10m") == 2
    assert no_fence(relay) and relay.calls() == []


def test_request_refuses_exempt_releaser(relay, capsys):
    assert run(relay, *strong_args("--exempt", "claude-code:x", "--exempt-reason", "r", "--exempt-releaser")) == 2
    assert "Relay admits no delegated releaser" in capsys.readouterr().err
    assert no_fence(relay) and relay.calls() == []


def test_request_sync_failure_prevents_open(relay, monkeypatch):
    def broken(fd):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(os, "fsync", broken)
    assert run(relay, *strong_args()) == 1
    assert "broadcast open" not in relay.verbs()


def test_request_busy_when_another_holds_the_id_lock(relay, capsys):
    with fence.locked(relay.env, ID):
        assert run(relay, *strong_args()) == 1
    assert f"another hq quiesce command is working on {ID}; retry" in capsys.readouterr().err
    assert no_fence(relay) and "broadcast open" not in relay.verbs()


def test_request_inside_agent_session_writes_nothing(relay, capsys):
    relay.reply(whoami={"stdout": {"schema": 1, "status": "resolved", "agent": {"id": "claude-code:s"}}, "rc": 0})
    assert run(relay, *strong_args()) == 1
    assert "strong holds are issued by the local user outside an agent session" in capsys.readouterr().err
    assert no_fence(relay) and relay.verbs() == ["whoami"]


def test_request_when_whoami_cannot_answer_writes_nothing(relay, capsys):
    relay.reply(whoami={"stdout": None, "stderr": "relay: SERVE_UNAVAILABLE: x\n", "rc": 1})
    assert run(relay, *strong_args()) == 1
    assert "relay whoami did not answer" in capsys.readouterr().err
    assert no_fence(relay) and relay.verbs() == ["whoami"]


def test_request_relay_unreachable_writes_nothing(relay, capsys):
    relay.reply(whoami=OUTSIDE, broadcast_status={"stdout": None, "stderr": "relay: SERVE_UNAVAILABLE: down\n",
                                                  "rc": 1})
    assert run(relay, *strong_args()) == 1
    assert "Relay did not confirm the id is unused" in capsys.readouterr().err
    assert no_fence(relay) and "broadcast open" not in relay.verbs()


def test_request_definitive_refusal_removes_fence(relay):
    relay.reply(whoami=OUTSIDE, broadcast_status=NOT_FOUND,
                broadcast_open={"stdout": None, "stderr": "relay: FORBIDDEN: denied\n", "rc": 1})
    assert run(relay, *strong_args()) == 1
    assert no_fence(relay)


def test_request_lost_reply_keeps_pending(relay, capsys):
    relay.reply(whoami=OUTSIDE, broadcast_status=NOT_FOUND, broadcast_open={"stdout": None, "stderr": "", "rc": 1})
    assert run(relay, *strong_args()) == 1
    assert fence.read(relay.env, ID).state == "pending"
    err = capsys.readouterr().err
    assert f"fence for {ID} is pending and refuses agent work: rerun this command" in err
    assert f"hq quiesce release {ID}" in err and fence.fence_path(relay.env, ID) in err


def test_request_retry_after_lost_reply_activates(relay):
    relay.reply(whoami=OUTSIDE, broadcast_status=NOT_FOUND, broadcast_open={"stdout": None, "stderr": "", "rc": 1})
    assert run(relay, *strong_args()) == 1
    status = {"id": ID, "purpose": "shared-subsystem", "scope": "records", "revision": 1, "deadline": NOW + 600_000,
              "close": None, "rows": []}
    relay.reply(whoami=OUTSIDE, broadcast_status={"stdout": status, "rc": 0})
    assert run(relay, *strong_args()) == 0
    assert fence.read(relay.env, ID).state == "active"
    assert relay.verbs().count("broadcast open") == 1


def test_request_retry_with_a_relative_deadline_reopens_the_stored_proposal(relay, monkeypatch):
    relay.reply(whoami=OUTSIDE, broadcast_status=NOT_FOUND,
                broadcast_open=[{"stdout": None, "stderr": "", "rc": 1}, OPENED])
    assert run(relay, *strong_args()) == 1
    installed = fence.read(relay.env, ID)
    monkeypatch.setattr(quiesce, "now_ms", lambda: NOW + 5_000)
    assert run(relay, *strong_args()) == 0
    opened = [c["file"] for c in relay.calls() if c["argv"][:2] == ["broadcast", "open"]]
    assert opened[0] == opened[1] and opened[1]["deadline"] == installed.deadline


def test_quiet_purpose_still_takes_the_quiet_path(relay):
    relay.reply(open={"stdout": {"revision": 1}, "rc": 0})
    args = ("request", "--id", ID, "--purpose", "quiet-host", "--scope", "host", "--reason", "r",
            "--deadline", "10m", "--expires", "30m")
    assert run(relay, *args) == 0
    assert relay.calls()[0]["argv"][:2] == ["quiet-host", "open"] and no_fence(relay)
    assert run(relay, *args[:-2]) == 2   # quiet-host still needs --expires
