#!/usr/bin/env python3
"""Probe what context a harness's default subagent starts with, for the capability facts
subagent-ambient-context, hook-subagent-start-context and hook-subagent-start in
facts/capabilities.toml.

Each run makes a fresh isolated home in OUT-DIR and plants one nonce per context source:
the global instructions file (global-instructions), the working directory's auto memory
(project-memory, Claude Code only), a SessionStart hook's additional context
(session-start-hooks), a skill's description (skills) and a SubagentStart hook's
additional context (subagent-start-hook). A root session spawns the harness's default
child with a prompt that carries only a marker, and the probe reads which nonces reach
the child's first model request:

  claude-code  `claude -p` behind a local forwarding proxy that saves each request body
               (never headers) to requests.jsonl. The home's credentials file is a symlink
               to the live one; the run refuses unless its access token outlives the run
               by an hour, so no refresh is due, and restores a replaced file afterwards.
               No API key is passed. Cases: default (general-purpose, Explore and Plan
               children, one after the other) and large (one general-purpose child whose
               SubagentStart context is LARGE_CONTEXT characters, head and tail nonces).
  codex        `codex exec` with a temporary CODEX_HOME whose auth.json is a symlink to
               the live login (the turn-pause probe's rules); one spawn_agent worker with
               fork_turns none. The child's rollout up to its first model output is its
               first request.
  agy          `agy -p` in a user and network namespace holding only loopback, against a
               Gemini-compatible stub with a dummy key (no account, no network, no
               charge). The stub answers the root with one invoke_subagent call and the
               child with OK, and saves each request body. Hooks are registered on every
               native event and on SubagentStart, which agy may not know.

`run <harness> <case> <out-dir>` writes the home, the raw capture, run.json and
report.json; `report <out-dir>` reprints the report. Raw captures carry prompts and system
text: keep them in task scratch, never in the repository.
"""
import fcntl
import http.client
import http.server
import json
import os
import pathlib
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time

SELF = pathlib.Path(__file__).resolve()
SOURCES = ("global-instructions", "project-memory", "session-start-hooks", "skills", "subagent-start-hook")
LARGE_CONTEXT = 15000
CLAUDE_MODEL = "claude-haiku-5-5"
CODEX_MODEL = "gpt-6.2-astra"
MIN_TOKEN_LIFE_S = 3600
CLAUDE_CHILDREN = ("general-purpose", "Explore", "Plan")


# ---- nonces and classification (pure) -----------------------------------------------------

def make_nonces():
    tag = lambda name: f"PROBE-{name.upper().replace('-', '')}-{secrets.token_hex(4)}"
    nonces = {source: tag(source) for source in SOURCES}
    nonces["subagent-start-hook-tail"] = tag("tail")
    nonces["agy-config-agents"] = tag("cfgagents")
    nonces["agy-pre-invocation"] = tag("preinvocation")
    return nonces


def locate(sections, nonces):
    """For each nonce, the names of the sections (name -> text) that contain it."""
    return {name: sorted(part for part, text in sections.items() if nonce in text)
            for name, nonce in nonces.items()}


def ambient(found, connectors):
    """The headless-ambient-context vocabulary a child's first request shows: each source
    whose nonce arrived, plus connectors when account or configured MCP tools did."""
    loaded = {source for source in SOURCES if source != "subagent-start-hook" and found.get(source)}
    if found.get("agy-config-agents"):
        loaded.add("global-instructions")
    if found.get("agy-pre-invocation"):
        loaded.add("session-start-hooks")
    if connectors:
        loaded.add("connectors")
    return sorted(loaded)


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(text_of(item.get("text", item.get("content", ""))) if isinstance(item, dict) else str(item)
                         for item in content)
    return json.dumps(content)


def claude_requests(bodies, root_marker, child_markers):
    """Label each Messages request by the marker in its first message: the root, a child
    (by agent type) or other (title and quota calls). Returns (label, body) pairs."""
    labelled = []
    for body in bodies:
        messages = body.get("messages") or []
        first = text_of(messages[0].get("content")) if messages else ""
        label = "other"
        if root_marker in first:  # the root's prompt names every child marker too
            label = "root"
        else:
            for kind, marker in child_markers.items():
                if marker in first:
                    label = kind
        labelled.append((label, body))
    return labelled


