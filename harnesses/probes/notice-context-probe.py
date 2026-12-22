#!/usr/bin/env python3
"""Probe when a hook's context and relay's addressed-notice pointer reach a harness's model,
for the capability facts hook-tool-context and hook-stop-continue in facts/capabilities.toml.

Real interactive sessions run in a private tmux with fresh homes against a loopback stub
model that replays a scripted turn and saves every request body, so a run observes what the
model is sent and when, not how a model would act on it. The driver re-executes itself in a
network namespace that holds only loopback: no account, no charge, no live session.

  notice-context-probe.py run claude-code <case> <out-dir>   (out-dir must not exist)
  notice-context-probe.py report <out-dir>

Fixture-hook cases (one turn of three concurrent tool calls, one of which fails):
  batch      PostToolBatch returns additionalContext
  each       PostToolUse and PostToolUseFailure return additionalContext for each call
  silent     the same hooks run and return nothing (the negative control)
Relay cases (a disposable relay service and state directory; RELAY_ENTRY names relay.js):
  presenter  a sender's notice arrives while the recipient's tool runs; the PreToolUse
             presenter shows its pointer at the next call, and the recipient reads and
             acknowledges it. A bystander session making the same calls is the wrong target.
  fallback   turn 1 has no later tool call, so the Stop presenter delivers; turn 2 ignores a
             mid-turn pointer, so Stop repeats it once
  replaced   the recipient exits and resumes under a new process before its next tool call
  child      the root's turn has ended and its background subagent is making the tool calls

Each run writes requests-<session>.jsonl, hooks.jsonl, notices.json and report.json. Raw
captures carry system text: keep them in task scratch, never in the repository.
"""
import fcntl
import http.server
import json
import os
import pathlib
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

SELF = pathlib.Path(__file__).resolve()
FIXTURE_CASES = {"batch": ["PostToolBatch"], "each": ["PostToolUse", "PostToolUseFailure"], "silent": []}
RELAY_CASES = ("presenter", "fallback", "replaced", "child")
FIXTURE_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "Stop")
RELAY_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop", "SessionEnd")
STUB_KEY = "sk-ant-stub-0000000000000000"
WAIT_S = 20
CHILD_MARK = "CHILD-PROBE"  # a subagent prompt carrying this replays the <session>-child script


# ---- fixture hook ---------------------------------------------------------------------------

def hook(event):
    """Log the event, and return a fresh nonce as context when NOTICE_PROBE_EMIT names it."""
    payload = json.load(sys.stdin)
    nonce = f"PROBE-{event}-{uuid.uuid4().hex[:8]}"
    emitted = event in os.environ.get("NOTICE_PROBE_EMIT", "").split(",")
    record = {"t": time.time(), "event": event, "session": payload.get("session_id"),
              "agent_id": payload.get("agent_id"), "tool_use_id": payload.get("tool_use_id"), "stop_hook_active": payload.get("stop_hook_active"),
              "keys": sorted(payload), "nonce": nonce, "emitted": emitted}
    with open(os.environ["NOTICE_PROBE_LOG"], "a") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        log.write(json.dumps(record) + "\n")
    if emitted:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": nonce}}))
    return 0


# ---- what a request holds (pure) --------------------------------------------------------------

def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", "") for part in content or [] if isinstance(part, dict))


def places(body, needle):
    """Where NEEDLE sits in an Anthropic Messages request: one row per block that holds it."""
    found = []
    messages = body.get("messages", [])
    for index, message in enumerate(messages):
        content = message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks:
            text = text_of(block.get("content")) if block["type"] == "tool_result" else block.get("text", "")
            if needle in text:
                found.append({"from_end": len(messages) - 1 - index, "role": message["role"],
                              "block": block["type"], "tool_use_id": block.get("tool_use_id")})
    return found


def tool_results(body):
    """tool_use_id -> result text, over the whole request."""
    return {block["tool_use_id"]: text_of(block.get("content"))
            for message in body.get("messages", []) if not isinstance(message["content"], str)
            for block in message["content"] if block["type"] == "tool_result"}


def from_child(body):
    """True for a subagent's request: its opening user messages carry CHILD_MARK."""
    for message in body["messages"]:
        if message["role"] == "assistant":
            return False
        if CHILD_MARK in text_of(message["content"]):
            return True
    return False


