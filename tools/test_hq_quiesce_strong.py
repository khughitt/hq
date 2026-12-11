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


# verify (Task 4)

from quiet_host import parks, store   # noqa: E402
from quiet_host.testing import HANDLE as MEMBER, FakeCgroup, FakeProc   # noqa: E402

SCOPE = "/agents.slice/s.scope"
AGENT = "claude-code:S"
TASK = "hq-aaaaaa"
NEXT = f"rerun the import check hold:{ID}"


@pytest.fixture
def world(relay, tmp_path):
    """An active fence, the member's process in its own scope, a binding the guard saw, and a
    tasks stub whose replies a test sets."""
    fence.install(relay.env, ID, {"purpose": "shared-subsystem", "deadline": NOW + 600_000, "scope": "records",
                                  "exemption": None, "externalGaps": []}, "strong:x", NOW)
    fence.activate(relay.env, ID, 1)
    proc = FakeProc(str(tmp_path / "proc"))
    cgroups = FakeCgroup(str(tmp_path / "cgroup"))
    proc.add(MEMBER["pid"], 1, ["claude"], start=MEMBER["start"], cgroup=SCOPE)
    cgroups.set(SCOPE, [MEMBER["pid"]])
    tasks = tmp_path / "tasks"
    tasks.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                     "open(os.environ['FAKE_TASKS_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                     "replies = json.load(open(os.environ['FAKE_TASKS_REPLIES']))\n"
                     "reply = replies['claims' if sys.argv[1] == 'claims' else 'list']\n"
                     "sys.stdout.write(json.dumps(reply['stdout']))\nsys.exit(reply.get('rc', 0))\n")
    tasks.chmod(0o755)
    relay.env.update(HQ_TASKS=str(tasks), FAKE_TASKS_LOG=str(tmp_path / "tasks.log"),
                     FAKE_TASKS_REPLIES=str(tmp_path / "tasks.json"))

    class World:
        env = relay.env

        def tasks(self, claims=(), parked=(), rc=0):
            (tmp_path / "tasks.json").write_text(json.dumps({
                "claims": {"stdout": {"claims": [{"id": t, "session": s, "host": "test-host", "pid": p, "live": True}
                                                 for t, s, p in claims]}, "rc": rc},
                "list": {"stdout": {"tasks": [{"id": t, "park": {"next_step": n, "session": s, "host": "test-host",
                                                                 "at": "2026-12-11T00:00:00Z"}}
                                              for t, s, n in parked], "warnings": []}, "rc": rc}}))

        def tasks_reads(self):
            log = tmp_path / "tasks.log"
            return log.read_text().splitlines() if log.exists() else []

        def guard_saw(self, agent=AGENT, verify=True, handle=MEMBER, **fields):
            def apply(r):
                r.process = dict(handle)
                e = r.strong_entry(ID, NOW)
                e["verifyAt"] = NOW if verify else None
                e.update(fields)
            store.update(relay.env, agent, apply, NOW)

        def entry(self, agent=AGENT):
            return store.read_binding(relay.env, agent).strong[ID]

    w = World()
    w.proc, w.cgroups = proc, cgroups
    w.tasks()
    return w


def row(agent=AGENT, handle=MEMBER, accepted=True):
    return {"agentId": agent, "process": handle, "reason": None, "received": {"at": NOW},
            "decision": {"result": {"accepted": accepted, "reason": None if accepted else "busy"}} if accepted
            is not None else None, "parked": None, "quiescent": None, "released": None}


def own_view(accepted=True, close=None):
    return {"stdout": {"id": ID, "purpose": "shared-subsystem", "scope": "records", "revision": 2 if close else 1,
                       "deadline": NOW + 600_000, "close": close, "row": row(accepted=accepted)}, "rc": 0}


def cohort_view(rows, verdict="incomplete", close=None):
    return {"stdout": {"id": ID, "purpose": "shared-subsystem", "scope": "records", "revision": 2 if close else 1,
                       "deadline": NOW + 600_000, "close": close, "rows": rows, "verdict": verdict, "missing": [],
                       "lateJoiners": [], "gaps": [], "coverage": None}, "rc": 0}


RESOLVED = {"stdout": {"schema": 1, "status": "resolved", "agent": {"id": AGENT, "process": MEMBER}}, "rc": 0}


def checked(outcome="incomplete"):
    return {"stdout": {"id": ID, "recipient": {"agentId": AGENT, "process": MEMBER}, "outcome": outcome,
                       "observation": None}, "rc": 0}


def verify(relay, world, *extra):
    args = cli.parser().parse_args(["quiesce", "verify", ID, *extra])
    return quiesce_strong.verify(args, relay.env, quiesce.relay_bin(relay.env), lambda: NOW,
                                 lambda reply, lines: print("\n".join(lines)), relay.paths,
                                 proc=world.proc.root, cgroup_root=world.cgroups.root)


def checks(relay):
    return [c for c in relay.calls() if c["argv"][:2] == ["broadcast", "check"]]


def test_verify_agent_collects_then_checks_own_row(relay, world, capsys):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked())
    world.tasks(claims=[(TASK, "S", 9)])
    world.guard_saw()
    assert verify(relay, world) == 3
    e = world.entry()
    assert e["claims"] == [TASK] and e["current"] == [TASK] and e["accepted"] is True and e["sealedAt"] is None
    assert e["park"]["disposition"] is None and e["park"]["collectedAt"] == NOW
    [call] = checks(relay)
    assert "--recipient" not in call["argv"] and call["argv"][call["argv"].index("--revision") + 1] == "1"
    out = capsys.readouterr().out
    assert f"claims to park: {TASK}" in out and "operation id" in out


