#!/usr/bin/env python3
"""Probe when a hook's context, relay's addressed-notice pointer or an outside message reaches
a harness's model, for the capability facts hook-tool-context, hook-stop-continue,
busy-turn-delivery, busy-only-send, blocked-wait-delivery and external-wake in facts/capabilities.toml.

Real interactive sessions run in a private tmux with fresh homes against a loopback stub
model that replays a scripted turn and saves every request body, so a run observes what the
model is sent and when, not how a model would act on it. The driver re-executes itself in a
network namespace that holds only loopback: no account, no charge, no live session.

  notice-context-probe.py run claude-code|codex <case> <out-dir>   (out-dir must not exist)
  notice-context-probe.py report <out-dir>

Fixture-hook cases (one turn of three concurrent tool calls, one of which fails):
  batch      PostToolBatch returns additionalContext (claude-code)
  pre        PreToolUse returns additionalContext for each call (codex)
  each       PostToolUse and PostToolUseFailure return additionalContext for each call
  stop       the initial Stop refuses with a reason (codex)
Relay cases (a disposable relay service and state directory; RELAY_ENTRY names relay.js):
  presenter  a sender's notice arrives while the recipient's tool runs; the PreToolUse
             presenter shows its pointer at the next call, and the recipient reads and
             acknowledges it. A bystander session making the same calls is the wrong target.
  replaced   the recipient exits and resumes under a new process before its next tool call
  fallback   turn 1 has no later tool call, so the Stop presenter delivers; turn 2 ignores a
             mid-turn pointer, so Stop repeats it once (claude-code)
  child      the root's turn has ended and its background subagent is making the tool calls
             (claude-code); PostToolBatch returns context for both
Codex message cases (no relay). The TUI is attached to an app-server unless the name says
embedded, where it runs as `codex --no-daemon`:
  wait-steer, wait-inject, wait-queue, wait-queue-embedded
             a message is sent while the turn blocks in a write_stdin wait
  settled    a steer names a turn that has ended, first while idle and then while a newer
             turn is active; an injection arrives while idle
  idle-queue, idle-queue-embedded
             a queued message meets an idle loaded thread
  unloaded   a queued message meets a thread no client holds: without --resume, with it, and
             with it when no app-server is listening

Each run writes requests-<session>.jsonl, hooks.jsonl, notices.json or messages.json, and
report.json. Raw captures carry system text: keep them in task scratch, never in the
repository.
"""
import base64
import fcntl
import http.server
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

SELF = pathlib.Path(__file__).resolve()
FIXTURE_CASES = {"claude-code": {"batch": ["PostToolBatch"], "each": ["PostToolUse", "PostToolUseFailure"]},
                 "codex": {"pre": ["PreToolUse"], "each": ["PostToolUse"], "stop": ["Stop"]}}
RELAY_CASES = {"claude-code": ("presenter", "replaced", "fallback", "child"), "codex": ("presenter", "replaced")}
MESSAGE_CASES = {"claude-code": (), "codex": ("wait-steer", "wait-inject", "wait-queue", "wait-queue-embedded", "settled",
                                              "idle-queue", "idle-queue-embedded", "unloaded")}
FIXTURE_EVENTS = {"claude-code": ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "Stop"),
                  "codex": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")}