def first_seen(requests, needle):
    """The first main request that holds NEEDLE, with the places it holds it, or None."""
    for request in requests:
        where = places(request["body"], needle)
        if where:
            return {"request": request["n"], "t": request["t"], "places": where}
    return None


def read_lines(path):
    path = pathlib.Path(path)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ---- stub model -------------------------------------------------------------------------------

class Stub:
    """A scripted Messages endpoint. Each session has its own URL prefix and list of steps; a
    step is {"text"} or {"tools": [(name, input), ...]}, and running past the list is an error."""

    def __init__(self, out):
        self.out, self.steps, self.counts, self.lock = out, {}, {}, threading.Lock()
        self.errors = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def send(self, status, kind, data):
                self.send_response(status)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_HEAD(self):
                self.send(200, "application/json", b"")

            def do_GET(self):
                self.send(404, "application/json", b"{}")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                if "/v1/messages" not in self.path:
                    return self.send(404, "application/json", b"{}")
                if "count_tokens" in self.path:
                    return self.send(200, "application/json", b'{"input_tokens":1}')
                body = json.loads(raw)
                self.send(200, "text/event-stream", stub.reply(self.path.split("/")[1], body))

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, session):
        return f"http://127.0.0.1:{self.server.server_address[1]}/{session}"

    def reply(self, session, body):
        if not body.get("tools"):  # titles and other side requests
            return sse_message("side", {"text": "stub"})
        if from_child(body):
            session += "-child"
        with self.lock:
            n = self.counts[session] = self.counts.get(session, 0) + 1
            with open(self.out / f"requests-{session}.jsonl", "a") as log:
                log.write(json.dumps({"n": n, "t": time.time(), "body": body}) + "\n")
            steps = self.steps[session]
            if n > len(steps):
                self.errors.append(f"{session} sent request {n}, past its {len(steps)} scripted steps")
                return sse_message(f"{session}_{n}", {"text": "past the script"})
            return sse_message(f"{session}_{n}", steps[n - 1])


def sse_message(tag, step):
    blocks = [{"type": "tool_use", "id": f"toolu_{tag}_{i}", "name": name, "input": {}, "_input": value}
              for i, (name, value) in enumerate(step.get("tools", []))] or [{"type": "text", "text": ""}]
    usage = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    events = [("message_start", {"message": {"id": f"msg_{tag}", "type": "message", "role": "assistant", "model": "stub",
                                             "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}})]
    for i, block in enumerate(blocks):
        value = block.pop("_input", None)
        delta = ({"type": "text_delta", "text": step["text"]} if value is None
                 else {"type": "input_json_delta", "partial_json": json.dumps(value)})
        events += [("content_block_start", {"index": i, "content_block": block}),
                   ("content_block_delta", {"index": i, "delta": delta}), ("content_block_stop", {"index": i})]
    stop = "tool_use" if step.get("tools") else "end_turn"
    events += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}}),
               ("message_stop", {})]
    return "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events).encode()


# ---- sessions ---------------------------------------------------------------------------------

def wait_for(what, predicate, limit=WAIT_S):
    deadline = time.time() + limit
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise RuntimeError(f"timed out after {limit} s waiting for {what}")