def test_verify_seals_only_when_requested_parked_and_drained(relay, world):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked("quiescent"))
    world.tasks(parked=[(TASK, "claude:S", NEXT)])
    world.guard_saw(verify=False, claims=[TASK])
    verify(relay, world)
    assert world.entry()["park"]["disposition"] == "all" and world.entry()["sealedAt"] is None
    relay.reply(whoami=OUTSIDE, broadcast_status=cohort_view([row()]), broadcast_check=checked())
    verify(relay, world)
    assert world.entry()["sealedAt"] is None
    world.guard_saw(verify=True)
    assert verify(relay, world) in (0, 3)
    assert world.entry()["sealedAt"] == NOW


def test_verify_does_not_seal_an_unaccepted_row(relay, world):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(accepted=False), broadcast_check=checked())
    world.guard_saw()
    verify(relay, world)
    assert world.entry()["accepted"] is False and world.entry()["sealedAt"] is None


def test_verify_does_not_seal_when_a_call_lands_during_the_tasks_read(relay, world, monkeypatch):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked())
    world.guard_saw()
    real = parks.read_tasks

    def racing(env):
        seen = real(env)

        def bump(r):
            r.strong[ID]["events"] += 1
        store.update(env, AGENT, bump, NOW)
        return seen
    monkeypatch.setattr(parks, "read_tasks", racing)
    verify(relay, world)
    assert world.entry()["park"]["disposition"] == "empty" and world.entry()["sealedAt"] is None


def test_verify_does_not_seal_with_a_call_in_flight(relay, world):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked())
    world.guard_saw()
    store.update(relay.env, AGENT, lambda r: r.add_in_flight("t1", "Bash", None, NOW), NOW)
    verify(relay, world)
    assert world.entry()["sealedAt"] is None


def test_verify_does_not_seal_when_a_prefence_start_is_still_running(relay, world):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked())
    world.guard_saw()
    world.proc.add(5000, MEMBER["pid"], ["tasks", "start", "hq-bbbbbb"], cgroup=SCOPE)
    world.cgroups.set(SCOPE, [MEMBER["pid"], 5000])
    world.tasks(claims=[("hq-bbbbbb", "S", 5000)])
    verify(relay, world)
    assert world.entry()["sealedAt"] is None and world.entry()["claims"] == ["hq-bbbbbb"]


def test_verify_local_user_checks_every_row_with_one_tasks_read(relay, world):
    other = {**MEMBER, "pid": 4300}
    world.proc.add(4300, 1, ["codex"], start=MEMBER["start"], cgroup="/agents.slice/t.scope")
    world.cgroups.set("/agents.slice/t.scope", [4300])
    relay.reply(whoami=OUTSIDE, broadcast_status=cohort_view([row(), row("codex:T", other)]),
                broadcast_check=checked())
    world.guard_saw()
    world.guard_saw("codex:T", handle=other)
    verify(relay, world)
    assert len([r for r in world.tasks_reads() if r.startswith("claims")]) == 1
    recipients = [c["recipient"] for c in checks(relay)]
    assert recipients == [{"agentId": AGENT, "process": MEMBER}, {"agentId": "codex:T", "process": other}]
    assert world.entry("codex:T")["park"]["disposition"] == "empty"


def test_verify_tasks_unavailable_exits_1_and_stores_nothing(relay, world):
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked())
    world.tasks(rc=1)
    world.guard_saw()
    before = world.entry()
    assert verify(relay, world) == 1
    assert world.entry() == before and checks(relay) == []


def test_verify_when_whoami_cannot_answer_stores_nothing(relay, world, capsys):
    relay.reply(whoami={"stdout": None, "rc": 1}, broadcast_status=own_view())
    world.guard_saw()
    before = world.entry()
    assert verify(relay, world) == 1
    assert "relay whoami did not answer; nothing verified" in capsys.readouterr().err
    assert world.entry() == before and world.tasks_reads() == [] and checks(relay) == []


def test_verify_reconciles_a_close_made_through_relay(relay, world):
    relay.reply(whoami=OUTSIDE, broadcast_status=cohort_view([row()], verdict="released",
                                                             close={"revision": 2, "at": NOW}),
                broadcast_check=checked("released"))
    assert verify(relay, world) == 0
    assert fence.read(relay.env, ID).state == "closed" and fence.read(relay.env, ID).closeRevision == 2
    assert world.tasks_reads() == []
    assert checks(relay)[0]["argv"][checks(relay)[0]["argv"].index("--revision") + 1] == "2"


def test_verify_exit_codes(relay, world):
    world.guard_saw()
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked("quiescent"))
    assert verify(relay, world) == 0
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked("entry-fenced"))
    assert verify(relay, world) == 3
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check={"stdout": None, "rc": 1,
                                                                               "stderr": "relay: STALE_HOLD: x\n"})
    assert verify(relay, world) == 1
    relay.reply(whoami=OUTSIDE, broadcast_status=cohort_view([row()], verdict="all-held"), broadcast_check=checked())
    assert verify(relay, world) == 0


def test_verify_replays_operation_id(relay, world):
    op = "11111111-2222-4333-8444-555555555555"
    relay.reply(whoami=RESOLVED, broadcast_status=own_view(), broadcast_check=checked())
    world.guard_saw()
    verify(relay, world, "--operation-id", op)
    [call] = checks(relay)
    assert call["argv"][call["argv"].index("--operation-id") + 1] == op


def test_verify_dispatches_for_a_strong_id(relay, world, monkeypatch):
    seen = []
    monkeypatch.setattr(quiesce_strong, "verify", lambda *a, **k: seen.append(a) or 0)
    assert run(relay, "verify", ID) == 0 and seen