RELAY_EVENTS = {"claude-code": ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop", "SessionEnd"),
                "codex": ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop")}
STUB_KEY = "sk-ant-stub-0000000000000000"
WAIT_S = 20
OK_MARK = "PROBE-OK"  # printed after a scripted command that must succeed
CHILD_MARK = "CHILD-PROBE"  # a subagent prompt carrying this replays the <session>-child script


# ---- fixture hook ---------------------------------------------------------------------------

def hook(event):
    """Log the event, and return a fresh nonce when NOTICE_PROBE_EMIT names it: as context, or
    as the reason of an initial Stop's refusal."""
    payload = json.load(sys.stdin)
    nonce = f"PROBE-{event}-{uuid.uuid4().hex[:8]}"
    emitted = event in os.environ.get("NOTICE_PROBE_EMIT", "").split(",") and not payload.get("stop_hook_active")
    record = {"t": time.time(), "event": event, "name": os.environ["NOTICE_PROBE_NAME"], "session": payload.get("session_id"),
              "agent_id": payload.get("agent_id"), "tool_use_id": payload.get("tool_use_id"), "stop_hook_active": payload.get("stop_hook_active"),
              "keys": sorted(payload), "nonce": nonce, "emitted": emitted}
    with open(os.environ["NOTICE_PROBE_LOG"], "a") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        log.write(json.dumps(record) + "\n")
    if emitted and event == "Stop":
        print(json.dumps({"decision": "block", "reason": nonce}))
    elif emitted:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": nonce}}))
    return 0


# ---- what a request holds (pure) --------------------------------------------------------------

def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", "") for part in content or [] if isinstance(part, dict))


def blocks(body):
    """One row per block the harness or a tool put in a request, oldest first: an Anthropic
    Messages request holds blocks in messages, a Responses request holds input items. The
    model's own calls have no text here, so a needle in their arguments is not found."""
    if "messages" in body:
        items = [(message["role"], [{"type": "text", "text": message["content"]}] if isinstance(message["content"], str) else message["content"])
                 for message in body["messages"]]
    else:
        items = [(item.get("role"), [item]) for item in body.get("input", [])]
    for index, (role, parts) in enumerate(items):
        for part in parts:
            kind, call, text = part["type"], None, part.get("text", "")
            if kind == "tool_result":
                call, text = part["tool_use_id"], text_of(part.get("content"))
            elif kind == "function_call_output":
                call, text = part["call_id"], text_of(part["output"])
            elif kind == "message":
                text = text_of(part["content"])
            yield {"from_end": len(items) - 1 - index, "role": role, "block": kind, "call": call, "text": text}


def places(body, needle):
    """The blocks of a request that hold NEEDLE, without their text."""
    return [{key: row[key] for key in ("from_end", "role", "block", "call")} for row in blocks(body) if needle in row["text"]]


def tool_results(body):
    """call id -> result text, over the whole request."""
    return {row["call"]: row["text"] for row in blocks(body) if row["call"]}


def from_child(body):
    """True for a subagent's request: its opening user messages carry CHILD_MARK."""
    for row in blocks(body):
        if row["role"] == "assistant":
            return False
        if CHILD_MARK in row["text"]:
            return True
    return False


def first_seen(requests, needle):
    """The first main request that holds NEEDLE, with the places it holds it, or None."""
    for request in requests:
        where = places(request["body"], needle)
        if where:
            return {"request": request["n"], "t": request["t"], "places": where}
    return None


def newly_shown(requests, needle):
    """The numbers of the requests that hold NEEDLE in more places than the one before:
    every later request repeats the history, so holding it alone shows no new delivery."""
    counts = [0, *(len(places(request["body"], needle)) for request in requests)]
    return [request["n"] for request, before, now in zip(requests, counts, counts[1:]) if now > before]


def read_lines(path):
    path = pathlib.Path(path)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ---- stub model -------------------------------------------------------------------------------

class Stub:
    """A scripted Messages and Responses endpoint. Each session has its own URL prefix and list
    of steps; a step is {"text"}, {"tools": [(name, input), ...]} or a function of the request
    that returns one, and running past the list is an error."""

    def __init__(self, out):
        self.out, self.steps, self.counts, self.lock = out, {}, {}, threading.Lock()
        self.errors, self.calls = [], {}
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
                if not self.path.split("?")[0].endswith(("/v1/messages", "/v1/messages/count_tokens", "/v1/responses")):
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
        stream = sse_message if "messages" in body else sse_response
        if not body.get("tools"):  # titles and other side requests
            return stream("side", {"text": '{"title": "stub"}'})
        if from_child(body):
            session += "-child"
        with self.lock:
            n = self.counts[session] = self.counts.get(session, 0) + 1
            with open(self.out / f"requests-{session}.jsonl", "a") as log:
                log.write(json.dumps({"n": n, "t": time.time(), "body": body}) + "\n")
            steps = self.steps[session]
            if n > len(steps):
                self.errors.append(f"{session} sent request {n}, past its {len(steps)} scripted steps")
                return stream(f"{session}_{n}", {"text": "past the script"})
            step = steps[n - 1](body) if callable(steps[n - 1]) else steps[n - 1]
            self.calls.setdefault(session, []).extend(json.dumps(value) for _, value in step.get("tools", []))
            return stream(f"{session}_{n}", step)


def script_errors(name, sent, steps, calls, last_body):
    """What keeps a session's run from counting: requests it never sent, or a call that had to
    print OK_MARK and did not."""
    errors = [f"{name} sent {sent} of {steps} scripted requests"] if sent < steps else []
    wanted, printed = sum(OK_MARK in call for call in calls), sum(OK_MARK in text for text in tool_results(last_body).values())
    return errors + ([f"{name}: {printed} of {wanted} scripted commands succeeded"] if printed < wanted else [])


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


def sse_response(tag, step):
    items = [{"type": "function_call", "call_id": f"call_{tag}_{i}", "name": name, "arguments": json.dumps(value)}
             for i, (name, value) in enumerate(step.get("tools", []))] or [
        {"type": "message", "role": "assistant", "id": f"msg_{tag}", "content": [{"type": "output_text", "text": step["text"]}]}]
    usage = {"input_tokens": 0, "input_tokens_details": None, "output_tokens": 0, "output_tokens_details": None, "total_tokens": 0}
    events = [{"type": "response.created", "response": {"id": tag}}, *({"type": "response.output_item.done", "item": item} for item in items),
              {"type": "response.completed", "response": {"id": tag, "usage": usage}}]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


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

    def __init__(self, out, harness):
        self.out, self.harness, self.servers = out, harness, []
        for name in ("work", "bin", "marks"):
            (out / name).mkdir()
        self.short = pathlib.Path(tempfile.mkdtemp(prefix="ncp-"))  # Unix socket paths are length-limited
        self.tmux_socket, self.state = self.short / "tmux", self.short / "state"
        self.stub, self.service, self.emit = Stub(out), None, ""
        self.base_env = {"PATH": ":".join([str(out / "bin"), *(str(pathlib.Path(shutil.which(tool)).parent) for tool in ("node", harness_cli(harness))),
                                                  "/usr/bin", "/bin"]),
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

    def subscribers(self, harness):
        """The presenters relay's route table has for HARNESS."""
        common = {"role": "guard", "purpose": "addressed-delivery", "harnesses": [harness], "timeoutMs": 3000}
        rows = [{**common, "name": "notice-context", "kinds": ["before-tool"], "nativeEvents": ["PreToolUse"],
                 "argv": ["relay", "addressed", "context"], "privateFields": []}]
        if harness == "claude-code":
            rows.append({**common, "name": "notice-stop", "kinds": ["turn-end"], "nativeEvents": ["Stop"],
                         "argv": ["relay", "addressed", "stop", "--include-notices"]})
        path = self.out / f"subscribers-{harness}.json"
        path.write_text(json.dumps({"schema": 3, "searchPath": [str(self.out / "bin"), "/usr/bin", "/bin"], "subscribers": rows}) + "\n")
        return path

    def hooks(self, harness):
        hooks = {event: [{"command": f"{sys.executable} {shlex.quote(str(SELF))} hook {event}"}] for event in FIXTURE_EVENTS[harness]}
        if self.service:
            subscribers = self.subscribers(harness)
            for event in RELAY_EVENTS[harness]:
                hooks.setdefault(event, []).append({"command": shlex.join([shutil.which("node"), str(self.entry), "hook",
                    "--harness", harness, "--outer-ms", "60000", "--subscribers", str(subscribers), event])})
        return {event: [{**({"matcher": "*"} if "Tool" in event else {}),
                         "hooks": [{"type": "command", "timeout": 60, **row} for row in rows]}] for event, rows in hooks.items()}

    def settings(self):
        path = self.out / "settings.json"
        path.write_text(json.dumps({"permissions": {"allow": ["Bash"]}, "hooks": self.hooks("claude-code")}, indent=2) + "\n")
        return path

    def hook_env(self, name):
        return {"NOTICE_PROBE_LOG": str(self.out / "hooks.jsonl"), "NOTICE_PROBE_EMIT": self.emit, "NOTICE_PROBE_NAME": name}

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
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1", "CLAUDE_CODE_TMPDIR": str(self.short),
               **self.hook_env(name)}
        command = ["env", "-i", *(f"{k}={v}" for k, v in env.items()), shutil.which("claude"),
                   "--settings", str(self.settings()), "--strict-mcp-config", "--model", "claude-haiku-5-5",
                   "--permission-mode", "default",
                   *(["--resume", session_id] if resume else ["--session-id", session_id])]
        self.launch(name, command, "❯")

    def launch(self, name, command, prompt):
        started = self.tmux("new-session", "-d", "-s", name, "-x", "180", "-y", "50", "-c", str(self.out / "work"), shlex.join(command))
        if started.returncode:
            raise RuntimeError(f"tmux: {started.stderr}")
        wait_for(f"{name}'s prompt", lambda: f"\n{prompt}" in self.pane(name), limit=15)

    def codex_env(self, name):
        """The environment of NAME's Codex processes; the first call writes its home."""
        home = self.out / f"home-{name}"
        env = {**self.base_env, "HOME": str(home), "CODEX_HOME": str(home / ".codex"), "XDG_RUNTIME_DIR": str(home / "run"),
               "TERM": "xterm-256color", **self.hook_env(name)}
        if not home.exists():
            for path in (home / ".codex", home / "run"):
                path.mkdir(parents=True)
            quoted = json.dumps(str(self.out / "work"))
            (home / ".codex/config.toml").write_text(f"""model = "mock-model"
model_provider = "stub"
approval_policy = "never"
sandbox_mode = "danger-full-access"
cli_auth_credentials_store = "file"
thread_unload_delay_secs = 1
[projects.{quoted}]
trust_level = "trusted"
[model_providers.stub]
name = "stub"
base_url = "{self.stub.url(name)}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
supports_websockets = false
requires_openai_auth = false
[tui]
screen_reader_detection_done = true
show_tooltips = false
""")
            (home / ".codex/hooks.json").write_text(json.dumps({"hooks": self.hooks("codex")}, indent=2) + "\n")
        return env

    def codex(self, name, steps, server=None, resume=None):
        """Start an interactive Codex session, embedded or attached to SERVER's socket."""
        self.stub.steps.setdefault(name, []).extend(steps)
        env = self.codex_env(name)
        self.launch(name, ["env", "-i", *(f"{k}={v}" for k, v in env.items()), shutil.which("codex"), *(["resume", resume] if resume else []),
                           "--dangerously-bypass-hook-trust", "--no-alt-screen", *(["--remote", f"unix://{server}"] if server else ["--no-daemon"])], "›")

    def app_server(self, name):
        path = self.short / f"{name}.sock"
        with open(self.out / f"app-server-{name}.log", "w") as log:
            server = subprocess.Popen(["codex", "app-server", "--listen", f"unix://{path}"], env=self.codex_env(name), cwd=self.out / "work",
                                      stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        self.servers.append(server)
        wait_for("the app-server", lambda: os.path.lexists(path), limit=10)
        return path

    def codex_queue(self, name, thread, text, *flags):
        done = subprocess.run(["codex", "queue", "--thread", thread, "--message", text, *flags], env=self.codex_env(name),
                              cwd=self.out / "work", capture_output=True, text=True, timeout=15)
        return {"exit": done.returncode, "stdout": done.stdout.strip(), "stderr": done.stderr.strip()}

    def session_id(self, name):
        """The id a session's own hooks report."""
        found = lambda: [row["session"] for row in read_lines(self.out / "hooks.jsonl") if row["name"] == name]
        wait_for(f"{name}'s first hook", found)
        return found()[-1]

    def submit(self, name, text):
        self.tmux("send-keys", "-t", name, "-l", text)
        time.sleep(0.4)
        self.tmux("send-keys", "-t", name, "Enter")

    def requests(self, name, count):
        wait_for(f"{name}'s request {count}", lambda: self.stub.counts.get(name, 0) >= count)

    def stopped(self, name, count):
        wait_for(f"Stop {count} of {name}", lambda: sum(
            row["event"] == "Stop" and row["name"] == name for row in read_lines(self.out / "hooks.jsonl")) >= count)

    def check(self):
        """Errors in the scripted sessions; the sender's one call outlives the run by design."""
        return [error for name, steps in self.stub.steps.items() if name != "sender"
                for error in script_errors(name, self.stub.counts.get(name, 0), len(steps), self.stub.calls.get(name, []),
                                           (read_lines(self.out / f"requests-{name}.jsonl") or [{"body": {"input": []}}])[-1]["body"])]

    def mark(self, name):
        (self.out / "marks" / name).touch()

    def close(self):
        """Stop everything this run started. Returns the errors met, so that a session slow
        to exit costs neither the captures nor the rest of the cleanup."""
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a second TERM must not cut the cleanup short
        pids, errors = [int(pid) for pid in self.tmux("list-panes", "-a", "-F", "#{pane_pid}").stdout.split()], []
        alive = lambda: [pid for pid in pids if pathlib.Path("/proc", str(pid)).exists()]
        try:
            for name in self.tmux("list-sessions", "-F", "#{session_name}").stdout.split():
                (self.out / f"pane-{name}.txt").write_text(self.pane(name))
            self.tmux("kill-server")
            # A closing session still runs its SessionEnd hook, which writes the relay state directory.
            try:
                wait_for("the sessions to exit", lambda: not alive(), limit=10)
            except RuntimeError as error:
                errors.append(f"{error}; killed {alive()}")
                for pid in alive():
                    os.killpg(pid, signal.SIGKILL)  # a pane's process leads its own group
                wait_for("the killed sessions to go", lambda: not alive(), limit=5)
        finally:
            for process in [*self.servers, *([self.service] if self.service else [])]:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            # A killed app-server leaves its socket and lock in Codex's shared directory; ours is a link to it.
            for link in self.short.glob("*.sock"):
                for path in (os.path.realpath(link), f"{os.path.realpath(link)}.lock"):
                    pathlib.Path(path).unlink(missing_ok=True)
            self.stub.server.shutdown()
            shutil.rmtree(self.short)
        return errors


class AppServer:
    """A JSON-RPC client for a Codex app-server's Unix socket (WebSocket framing)."""

    def __init__(self, path):
        self.socket, self.next, self.replies = socket.socket(socket.AF_UNIX), 0, {}
        self.socket.connect(os.path.realpath(path))
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall(("GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                             f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n").encode())
        self.stream = self.socket.makefile("rb")
        status = self.stream.readline()
        if b" 101 " not in status:
            raise RuntimeError(f"app-server refused the WebSocket: {status!r}")
        while self.stream.readline().strip():
            pass
        threading.Thread(target=self.read, daemon=True).start()
        self.call("initialize", {"clientInfo": {"name": "notice-probe", "title": "notice-probe", "version": "0"},
                                 "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized"})

    def read(self):
        message = b""
        while len(head := self.stream.read(2)) == 2:
            size = head[1] & 127
            if size > 125:
                size = int.from_bytes(self.stream.read(2 if size == 126 else 8), "big")
            data = self.stream.read(size)
            if head[0] & 8:  # control frames
                continue
            message += data
            if head[0] & 128:
                value, message = json.loads(message), b""
                if "id" in value and "method" not in value:
                    self.replies[value["id"]] = value

    def send(self, value):
        data, mask = json.dumps(value).encode(), os.urandom(4)
        size = bytes([128 | len(data)]) if len(data) < 126 else bytes([254]) + len(data).to_bytes(2, "big")
        self.socket.sendall(b"\x81" + size + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))

    def call(self, method, params):
        self.next += 1
        number = self.next
        self.send({"id": number, "method": method, "params": params})
        wait_for(method, lambda: number in self.replies, limit=10)
        reply = self.replies[number]
        return {key: reply[key] for key in ("result", "error") if key in reply}

    def thread(self, thread):
        reply = self.call("thread/resume", {"threadId": thread})
        if "error" in reply:
            raise RuntimeError(f"thread/resume: {reply}")
        return reply["result"]["thread"]

    def steer(self, thread, turn, text):
        return self.call("turn/steer", {"threadId": thread, "expectedTurnId": turn, "input": [{"type": "text", "text": text}]})

    def inject(self, thread, text):
        return self.call("thread/inject_items", {"threadId": thread, "items": [
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": text}]}]})


# ---- cases ------------------------------------------------------------------------------------

def harness_cli(harness):
    return {"claude-code": "claude", "codex": "codex"}[harness]


def bash(command):
    return ("Bash", {"command": command, "description": "probe step"})


def shell(lab, command, succeeds=True):
    """A call of the shell tool of the harness under test."""
    command += f" && echo {OK_MARK}" if succeeds else ""
    return bash(command) if lab.harness == "claude-code" else ("exec_command", {"cmd": command, "yield_time_ms": 25000})


def start(lab, name, steps):
    """Start a session of the harness under test; a Claude Code session's id is chosen here."""
    if lab.harness == "codex":
        return lab.codex(name, steps)
    session = str(uuid.uuid4())
    lab.claude(name, session, steps)


def until(lab, mark):
    """A shell fragment that announces itself, then holds until the driver touches MARK."""
    base = shlex.quote(str(lab.out / "marks" / mark))
    return f"touch {base}.waiting; while [ ! -e {base} ]; do sleep 0.05; done"


def running(lab, mark):
    wait_for(f"the call holding on {mark}", (lab.out / "marks" / f"{mark}.waiting").exists)


def fixture_case(lab, case):
    lab.emit = ",".join(FIXTURE_CASES[lab.harness][case])
    calls = [shell(lab, "echo result-a"), shell(lab, "sleep 1; echo result-b"), shell(lab, "echo result-c; exit 3", succeeds=False)]
    again = case == "stop"
    start(lab, "recipient", [{"tools": calls}, {"text": "turn done"}, *([{"text": "turn done after the refusal"}] if again else [])])
    lab.submit("recipient", "probe concurrent calls")
    lab.stopped("recipient", 2 if again else 1)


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

    def submit(self, name, label):
        """Send a notice to session NAME of the harness under test."""
        now, notice = int(time.time() * 1000), str(uuid.uuid4())
        agent = lambda harness, session: {"kind": "agent", "agentId": f"{harness}:{session}"}
        path = self.box / f"{label}.json"
        path.write_text(json.dumps({"schema": 1, "id": notice, "kind": "notice", "correlationId": notice,
            "from": agent("claude-code", self.session), "to": agent(self.lab.harness, self.lab.session_id(name)), "createdAt": now,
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
    relay = shlex.quote(str(lab.out / "bin/relay"))
    pick = f"$({relay} addressed list --json | grep -o '\"id\":\"[0-9a-f-]*\"' | tail -1 | cut -d'\"' -f4)"
    return [{"tools": [shell(lab, f"{relay} addressed {verb} {pick} --json")]} for verb in ("get", "receive")]


def presenter_case(lab):
    busy = [{"tools": [shell(lab, until(lab, "go") + "; echo busy-done")]}, {"tools": [shell(lab, "echo next-call")]}]
    start(lab, "recipient", [*busy, *read_and_acknowledge(lab), {"text": "turn done"}])
    start(lab, "bystander", [*busy, {"text": "turn done"}])
    sender = Sender(lab)
    for name in ("recipient", "bystander"):
        lab.submit(name, "probe busy turn")
        lab.requests(name, 1)
    running(lab, "go")
    sender.submit("recipient", "midturn")
    lab.mark("go")
    lab.stopped("recipient", 1)
    lab.stopped("bystander", 1)
    sender.statuses()


def fallback_case(lab):
    start(lab, "recipient", [
        {"tools": [bash(until(lab, "one") + "; echo busy-one")]}, {"text": "turn one answer"},
        *read_and_acknowledge(lab), {"text": "turn one done"},
        {"tools": [bash(until(lab, "two") + "; echo busy-two")]}, {"tools": [bash("echo next-call")]},
        {"text": "turn two answer"}, {"text": "turn two done"}])
    sender = Sender(lab)
    for mark, stops in (("one", 2), ("two", 4)):
        lab.submit("recipient", f"probe turn {mark}")
        running(lab, mark)
        sender.submit("recipient", "stop-only" if mark == "one" else "ignored-midturn")
        lab.mark(mark)
        lab.stopped("recipient", stops)
        wait_for("an idle prompt", lambda: f"turn {mark} done" in lab.pane("recipient"))
    sender.statuses()


def replaced_case(lab):
    start(lab, "recipient", [{"text": "first process answer"}])
    lab.submit("recipient", "probe first process")
    lab.stopped("recipient", 1)
    recipient = lab.session_id("recipient")
    sender = Sender(lab)
    sender.submit("recipient", "old-process")
    lab.submit("recipient", "/exit")
    wait_for("the first process to exit", lambda: lab.tmux("has-session", "-t", "recipient").returncode != 0)
    steps = [{"tools": [shell(lab, "echo resumed-one")]}, {"tools": [shell(lab, "echo resumed-two")]}, {"text": "second process answer"}]
    if lab.harness == "codex":
        lab.codex("recipient", steps, resume=recipient)
    else:
        lab.claude("recipient", recipient, steps, resume=True)
    lab.submit("recipient", "probe second process")
    lab.stopped("recipient", 2)
    sender.statuses()


def child_case(lab):
    spawn = ("Agent", {"description": "probe child", "subagent_type": "general-purpose",
                       "prompt": f"{CHILD_MARK}: make the scripted calls."})
    lab.emit = "PostToolBatch"
    lab.stub.steps["recipient-child"] = [{"tools": [bash(until(lab, "go") + "; echo child-busy")]},
                                         {"tools": [bash("echo child-next")]}, {"text": "child done"}]
    start(lab, "recipient", [{"tools": [spawn]}, {"text": "waiting for the child"},
                             {"text": "woken by the child"}, {"text": "turn done"}])
    sender = Sender(lab)
    lab.submit("recipient", "probe child calls")
    running(lab, "go")
    lab.stopped("recipient", 1)  # subagents run in the background: the root's turn ends first
    sender.submit("recipient", "during-child")
    lab.mark("go")
    lab.stopped("recipient", 3)
    sender.statuses()


class Messages:
    """What a Codex message case sends from outside, each with its own nonce, and the reply."""

    def __init__(self, lab):
        self.lab, self.rows = lab, []

    def send(self, label, action):
        nonce, sent = f"PROBE-{label}-{uuid.uuid4().hex[:8]}", time.time()
        reply = action(nonce)
        self.rows.append({"label": label, "nonce": nonce, "sent": sent, "replied": time.time(), "reply": reply})
        (self.lab.out / "messages.json").write_text(json.dumps(self.rows, indent=2) + "\n")


def blocking_wait(body):
    """An empty write_stdin that waits longer than the command its session is running."""
    output = [row["text"] for row in blocks(body) if row["call"]][-1]
    return {"tools": [("write_stdin", {"session_id": int(re.search(r"session ID (\d+)", output)[1]), "chars": "", "yield_time_ms": 15000})]}


def wait_case(lab, route):
    embedded = route.endswith("-embedded")
    server = None if embedded else lab.app_server("recipient")
    lab.codex("recipient", [{"tools": [("exec_command", {"cmd": f"sleep 6; echo {OK_MARK}", "yield_time_ms": 500})]}, blocking_wait,
                            {"text": "answer after the wait"}, *([{"text": "queued turn answer"}] if "queue" in route else [])], server)
    lab.submit("recipient", "probe blocked wait")
    lab.requests("recipient", 2)
    time.sleep(0.5)  # the wait call is running
    thread, messages = lab.session_id("recipient"), Messages(lab)
    if "queue" in route:
        messages.send(route, lambda text: lab.codex_queue("recipient", thread, text, *([] if embedded else ["--remote", f"unix://{server}"])))
    else:
        client = AppServer(server)
        turn = client.thread(thread)["turns"][-1]["id"]
        messages.send(route, lambda text: client.steer(thread, turn, text) if route == "wait-steer" else client.inject(thread, text))
    lab.stopped("recipient", 2 if "queue" in route else 1)


def settled_case(lab):
    server = lab.app_server("recipient")
    lab.codex("recipient", [{"text": "first turn answer"}, {"tools": [shell(lab, until(lab, "go") + "; echo held")]},
                            {"text": "second turn answer"}], server)
    lab.submit("recipient", "probe first turn")
    lab.stopped("recipient", 1)
    thread, client, messages = lab.session_id("recipient"), AppServer(server), Messages(lab)
    wait_for("the turn to settle", lambda: client.thread(thread)["status"]["type"] == "idle")
    turn = client.thread(thread)["turns"][-1]["id"]
    messages.send("steer-ended-idle", lambda text: client.steer(thread, turn, text))
    messages.send("inject-idle", lambda text: client.inject(thread, text))
    time.sleep(2)  # long enough for a started turn to reach the stub
    lab.submit("recipient", "probe second turn")
    running(lab, "go")
    messages.send("steer-ended-busy", lambda text: client.steer(thread, turn, text))
    lab.mark("go")
    lab.stopped("recipient", 2)


def idle_queue_case(lab, embedded):
    server = None if embedded else lab.app_server("recipient")
    lab.codex("recipient", [{"text": "first turn answer"}, {"text": "queued turn answer"}], server)
    lab.submit("recipient", "probe first turn")
    lab.stopped("recipient", 1)
    time.sleep(1)
    Messages(lab).send("queue-idle", lambda text: lab.codex_queue("recipient", lab.session_id("recipient"), text,
                                                                  *([] if embedded else ["--remote", f"unix://{server}"])))
    lab.stopped("recipient", 2)


def unloaded_case(lab):
    server = lab.app_server("recipient")
    lab.codex("recipient", [{"text": "first turn answer"}, {"text": "queued turn answer"}, {"text": "queued turn answer"}], server)
    lab.submit("recipient", "probe first turn")
    lab.stopped("recipient", 1)
    thread, messages = lab.session_id("recipient"), Messages(lab)
    lab.submit("recipient", "/quit")
    wait_for("the TUI to exit", lambda: lab.tmux("has-session", "-t", "recipient").returncode != 0)
    client, remote = AppServer(server), ("--remote", f"unix://{server}")
    wait_for("the thread to unload", lambda: thread not in client.call("thread/loaded/list", {})["result"]["data"])
    messages.send("queue-unloaded", lambda text: lab.codex_queue("recipient", thread, text, *remote))
    time.sleep(3)
    messages.send("queue-resume-unloaded", lambda text: lab.codex_queue("recipient", thread, text, "--resume", *remote))
    lab.requests("recipient", 3)  # not Stop: the TUI's hook-trust flag left with it, so no hook runs here
    time.sleep(2)
    lab.servers[0].terminate()
    lab.servers[0].wait(timeout=10)
    messages.send("queue-resume-no-server", lambda text: lab.codex_queue("recipient", thread, text, "--resume"))
    time.sleep(2)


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
    result["hooks"] = [{"t": clock(row["t"]), "event": row["event"], "session": row["name"],
                        "agent_id": row["agent_id"], "tool_use_id": row["tool_use_id"], "stop_hook_active": row["stop_hook_active"],
                        "emitted": row["emitted"], "seen": {name: first for name in requests if (first := seen(name, row["nonce"]))}}
                       for row in hooks]
    result["requests"] = {name: [clock(row["t"]) for row in rows] for name, rows in requests.items()}
    result["tool_results"] = {name: tool_results(rows[-1]["body"]) for name, rows in requests.items() if rows}
    notices = out / "notices.json"
    result["notices"] = [{"label": row["label"], "id": row["id"], "submitted": clock(row["submitted"]),
                          "pointer_shown": {name: newly_shown(rows, f"{row['id']} from") for name, rows in requests.items()},
                          "pointer_first": {name: seen(name, f"{row['id']} from") for name in requests},
                          "status": row["status"]}
                         for row in (json.loads(notices.read_text()) if notices.exists() else [])]
    messages = out / "messages.json"
    result["messages"] = [{"label": row["label"], "sent": clock(row["sent"]), "replied": clock(row["replied"]), "reply": row["reply"],
                           "seen": seen("recipient", row["nonce"]) if requests else None} for row in (json.loads(messages.read_text()) if messages.exists() else [])]
    (out / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0


# ---- driver -----------------------------------------------------------------------------------

def isolated():
    """True when this process's network namespace holds only loopback."""
    return [line.split(":")[0].strip() for line in pathlib.Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]


CASES = {"presenter": presenter_case, "fallback": fallback_case, "replaced": replaced_case, "child": child_case,
         "settled": settled_case, "unloaded": unloaded_case,
         "idle-queue": lambda lab: idle_queue_case(lab, False), "idle-queue-embedded": lambda lab: idle_queue_case(lab, True),
         **{case: lambda lab, route=case: wait_case(lab, route) for case in MESSAGE_CASES["codex"] if case.startswith("wait-")}}


def run(harness, case, out):
    if harness not in FIXTURE_CASES or case not in (*FIXTURE_CASES[harness], *RELAY_CASES[harness], *MESSAGE_CASES[harness]):
        raise SystemExit(f"unknown harness or case: {harness} {case}")
    if not isolated():
        inner = f"ip link set lo up && exec {shlex.join([sys.executable, str(SELF), 'run', harness, case, out])}"
        os.execvp("unshare", ["unshare", "--map-current-user", "--keep-caps", "--net", "/bin/sh", "-c", inner])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # unwinds through lab.close()
    out = pathlib.Path(out).resolve()
    os.umask(0o077)  # relay refuses a subscriber file others can read
    out.mkdir(parents=True)
    printed = subprocess.run([harness_cli(harness), "--version"], capture_output=True, text=True, check=True, timeout=20,
                             env={"PATH": os.environ["PATH"], "HOME": str(out)}).stdout
    version = re.search(r"\d+\.\d+\.\d+", printed)[0]
    started, lab, failure = time.time(), Lab(out, harness), None
    try:
        if case in RELAY_CASES[harness]:
            lab.start_relay()
        if case in FIXTURE_CASES[harness]:
            fixture_case(lab, case)
        else:
            CASES[case](lab)
    except RuntimeError as error:
        failure = str(error)
    finally:
        slow = lab.close()
    problems = [*([failure] if failure else lab.check()), *slow]
    relay = json.loads((lab.entry.parent.parent / "package.json").read_text())["version"] if lab.service else None
    (out / "run.json").write_text(json.dumps({"harness": harness, "case": case, "version": version, "relay": relay, "started": started,
        "seconds": round(time.time() - started, 1), "errors": [*lab.stub.errors, *problems]}, indent=2) + "\n")
    report(out)
    if lab.stub.errors or problems:
        print(f"notice-context-probe: {'; '.join([*lab.stub.errors, *problems])} (captures in {out})", file=sys.stderr)
        return 1
    return 0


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