class Lab:
    """One run: its directories, stub, private tmux server and optional relay service."""

    def __init__(self, out):
        self.out = out
        for name in ("work", "bin", "marks"):
            (out / name).mkdir()
        self.short = pathlib.Path(tempfile.mkdtemp(prefix="ncp-"))  # Unix socket paths are length-limited
        self.tmux_socket, self.state = self.short / "tmux", self.short / "state"
        self.stub, self.service, self.emit = Stub(out), None, ""
        self.base_env = {"PATH": f"{out / 'bin'}:{pathlib.Path(shutil.which('node')).parent}:/usr/bin:/bin",
                         "LANG": "C.UTF-8", "USER": "probe", "RELAY_STATE_DIR": str(self.state)}

    def tmux(self, *args):
        return subprocess.run(["tmux", "-S", str(self.tmux_socket), *args], capture_output=True, text=True, timeout=10,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(self.out), "LANG": "C.UTF-8"})

    def pane(self, session):
        return self.tmux("capture-pane", "-p", "-t", session).stdout

    def start_relay(self):
        self.entry = pathlib.Path(os.environ["RELAY_ENTRY"]).resolve(strict=True)
        node = shutil.which("node")
        wrapper = self.out / "bin/relay"
        wrapper.write_text(f"#!/bin/sh\nexec {shlex.quote(node)} {shlex.quote(str(self.entry))} \"$@\"\n")
        wrapper.chmod(0o700)
        self.state.mkdir(mode=0o700)
        env = {**self.base_env, "HOME": str(self.out), "RELAY_ADDRESSED_ADMISSION": "1", "RELAY_ADDRESSED_NOTICE_ADMISSION": "1"}
        log = open(self.out / "serve.log", "w")
        self.service = subprocess.Popen([str(wrapper), "serve"], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        wait_for("the relay service", (self.state / "serve.sock").exists)

    def subscribers(self):
        common = {"role": "guard", "purpose": "addressed-delivery", "harnesses": ["claude-code"], "timeoutMs": 3000}
        path = self.out / "subscribers.json"
        path.write_text(json.dumps({"schema": 3, "searchPath": [str(self.out / "bin"), "/usr/bin", "/bin"], "subscribers": [
            {**common, "name": "notice-context", "kinds": ["before-tool"], "nativeEvents": ["PreToolUse"],
             "argv": ["relay", "addressed", "context"], "privateFields": []},
            {**common, "name": "notice-stop", "kinds": ["turn-end"], "nativeEvents": ["Stop"],
             "argv": ["relay", "addressed", "stop", "--include-notices"]}]}) + "\n")
        return path

    def settings(self):
        hooks = {event: [{"command": f"{sys.executable} {shlex.quote(str(SELF))} hook {event}"}] for event in FIXTURE_EVENTS}
        if self.service:
            subscribers = self.subscribers()
            for event in RELAY_EVENTS:
                hooks.setdefault(event, []).append({"command": shlex.join([shutil.which("node"), str(self.entry), "hook",
                    "--harness", "claude-code", "--outer-ms", "60000", "--subscribers", str(subscribers), event])})
        value = {"permissions": {"allow": ["Bash"]}, "hooks": {event: [{
            **({"matcher": "*"} if "Tool" in event else {}),
            "hooks": [{"type": "command", "timeout": 60, **row} for row in rows]}] for event, rows in hooks.items()}}
        path = self.out / "settings.json"
        path.write_text(json.dumps(value, indent=2) + "\n")
        return path

    def claude(self, name, session_id, steps, resume=False):
        """Start an interactive session whose model replays STEPS; steps extend on resume."""
        home, work = self.out / f"home-{name}", self.out / "work"
        (home / ".claude").mkdir(parents=True, exist_ok=True)
        if not resume:
            state = {"hasCompletedOnboarding": True, "theme": "dark", "numStartups": 5,
                     "customApiKeyResponses": {"approved": [STUB_KEY[-20:]], "rejected": []},
                     "projects": {str(work): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}}
            for path in (home / ".claude/.claude.json", home / ".claude.json"):
                path.write_text(json.dumps(state))
        self.stub.steps.setdefault(name, []).extend(steps)
        env = {**self.base_env, "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"), "TERM": "xterm-256color",
               "ANTHROPIC_BASE_URL": self.stub.url(name), "ANTHROPIC_API_KEY": STUB_KEY, "DISABLE_AUTOUPDATER": "1",
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
               "NOTICE_PROBE_LOG": str(self.out / "hooks.jsonl"), "NOTICE_PROBE_EMIT": self.emit}
        command = ["env", "-i", *(f"{k}={v}" for k, v in env.items()), shutil.which("claude"),
                   "--settings", str(self.settings()), "--strict-mcp-config", "--model", "claude-haiku-5-5",
                   "--permission-mode", "default",
                   *(["--resume", session_id] if resume else ["--session-id", session_id])]
        started = self.tmux("new-session", "-d", "-s", name, "-x", "180", "-y", "50", "-c", str(work), shlex.join(command))
        if started.returncode:
            raise RuntimeError(f"tmux: {started.stderr}")
        wait_for(f"{name}'s prompt", lambda: "\n❯" in self.pane(name), limit=15)

    def submit(self, name, text):
        self.tmux("send-keys", "-t", name, "-l", text)
        time.sleep(0.4)
        self.tmux("send-keys", "-t", name, "Enter")

    def requests(self, name, count):
        wait_for(f"{name}'s request {count}", lambda: self.stub.counts.get(name, 0) >= count)

    def stopped(self, session_id, count):
        wait_for(f"Stop {count} of {session_id[:8]}", lambda: sum(
            row["event"] == "Stop" and row["session"] == session_id for row in read_lines(self.out / "hooks.jsonl")) >= count)

    def mark(self, name):
        (self.out / "marks" / name).touch()

    def close(self):
        for name in self.stub.steps:
            if name.endswith("-child"):
                continue
            (self.out / f"pane-{name}.txt").write_text(self.pane(name))
        pids = self.tmux("list-panes", "-a", "-F", "#{pane_pid}").stdout.split()
        self.tmux("kill-server")
        # A closing session still runs its SessionEnd hook, which writes the relay state directory.
        wait_for("the sessions to exit", lambda: not any(pathlib.Path("/proc", pid).exists() for pid in pids), limit=10)
        if self.service:
            self.service.terminate()
            self.service.wait(timeout=10)
        self.stub.server.shutdown()
        shutil.rmtree(self.short)