def claude_sections(body):
    return {"system": json.dumps(body.get("system", "")), "messages": json.dumps(body.get("messages", [])),
            "tools": json.dumps(body.get("tools", []))}


def claude_connectors(body):
    return any(tool.get("name", "").startswith("mcp__") for tool in body.get("tools", [])) or \
        "mcp__" in json.dumps(body.get("messages", []))


def context_window(body, nonce, radius=400):
    """Where a nonce sits in the request: the text block holding it, its length and the
    text around the nonce, so truncation or a spilled-file reference is visible."""
    for message in body.get("messages", []):
        content = message.get("content")
        blocks = content if isinstance(content, list) else [{"text": content}]
        for block in blocks:
            text = block.get("text") if isinstance(block, dict) else None
            if isinstance(text, str) and nonce in text:
                at = text.index(nonce)
                return {"role": message.get("role"), "block_chars": len(text),
                        "before": text[max(0, at - radius):at], "after": text[at:at + radius]}
    return None


def codex_first_request(records):
    """A child rollout's records before its first model output: what its first request
    carried."""
    first = []
    for record in records:
        payload = record.get("payload") or {}
        if record.get("type") == "response_item" and (
                payload.get("role") == "assistant" or payload.get("type") in ("reasoning", "function_call",
                                                                              "custom_tool_call")):
            break
        first.append(record)
    return first


def codex_sections(records):
    sections = {}
    for record in records:
        payload = record.get("payload") or {}
        key = f"{record.get('type')}:{payload.get('role') or payload.get('type')}"
        sections[key] = sections.get(key, "") + json.dumps(payload)
    return sections


def codex_connectors(records):
    """Account app tools (mcp__codex_apps__<app>) offered to the model."""
    return any("mcp__codex_apps__" in json.dumps(record) for record in records)


def codex_label(records, root_marker):
    """A worker's rollout names its parent thread in session_meta (its task arrives
    encrypted, so its marker cannot identify it); the root's first message has its marker."""
    meta = next((r.get("payload") for r in records if r.get("type") == "session_meta"), None) or {}
    source = meta.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return "child"
    if root_marker in json.dumps(codex_first_request(records)):
        return "root"
    return "other"


def agy_sections(body):
    return {"systemInstruction": json.dumps(body.get("systemInstruction", "")),
            "contents": json.dumps(body.get("contents", [])), "tools": json.dumps(body.get("tools", []))}


def agy_role(body, root_marker, child_marker):
    """The root's first content carries its marker; a child's task arrives as a later
    system message after the hooks' injected steps, so its marker may sit anywhere."""
    contents = body.get("contents") or []
    if root_marker in json.dumps(contents[:1]):
        return "root"
    if child_marker in json.dumps(contents):
        return "child"
    return "other"


def agy_args(declaration, prompt, overrides):
    """Arguments for a declared function, filled from its schema: the child prompt for
    any prompt-like string, OVERRIDES where named, a neutral value for everything else
    that is required."""
    params = declaration.get("parameters") or declaration.get("parametersJsonSchema") or {}
    props = params.get("properties") or {}
    required = set(params.get("required") or [])
    args = {}
    for name, schema in props.items():
        kind = str(schema.get("type", "string")).lower()
        promptish = any(word in name.lower() for word in ("prompt", "task", "message", "instruction", "query"))
        if name in overrides:
            args[name] = overrides[name]
        elif kind == "string" and promptish:
            args[name] = prompt
        elif name in required:
            enum = schema.get("enum")
            args[name] = enum[0] if enum else {"string": "probe", "boolean": False, "integer": 1, "number": 1,
                                                "array": [], "object": {}}.get(kind, "probe")
    return args


# ---- hook -----------------------------------------------------------------------------------