# ---- cases ------------------------------------------------------------------------------------

def bash(command):
    return ("Bash", {"command": command, "description": "probe step"})


def until(lab, mark):
    """A shell fragment that announces itself, then holds until the driver touches MARK."""
    base = shlex.quote(str(lab.out / "marks" / mark))
    return f"touch {base}.waiting; while [ ! -e {base} ]; do sleep 0.05; done"


def running(lab, mark):
    wait_for(f"the call holding on {mark}", (lab.out / "marks" / f"{mark}.waiting").exists)


def fixture_case(lab, case):
    lab.emit = ",".join(FIXTURE_CASES[case])
    session = str(uuid.uuid4())
    lab.claude("recipient", session, [
        {"tools": [bash("echo result-a"), bash("sleep 1; echo result-b"), bash("echo result-c; exit 3")]}, {"text": "turn done"}])
    lab.submit("recipient", "probe concurrent calls")
    lab.stopped(session, 1)
    return {"recipient": session}


class Sender:
    """A session whose one long Bash call submits notices, and reads their status, on request."""

    def __init__(self, lab):
        self.lab, self.session, self.sent = lab, str(uuid.uuid4()), []
        self.box = lab.out / "outbox"
        self.box.mkdir()
        script = self.box / "sender.sh"
        script.write_text(f"""cd {shlex.quote(str(self.box))} || exit 1
touch ready
while [ ! -e finish ]; do
  for job in *.job; do
    [ -e "$job" ] || continue
    name=${{job%.job}}; read -r verb arg < "$job"; rm "$job"
    if [ "$verb" = submit ]; then relay addressed submit --file "$arg" --json > "$name.part" 2>&1
    else relay addressed status "$arg" --json > "$name.part" 2>&1; fi
    mv "$name.part" "$name.out"
  done
  sleep 0.05
done
""")
        lab.claude("sender", self.session, [{"tools": [bash(f"/bin/sh {shlex.quote(str(script))}")]}, {"text": "sender done"}])
        lab.submit("sender", "probe sender")
        wait_for("the sender's call", (self.box / "ready").exists)

    def job(self, name, verb, arg):
        (self.box / f"{name}.tmp").write_text(f"{verb} {arg}\n")
        (self.box / f"{name}.tmp").rename(self.box / f"{name}.job")
        out = self.box / f"{name}.out"
        wait_for(f"{name}", out.exists)
        value = json.loads(out.read_text())
        if "error" in value:
            raise RuntimeError(f"{name}: {value}")
        return value

    def submit(self, recipient, label):
        now, notice = int(time.time() * 1000), str(uuid.uuid4())
        agent = lambda session: {"kind": "agent", "agentId": f"claude-code:{session}"}
        path = self.box / f"{label}.json"
        path.write_text(json.dumps({"schema": 1, "id": notice, "kind": "notice", "correlationId": notice,
            "from": agent(self.session), "to": agent(recipient), "createdAt": now,
            "context": {"project": None, "taskId": None, "cwd": str(self.lab.out)},
            "body": {"expiresAt": now + 600_000, "title": f"probe {label}", "text": f"TEXT-{notice[:8]}", "level": "info"}}))
        self.job(f"submit-{label}", "submit", path.name)
        self.sent.append({"label": label, "id": notice, "submitted": time.time()})
        return notice

    def statuses(self):
        for row in self.sent:
            row["status"] = self.job(f"status-{row['label']}", "status", row["id"])
        (self.lab.out / "notices.json").write_text(json.dumps(self.sent, indent=2) + "\n")
        (self.box / "finish").touch()


def read_and_acknowledge(lab):
    """The two calls a pointer asks for, with the ID taken from the recipient's own list."""
    pick = "$(relay addressed list --json | grep -o '\"id\":\"[0-9a-f-]*\"' | tail -1 | cut -d'\"' -f4)"
    return [{"tools": [bash(f"relay addressed get {pick} --json")]}, {"tools": [bash(f"relay addressed receive {pick} --json")]}]


def presenter_case(lab):
    recipient, bystander = str(uuid.uuid4()), str(uuid.uuid4())
    busy = [{"tools": [bash(until(lab, "go") + "; echo busy-done")]}, {"tools": [bash("echo next-call")]}]
    lab.claude("recipient", recipient, [*busy, *read_and_acknowledge(lab), {"text": "turn done"}])
    lab.claude("bystander", bystander, [*busy, {"text": "turn done"}])
    sender = Sender(lab)
    for name in ("recipient", "bystander"):
        lab.submit(name, "probe busy turn")
        lab.requests(name, 1)
    running(lab, "go")
    sender.submit(recipient, "midturn")
    lab.mark("go")
    lab.stopped(recipient, 1)
    lab.stopped(bystander, 1)
    sender.statuses()
    return {"recipient": recipient, "bystander": bystander, "sender": sender.session}


def fallback_case(lab):
    recipient = str(uuid.uuid4())
    lab.claude("recipient", recipient, [
        {"tools": [bash(until(lab, "one") + "; echo busy-one")]}, {"text": "turn one answer"},
        *read_and_acknowledge(lab), {"text": "turn one done"},
        {"tools": [bash(until(lab, "two") + "; echo busy-two")]}, {"tools": [bash("echo next-call")]},
        {"text": "turn two answer"}, {"text": "turn two done"}])
    sender = Sender(lab)
    for mark, stops in (("one", 2), ("two", 4)):
        lab.submit("recipient", f"probe turn {mark}")
        running(lab, mark)
        sender.submit(recipient, "stop-only" if mark == "one" else "ignored-midturn")
        lab.mark(mark)
        lab.stopped(recipient, stops)
        wait_for("an idle prompt", lambda: f"turn {mark} done" in lab.pane("recipient"))
    sender.statuses()
    return {"recipient": recipient, "sender": sender.session}


def replaced_case(lab):
    recipient = str(uuid.uuid4())
    lab.claude("recipient", recipient, [{"text": "first process answer"}])
    lab.submit("recipient", "probe first process")
    lab.stopped(recipient, 1)
    sender = Sender(lab)
    sender.submit(recipient, "old-process")
    lab.submit("recipient", "/exit")
    wait_for("the first process to exit", lambda: lab.tmux("has-session", "-t", "recipient").returncode != 0)
    lab.claude("recipient", recipient, [{"tools": [bash("echo resumed-one")]}, {"tools": [bash("echo resumed-two")]},
                                        {"text": "second process answer"}], resume=True)
    lab.submit("recipient", "probe second process")
    lab.stopped(recipient, 2)
    sender.statuses()
    return {"recipient": recipient, "sender": sender.session}


def child_case(lab):
    recipient = str(uuid.uuid4())
    spawn = ("Agent", {"description": "probe child", "subagent_type": "general-purpose",
                       "prompt": f"{CHILD_MARK}: make the scripted calls."})
    lab.stub.steps["recipient-child"] = [{"tools": [bash(until(lab, "go") + "; echo child-busy")]},
                                         {"tools": [bash("echo child-next")]}, {"text": "child done"}]
    lab.claude("recipient", recipient, [{"tools": [spawn]}, {"text": "waiting for the child"},
                                        {"text": "woken by the child"}, {"text": "turn done"}])
    sender = Sender(lab)
    lab.submit("recipient", "probe child calls")
    running(lab, "go")
    lab.stopped(recipient, 1)  # subagents run in the background: the root's turn ends first
    sender.submit(recipient, "during-child")
    lab.mark("go")
    lab.stopped(recipient, 3)
    sender.statuses()
    return {"recipient": recipient, "sender": sender.session}