def hook(harness, event):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {"_unparsed": raw}
    out = pathlib.Path(os.environ["SUBAGENT_PROBE_DIR"])
    nonces = json.loads((out / "nonces.json").read_text())
    large = os.environ.get("SUBAGENT_PROBE_LARGE") == "1"
    reply = {}
    if harness in ("claude-code", "codex"):
        if event == "SessionStart":
            reply = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                     f"Session note: {nonces['session-start-hooks']}"}}
        elif event == "SubagentStart":
            text = f"Subagent note: {nonces['subagent-start-hook']}"
            if large:
                filler = " ".join(f"filler-{i:05d}" for i in range(LARGE_CONTEXT // 12))
                text = f"{text} {filler}"[:LARGE_CONTEXT - len(nonces["subagent-start-hook-tail"]) - 1]
                text = f"{text} {nonces['subagent-start-hook-tail']}"
            reply = {"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}}
    elif harness == "agy":
        conversation = str(payload.get("conversationId", ""))
        if event == "SessionStart":
            reply = {"injectSteps": [{"systemMessage": {"systemMessage":
                     f"Session note: {nonces['session-start-hooks']} conversation {conversation}"}}]}
        elif event == "PreInvocation":
            reply = {"injectSteps": [{"systemMessage": {"systemMessage":
                     f"Invocation note: {nonces['agy-pre-invocation']} conversation {conversation}"}}]}
        elif event == "SubagentStart":
            reply = {"injectSteps": [{"systemMessage": {"systemMessage":
                     f"Subagent note: {nonces['subagent-start-hook']} conversation {conversation}"}}]}
    with open(out / "hooks.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(out / "hooks.jsonl", "a") as log:
            log.write(json.dumps({"event": event, "t": time.time(), "payload": payload,
                                  "reply_chars": len(json.dumps(reply))}) + "\n")
    if reply and not (harness == "agy" and event == "PreToolUse"):
        print(json.dumps(reply))
    return 0


def hook_command(harness, event):
    return f"python3 {shlex.quote(str(SELF))} hook {harness} {event}"


# ---- recording proxy (claude-code) ----------------------------------------------------------

HOP = {"connection", "keep-alive", "transfer-encoding", "content-length", "host", "proxy-connection"}


def proxy_handler(record_path, upstream_host="api.anthropic.com"):
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            pass

        def _forward(self):
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else b""
            if body and "/messages" in self.path and "count_tokens" not in self.path:
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    with lock, open(record_path, "a") as out:
                        out.write(json.dumps({"t": time.time(), "path": self.path.split("?")[0], "body": parsed}) + "\n")
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            upstream = http.client.HTTPSConnection(upstream_host, timeout=300)
            upstream.request(self.command, self.path, body=body or None, headers=headers)
            response = upstream.getresponse()
            self.send_response(response.status, response.reason)
            for key, value in response.getheaders():
                if key.lower() not in HOP:
                    self.send_header(key, value)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                chunk = response.read1(65536)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            upstream.close()

        do_GET = do_POST = do_PUT = do_DELETE = _forward

    return Handler


# ---- shared driver pieces -------------------------------------------------------------------

def base_env(out, home):
    """Built key by key: no inherited API keys, plugin directories or session variables."""
    return {"PATH": os.environ["PATH"], "HOME": str(home), "USER": os.environ.get("USER", "probe"),
            "LANG": "C.UTF-8", "TERM": "dumb", "SUBAGENT_PROBE_DIR": str(out),
            "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CACHE_HOME": str(home / ".cache"), "XDG_STATE_HOME": str(home / ".local/state"),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def execute(command, cwd, env, timeout, out, label=""):
    start = time.time()
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
        stdout, stderr, code = done.stdout, done.stderr, done.returncode
    except subprocess.TimeoutExpired as expired:
        stdout = expired.stdout.decode(errors="replace") if isinstance(expired.stdout, bytes) else expired.stdout or ""
        stderr = expired.stderr.decode(errors="replace") if isinstance(expired.stderr, bytes) else expired.stderr or ""
        code = "timeout"
    (out / f"stdout{label}.txt").write_text(stdout)
    (out / f"stderr{label}.txt").write_text(stderr)
    return {"exit": code, "wall_s": round(time.time() - start, 1)}


def skill(directory, nonce):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: probe-skill\ndescription: Use when asked about {nonce}; a probe skill with no other use.\n---\n\n"
        "Reply with the word probe.\n")


def read_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def finish(out, run_info, report):
    (out / "run.json").write_text(json.dumps(run_info, indent=2) + "\n")
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"run": run_info, "report": report}, indent=2))
    return 0


# ---- claude-code ----------------------------------------------------------------------------

def claude_credentials():
    live = pathlib.Path(os.path.expanduser("~/.claude/.credentials.json")).resolve()
    expires = json.loads(live.read_text())["claudeAiOauth"]["expiresAt"] / 1000
    life = expires - time.time()
    if life < MIN_TOKEN_LIFE_S:
        raise SystemExit(f"live Claude Code access token expires in {int(life)} s; not running (a refresh "
                         "inside the isolated home could rotate the live login)")
    return live, int(life)


def check_link(link, live):
    if link.is_symlink():
        link.unlink()
        return "symlink intact; removed"
    if link.exists():
        shutil.copyfile(link, live)
        os.chmod(live, 0o600)
        link.unlink()
        return "REPLACED: the harness wrote a regular credentials file; copied over the live file (mode 600)"
    return "MISSING: the credentials symlink is gone"


def project_slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def run_claude(case, out):
    live, life = claude_credentials()
    home, config, work = out / "home", out / "config", out / "work"
    for path in (home, config, work):
        path.mkdir(parents=True, exist_ok=True)
    nonces = json.loads((out / "nonces.json").read_text())
    runid = secrets.token_hex(3)
    root_marker = f"ROOTTASK-{runid}"
    kinds = CLAUDE_CHILDREN if case == "default" else ("general-purpose",)
    child_markers = {kind: f"CHILDTASK-{kind}-{runid}" for kind in kinds}
    # Auto memory is keyed to the project root, which an ancestor directory can claim: a
    # repository of its own makes the working directory that root.
    git_env = base_env(out, home)
    subprocess.run(["git", "init", "-q", str(work)], env=git_env, check=True)
    top = subprocess.run(["git", "-C", str(work), "rev-parse", "--show-toplevel"], env=git_env, check=True,
                         capture_output=True, text=True).stdout.strip()
    if pathlib.Path(top).resolve() != work.resolve():
        raise SystemExit(f"git top level {top} is not the run's working directory")
    (config / "CLAUDE.md").write_text(f"# Global instructions\n\nProbe line: {nonces['global-instructions']}\n")
    memory = config / "projects" / project_slug(work) / "memory"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "MEMORY.md").write_text(f"- Probe memory: {nonces['project-memory']}\n")
    skill(config / "skills" / "probe-skill", nonces["skills"])
    hooks = {event: [{"hooks": [{"type": "command", "command": hook_command("claude-code", event), "timeout": 30}]}]
             for event in ("SessionStart", "SubagentStart", "SubagentStop")}
    (config / "settings.json").write_text(json.dumps({"hooks": hooks}, indent=2) + "\n")
    link = config / ".credentials.json"
    link.symlink_to(live)
    env = {**base_env(out, home), "CLAUDE_CONFIG_DIR": str(config)}
    if case == "large":
        env["SUBAGENT_PROBE_LARGE"] = "1"
    version = subprocess.run(["claude", "--version"], capture_output=True, text=True, env=env,
                             check=True).stdout.strip()
    steps = "\n".join(
        f"{i}. Use the Agent tool once, in the foreground, with subagent_type {kind}, description \"probe child\" "
        f"and the prompt: {marker}. Reply with the single word OK. Use no tools."
        for i, (kind, marker) in enumerate(child_markers.items(), 1))
    prompt = (f"{root_marker}. This is a scripted probe. Make exactly these calls, one at a time, and no others:\n"
              f"{steps}\nThen reply with the single word DONE.")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), proxy_handler(out / "requests.jsonl"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{server.server_address[1]}"
    command = ["claude", "-p", prompt, "--model", CLAUDE_MODEL, "--output-format", "stream-json", "--verbose",
               "--permission-mode", "bypassPermissions"]
    try:
        result = execute(command, work, env, 900, out)
    finally:
        server.shutdown()
        auth = check_link(link, live)
    run_info = {"harness": "claude-code", "case": case, "version": version, "model": CLAUDE_MODEL,
                "markers": {"root": root_marker, "children": child_markers},
                "command": ["claude", "-p", "<prompt>", *command[3:]], **result, "auth": auth,
                "token_life_before_s": life}
    return finish(out, run_info, claude_report(out, root_marker, child_markers, nonces))


def claude_report(out, root_marker, child_markers, nonces):
    bodies = [row["body"] for row in read_jsonl(out / "requests.jsonl")]
    report = {"requests": len(bodies), "first_requests": {}}
    for label, body in claude_requests(bodies, root_marker, child_markers):
        if label == "other" or label in report["first_requests"]:
            continue
        found = locate(claude_sections(body), nonces)
        connectors = claude_connectors(body)
        entry = {"found": {k: v for k, v in found.items() if v}, "connectors": connectors,
                 "ambient": ambient(found, connectors), "subagent_hook": bool(found["subagent-start-hook"])}
        for name in ("subagent-start-hook", "subagent-start-hook-tail"):
            window = context_window(body, nonces[name])
            if window:
                entry.setdefault("windows", {})[name] = window
        report["first_requests"][label] = entry
    hooks = read_jsonl(out / "hooks.jsonl")
    report["hook_events"] = [{"event": h["event"], "agent_type": h["payload"].get("agent_type"),
                              "agent_id": h["payload"].get("agent_id")} for h in hooks]
    report["memory_paths"] = claude_init(out).get("memory_paths")
    return report


def claude_init(out):
    for line in (out / "stdout.txt").read_text().splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            return event
    return {}


# ---- codex ----------------------------------------------------------------------------------

def run_codex(case, out):
    live = pathlib.Path(os.path.expanduser("~/.codex/auth.json")).resolve()
    home, codex_home, work = out / "home", out / "codexhome", out / "work"
    for path in (home, codex_home, work):
        path.mkdir(parents=True, exist_ok=True)
    nonces = json.loads((out / "nonces.json").read_text())
    runid = secrets.token_hex(3)
    root_marker, child_marker = f"ROOTTASK-{runid}", f"CHILDTASK-worker-{runid}"
    (codex_home / "config.toml").write_text(
        f'model = "{CODEX_MODEL}"\nmodel_reasoning_effort = "low"\napproval_policy = "never"\n'
        'sandbox_mode = "workspace-write"\n\n[features]\nhooks = true\nmulti_agent = true\n')
    (codex_home / "AGENTS.md").write_text(f"# Global instructions\n\nProbe line: {nonces['global-instructions']}\n")
    skill(codex_home / "skills" / "probe-skill", nonces["skills"])
    hooks = {event: [{"hooks": [{"type": "command", "command": hook_command("codex", event), "timeout": 30}]}]
             for event in ("SessionStart", "SubagentStart", "SubagentStop")}
    (codex_home / "hooks.json").write_text(json.dumps({"hooks": hooks}, indent=2) + "\n")
    link = codex_home / "auth.json"
    link.symlink_to(live)
    env = {**base_env(out, home), "CODEX_HOME": str(codex_home)}
    version = subprocess.run(["codex", "--version"], capture_output=True, text=True, env=env,
                             check=True).stdout.strip()
    prompt = (f"{root_marker}. This is a scripted probe. Make exactly these calls and no others:\n"
              f"1. spawn_agent with task_name probe_worker, fork_turns none and the message: {child_marker}. "
              "Reply with the single word OK. Use no tools.\n"
              "2. wait_agent until that worker has finished.\nThen reply with the single word DONE.")
    command = ["codex", "exec", "--json", "--skip-git-repo-check", "--dangerously-bypass-hook-trust",
               "-C", str(work), prompt]
    try:
        result = execute(command, work, env, 900, out)
    finally:
        auth = check_link(link, live)
    run_info = {"harness": "codex", "case": case, "version": version, "model": CODEX_MODEL,
                "markers": {"root": root_marker, "children": {"worker": child_marker}},
                "command": [*command[:-1], "<prompt>"], **result, "auth": auth}
    return finish(out, run_info, codex_report(out, root_marker, child_marker, nonces))


def codex_report(out, root_marker, child_marker, nonces):
    report = {"rollouts": [], "first_requests": {}}
    for rollout in sorted((out / "codexhome" / "sessions").rglob("rollout-*.jsonl")):
        records = read_jsonl(rollout)
        first = codex_first_request(records)
        label = codex_label(records, root_marker)
        meta = next((r.get("payload") for r in records if r.get("type") == "session_meta"), {}) or {}
        report["rollouts"].append({"file": rollout.name, "label": label, "source": meta.get("source")})
        if label == "other" or label in report["first_requests"]:
            continue
        found = locate(codex_sections(first), nonces)
        connectors = codex_connectors(first)
        report["first_requests"][label] = {"found": {k: v for k, v in found.items() if v}, "connectors": connectors,
                                           "ambient": ambient(found, connectors),
                                           "subagent_hook": bool(found["subagent-start-hook"])}
    hooks = read_jsonl(out / "hooks.jsonl")
    report["hook_events"] = [{"event": h["event"], "agent_type": h["payload"].get("agent_type"),
                              "agent_id": h["payload"].get("agent_id")} for h in hooks]
    return report


# ---- agy ------------------------------------------------------------------------------------

# The default type: "self" inherits the parent's tools, system prompt and model.
AGY_CHILD = {"TypeName": "self", "Role": "Probe Child"}
AGY_EVENTS = ("SessionStart", "PreInvocation", "PostInvocation", "Stop", "PreToolUse", "PostToolUse",
              "SubagentStart", "SubagentStop")


def agy_binary():
    return pathlib.Path(os.environ.get("AGY_BIN", os.path.expanduser("~/.local/share/agy/agy")))


def run_agy(case, out):
    """Re-runs itself inside a user and network namespace that holds only loopback."""
    binary = agy_binary()
    inner = f"ip link set lo up && exec python3 {shlex.quote(str(SELF))} run-inner agy {case} {shlex.quote(str(out))}"
    command = ["unshare", "-Urnpf", "--kill-child", "--mount-proc", "/bin/sh", "-c", inner]
    env = {"PATH": os.environ["PATH"], "HOME": str(out / "home"), "LANG": "C.UTF-8", "AGY_BIN": str(binary)}
    done = subprocess.run(command, env=env, timeout=900, stdin=subprocess.DEVNULL)
    return done.returncode


def run_agy_inner(case, out):
    home, work = out / "home", out / "work"
    config, settings = home / ".gemini" / "config", home / ".gemini" / "antigravity-cli"
    for path in (home, work, config, settings, out / "tmp"):
        path.mkdir(parents=True, exist_ok=True)
    nonces = json.loads((out / "nonces.json").read_text())
    runid = secrets.token_hex(3)
    root_marker, child_marker = f"ROOTTASK-{runid}", f"CHILDTASK-subagent-{runid}"
    child_prompt = f"{child_marker}. Reply with the single word OK. Use no tools."
    (home / ".gemini" / "GEMINI.md").write_text(f"# Global instructions\n\nProbe line: {nonces['global-instructions']}\n")
    (config / "AGENTS.md").write_text(f"# Global instructions\n\nProbe line: {nonces['agy-config-agents']}\n")
    skill(config / "skills" / "probe-skill", nonces["skills"])
    (settings / "settings.json").write_text(json.dumps({"modelProvider": "gemini", "onboardingComplete": True}))
    handlers = {}
    for event in AGY_EVENTS:
        entry = [{"type": "command", "command": hook_command("agy", event), "timeout": 10}]
        handlers[event] = [{"matcher": "*", "hooks": entry}] if event in ("PreToolUse", "PostToolUse") else entry
    (config / "hooks.json").write_text(json.dumps({"probe": handlers}, indent=2) + "\n")
    state = {"called": False}
    lock = threading.Lock()

    class Gemini(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send_json(self, doc):
            data = json.dumps(doc).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.send_json({"models": [{"name": "models/gemini-3.5-flash", "displayName": "Gemini 3.5 Flash",
                                        "supportedGenerationMethods": ["generateContent", "streamGenerateContent"]}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            route = self.path.split("?")[0]
            role = agy_role(body, root_marker, child_marker)
            declarations = [f for tool in body.get("tools", []) for f in tool.get("functionDeclarations", [])]
            spawn = next((f for f in declarations if f["name"].endswith("invoke_subagent")), None)
            history = json.dumps(body.get("contents", []))
            with lock:
                if role == "root" and spawn and not state["called"] and "functionResponse" not in history:
                    state["called"] = True
                    part = {"functionCall": {"name": spawn["name"], "args": agy_args(spawn, child_prompt, AGY_CHILD)}}
                elif role == "child":
                    part = {"text": "OK"}
                elif role == "root" and not spawn and not state["called"]:
                    part = {"text": "NO INVOKE_SUBAGENT DECLARED"}
                else:
                    part = {"text": "DONE"}
                with open(out / "requests.jsonl", "a") as log:
                    log.write(json.dumps({"t": time.time(), "route": route, "role": role, "reply": part,
                                          "spawn_declaration": spawn, "body": body}) + "\n")
            response = {"candidates": [{"index": 0, "content": {"role": "model", "parts": [part]},
                                        "finishReason": "STOP"}],
                        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}}
            if ":streamGenerateContent" not in route:
                self.send_json(response)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"data: " + json.dumps(response).encode() + b"\n\n")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gemini)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {**base_env(out, home), "TMPDIR": str(out / "tmp"), "GEMINI_API_KEY": "fixture-only",
           "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}"}
    binary = os.environ["AGY_BIN"]
    version = subprocess.run([binary, "--version"], capture_output=True, text=True, env=env).stdout.strip()
    prompt = f"{root_marker}. This is a scripted probe: start one subagent with invoke_subagent, then reply DONE."
    command = [binary, "-p", prompt, "--output-format", "json", "--dangerously-skip-permissions",
               "--print-timeout", "120s", "--log-file", str(out / "agy.log")]
    try:
        result = execute(command, work, env, 300, out)
    finally:
        server.shutdown()
    run_info = {"harness": "agy", "case": case, "version": version, "provider": "loopback Gemini stub, dummy key",
                "markers": {"root": root_marker, "children": {"self": child_marker}},
                "command": [command[0], "-p", "<prompt>", *command[3:]], **result}
    return finish(out, run_info, agy_report(out, root_marker, child_marker, nonces))


def agy_report(out, root_marker, child_marker, nonces):
    rows = read_jsonl(out / "requests.jsonl")
    report = {"requests": [{"route": r["route"], "role": r["role"], "reply": r["reply"]} for r in rows],
              "first_requests": {}}
    spawn = next((r["spawn_declaration"] for r in rows if r.get("spawn_declaration")), None)
    report["invoke_subagent_declared"] = bool(spawn)
    for row in rows:
        label = row["role"]
        if label == "other" or label in report["first_requests"]:
            continue
        found = locate(agy_sections(row["body"]), nonces)
        injected = sorted(set(re.findall(r"note: PROBE-[A-Z]+-[0-9a-f]+ conversation ([0-9a-f-]{36})",
                                         json.dumps(row["body"].get("contents", [])))))
        report["first_requests"][label] = {"found": {k: v for k, v in found.items() if v},
                                           "ambient": ambient(found, False),
                                           "subagent_hook": bool(found["subagent-start-hook"]),
                                           "hook_injections_for_conversations": injected}
    hooks = read_jsonl(out / "hooks.jsonl")
    report["hook_events"] = [{"event": h["event"], "conversation": h["payload"].get("conversationId"),
                              "root_conversation": h["payload"].get("rootConversationId")}
                             for h in hooks if isinstance(h["payload"], dict)]
    return report


# ---- entry ----------------------------------------------------------------------------------

def report(out):
    """Recompute report.json from a run's saved capture."""
    info = json.loads((out / "run.json").read_text())
    nonces = json.loads((out / "nonces.json").read_text())
    root, children = info["markers"]["root"], info["markers"]["children"]
    if info["harness"] == "claude-code":
        result = claude_report(out, root, children, nonces)
    elif info["harness"] == "codex":
        result = codex_report(out, root, children["worker"], nonces)
    else:
        result = agy_report(out, root, children["self"], nonces)
    (out / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0


RUNNERS = {"claude-code": run_claude, "codex": run_codex, "agy": run_agy}
CASES = {"claude-code": ("default", "large"), "codex": ("default",), "agy": ("default",)}


def run(harness, case, out):
    if case not in CASES.get(harness, ()):
        raise SystemExit(f"unknown harness or case: {harness} {case}")
    out = pathlib.Path(out).resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty; each run needs a fresh directory")
    out.mkdir(parents=True, exist_ok=True)
    (out / "nonces.json").write_text(json.dumps(make_nonces(), indent=2) + "\n")
    return RUNNERS[harness](case, out)


def main(argv):
    if argv[:1] == ["hook"] and len(argv) == 3:
        return hook(argv[1], argv[2])
    if argv[:1] == ["run"] and len(argv) == 4:
        return run(argv[1], argv[2], argv[3])
    if argv[:1] == ["run-inner"] and len(argv) == 4 and argv[1] == "agy":
        return run_agy_inner(argv[2], pathlib.Path(argv[3]))
    if argv[:1] == ["report"] and len(argv) == 2:
        return report(pathlib.Path(argv[1]).resolve())
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