# ---- report -----------------------------------------------------------------------------------

def report(out):
    out = pathlib.Path(out)
    run = json.loads((out / "run.json").read_text())
    hooks, start = read_lines(out / "hooks.jsonl"), run["started"]
    clock = lambda t: None if t is None else round(t - start, 2)
    requests = {path.stem.removeprefix("requests-"): read_lines(path) for path in sorted(out.glob("requests-*.jsonl"))}

    def seen(name, needle):
        first = first_seen(requests[name], needle)
        return first and {**first, "t": clock(first["t"])}

    result = {key: run[key] for key in ("case", "harness", "version", "relay", "errors")}
    result["hooks"] = [{"t": clock(row["t"]), "event": row["event"], "session": next(n for n, s in run["sessions"].items() if s == row["session"]),
                        "agent_id": row["agent_id"], "tool_use_id": row["tool_use_id"], "stop_hook_active": row["stop_hook_active"],
                        **({"emitted": row["emitted"], "seen": seen("recipient", row["nonce"])} if run["case"] in FIXTURE_CASES else {})}
                       for row in hooks]
    result["requests"] = {name: [clock(row["t"]) for row in rows] for name, rows in requests.items()}
    result["tool_results"] = {name: tool_results(rows[-1]["body"]) for name, rows in requests.items() if rows}
    notices = out / "notices.json"
    result["notices"] = [{"label": row["label"], "id": row["id"], "submitted": clock(row["submitted"]),
                          "pointer_requests": {name: [r["n"] for r in rows if places(r["body"], row["id"])] for name, rows in requests.items()},
                          "pointer_first": {name: seen(name, f"{row['id']} from") for name in requests},
                          "status": row["status"]}
                         for row in (json.loads(notices.read_text()) if notices.exists() else [])]
    (out / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0


# ---- driver -----------------------------------------------------------------------------------

def isolated():
    """True when this process's network namespace holds only loopback."""
    return [line.split(":")[0].strip() for line in pathlib.Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]


def run(harness, case, out):
    if harness != "claude-code" or case not in (*FIXTURE_CASES, *RELAY_CASES):
        raise SystemExit(f"unknown harness or case: {harness} {case}")
    if not isolated():
        inner = f"ip link set lo up && exec {shlex.join([sys.executable, str(SELF), 'run', harness, case, out])}"
        os.execvp("unshare", ["unshare", "--map-current-user", "--keep-caps", "--net", "/bin/sh", "-c", inner])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # unwinds through lab.close()
    out = pathlib.Path(out).resolve()
    os.umask(0o077)  # relay refuses a subscriber file others can read
    out.mkdir(parents=True)
    version = subprocess.run(["claude", "--version"], capture_output=True, text=True, check=True, timeout=20,
                             env={"PATH": os.environ["PATH"], "HOME": str(out)}).stdout.split()[0]
    started, lab, sessions, failure = time.time(), Lab(out), {}, None
    try:
        if case in RELAY_CASES:
            lab.start_relay()
            sessions = {"presenter": presenter_case, "fallback": fallback_case, "replaced": replaced_case,
                        "child": child_case}[case](lab)
        else:
            sessions = fixture_case(lab, case)
    except RuntimeError as error:
        failure = str(error)
    finally:
        lab.close()
    relay = json.loads((lab.entry.parent.parent / "package.json").read_text())["version"] if lab.service else None
    (out / "run.json").write_text(json.dumps({"harness": harness, "case": case, "version": version, "relay": relay, "started": started,
        "seconds": round(time.time() - started, 1), "sessions": sessions, "errors": [*lab.stub.errors, *([failure] if failure else [])]}, indent=2) + "\n")
    if failure:
        print(f"notice-context-probe: {failure} (captures in {out})", file=sys.stderr)
        return 1
    return report(out)


def main(argv):
    if argv[:1] == ["hook"] and len(argv) == 2:
        return hook(argv[1])
    if argv[:1] == ["run"] and len(argv) == 4:
        return run(*argv[1:])
    if argv[:1] == ["report"] and len(argv) == 2:
        return report(argv[1])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
