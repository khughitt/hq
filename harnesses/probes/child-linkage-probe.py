#!/usr/bin/env python3
"""Probe which parent-session signals survive into a `claude -p` or `codex exec` child
launched from a parent harness's shell tool (Claude Code Bash, Codex exec_command), for the
capability facts shell-tool-session-env and shell-child-keeps-launcher-env in
facts/capabilities.toml. The turn-pause hook links such a child to its launcher's root by
these signals (tools/turn_pause/link.py): the child's environment, its /proc ancestry, and
the environment of each ancestor process it can read.

  probe.py hook <log> <tag> <event>
      A hook. Reads the payload on stdin and appends one JSON line to <log>: the payload's
      identity keys, every environment variable name, the values of the linkage-relevant
      names (secret-looking ones only as "<set>"), the pid namespace, and the ancestry
      chain with each ancestor's linkage-relevant environment. On UserPromptSubmit in a
      child (tag starts with "child") it blocks the prompt, so the child makes no model
      call.
  probe.py child <claude|codex> <out-dir>
      Launch one child from the calling shell, inheriting its environment except: API keys
      removed (named in the log), HOME and CLAUDE_CONFIG_DIR / CODEX_HOME pointed at
      temporary directories under <out-dir>. The launcher logs its own snapshot first.
      PROBE_ENV=clean launches with a named environment only, as `env -i NAMES...` gives.
      With PROBE_TURN_PAUSE set to a tools/turn-pause entry, the child's UserPromptSubmit
      runs that entry before the blocking hook, against the state directory the caller's
      XDG_STATE_HOME names: an end-to-end check of the linkage with no model call. Point
      XDG_STATE_HOME at a temporary directory, never the live state.
  probe.py parent-codex <out-dir> <command>
      Run a Codex parent (`codex exec`, workspace-write sandbox) in a temporary CODEX_HOME
      whose auth.json is a symlink to the live login (never a copy), with this hook on its
      own events, and ask it to run <command> once with exec_command.
  probe.py summarize <log>
"""
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

SELF = pathlib.Path(__file__).resolve()
RELEVANT = re.compile(r"^(CLAUDE|CODEX|HQ_|RELAY|TASKS_|TURN_PAUSE|AI_AGENT|AGENT_PROFILE|HOSTKIT|PROBE_)")
SECRET = re.compile(r"(TOKEN|KEY|SECRET|PASS|AUTH|COOKIE)", re.I)
STRIP = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY")
PAYLOAD_KEYS = ("hook_event_name", "session_id", "agent_id", "agent_type", "transcript_path", "cwd",
                "model", "source", "turn_id", "permission_mode")
CHILD_PROMPT = "probe child: this prompt is blocked by a hook before any model call."
CODEX_MODEL = "gpt-6.2-astra"


def relevant(env):
    return {k: ("<set>" if SECRET.search(k) else v) for k, v in sorted(env.items()) if RELEVANT.match(k)}


def read_environ(pid):
    try:
        raw = pathlib.Path(f"/proc/{pid}/environ").read_bytes()
    except OSError as error:
        return {"_unreadable": type(error).__name__}
    env = {}
    for item in raw.split(b"\0"):
        if b"=" in item:
            key, _, value = item.partition(b"=")
            env[key.decode(errors="replace")] = value.decode(errors="replace")
    return relevant(env)


def ancestry(start):
    chain, pid = [], start
    while pid and pid > 0:
        try:
            stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
        except OSError as error:
            chain.append({"pid": pid, "_unreadable": type(error).__name__})
            break
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        ppid = int(stat[stat.rindex(")") + 2:].split()[1])
        try:
            argv = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            argv = [a.decode(errors="replace")[:80] for a in argv if a][:4]
        except OSError:
            argv = None
        chain.append({"pid": pid, "ppid": ppid, "comm": comm, "argv": argv, "env": read_environ(pid)})
        pid = ppid
    return chain


def snapshot():
    status = pathlib.Path("/proc/self/status").read_text()
    nspid = next((line.split(":", 1)[1].split() for line in status.splitlines() if line.startswith("NSpid")), None)
    return {"t": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "pid": os.getpid(), "pidns": os.readlink("/proc/self/ns/pid"), "nspid": nspid,
            "env_names": sorted(os.environ), "env": relevant(os.environ), "ancestry": ancestry(os.getpid())}


def append(log, record):
    with open(log, "a") as handle:
        handle.write(json.dumps(record) + "\n")


def hook(log, tag, event):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {}
    record = {"tag": tag, "event": event, "payload": {k: payload[k] for k in PAYLOAD_KEYS if k in payload},
              "payload_keys": sorted(payload), **snapshot()}
    append(log, record)
    if event == "UserPromptSubmit" and tag.startswith("child"):
        print(json.dumps({"decision": "block", "reason": "probe: blocked before any model call"}))


def hook_command(log, tag, event):
    return f"python3 {SELF} hook {log} {tag} {event}"


def child(kind, out):
    out = pathlib.Path(out).resolve()
    root = out / f"child-{kind}"
    for sub in ("home", "work", "conf"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    log = out / "hooks.jsonl"
    tag = f"child-{kind}"
    env = dict(os.environ)
    if os.environ.get("PROBE_ENV") == "clean":  # a named environment, as `env -i NAMES...` launches give
        env = {k: os.environ[k] for k in ("PATH", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "XDG_RUNTIME_DIR",
                                          "WORK_ROOT") if k in os.environ}
    removed = [k for k in STRIP if env.pop(k, None) is not None]
    env["HOME"] = str(root / "home")
    events = ["SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"]
    entry = os.environ.get("PROBE_TURN_PAUSE")
    if entry:
        if not os.environ.get("XDG_STATE_HOME"):
            raise SystemExit("PROBE_TURN_PAUSE needs XDG_STATE_HOME set to a temporary state directory")
        env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"]

    def commands(event):
        """The probe hook, after the turn-pause entry under test on the prompt event."""
        first = []
        if entry and event == "UserPromptSubmit":
            harness = "claude-code" if kind == "claude" else "codex"
            first = [{"type": "command", "command": f"{entry} --harness {harness} {event}", "timeout": 30}]
        return first + [{"type": "command", "command": hook_command(log, tag, event), "timeout": 30}]

    if kind == "claude":
        env["CLAUDE_CONFIG_DIR"] = str(root / "conf")
        hooks = {e: [{"hooks": commands(e)}] for e in events}
        settings = root / "settings.json"
        settings.write_text(json.dumps({"hooks": hooks}, indent=2))
        command = ["claude", "-p", CHILD_PROMPT, "--model", "claude-haiku-5-5", "--output-format", "stream-json",
                   "--verbose", "--setting-sources", "project", "--strict-mcp-config", "--settings", str(settings)]
    else:
        env["CODEX_HOME"] = str(root / "conf")
        (root / "conf" / "config.toml").write_text(
            f'model = "{CODEX_MODEL}"\nmodel_reasoning_effort = "low"\napproval_policy = "never"\n'
            'sandbox_mode = "workspace-write"\n\n[features]\nhooks = true\n')
        hooks = {e: [{"hooks": commands(e)}] for e in events if e != "SessionEnd"}
        (root / "conf" / "hooks.json").write_text(json.dumps({"hooks": hooks}, indent=2))
        if os.environ.get("PROBE_CODEX_AUTH") == "link":
            link = root / "conf" / "auth.json"
            if not link.is_symlink():
                link.symlink_to(pathlib.Path(os.path.expanduser("~/.codex/auth.json")).resolve())
        command = ["codex", "exec", "--json", "--skip-git-repo-check", "--dangerously-bypass-hook-trust",
                   "-C", str(root / "work"), CHILD_PROMPT]
    append(log, {"tag": f"launcher-{kind}", "event": "launch", "removed": removed, "command": command[:3],
                 **snapshot()})
    start = time.time()
    try:
        done = subprocess.run(command, cwd=root / "work", env=env, capture_output=True, text=True, timeout=180,
                              stdin=subprocess.DEVNULL)
        stdout, stderr, code = done.stdout, done.stderr, done.returncode
    except subprocess.TimeoutExpired as expired:
        stdout = (expired.stdout or b"").decode(errors="replace") if isinstance(expired.stdout, bytes) else expired.stdout or ""
        stderr = (expired.stderr or b"").decode(errors="replace") if isinstance(expired.stderr, bytes) else expired.stderr or ""
        code = "timeout"
    (root / "stdout.jsonl").write_text(stdout)
    (root / "stderr.txt").write_text(stderr)
    append(log, {"tag": f"launcher-{kind}", "event": "exit", "code": code, "wall_s": round(time.time() - start, 1)})
    print(f"child {kind}: exit {code}")


def parent_codex(out, command):
    out = pathlib.Path(out).resolve()
    home = out / "parent-codex"
    for sub in ("conf", "home"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    log = out / "hooks.jsonl"
    live_policy = 'set = { TASKS_FORMAT = "json", TASKS_AGENT = "codex", PYTEST_XDIST_AUTO_NUM_WORKERS = "4" }'
    (home / "conf" / "config.toml").write_text(
        f'model = "{CODEX_MODEL}"\nmodel_reasoning_effort = "low"\napproval_policy = "never"\n'
        f'sandbox_mode = "workspace-write"\n\n[shell_environment_policy]\n{live_policy}\n\n'
        "[features]\nhooks = true\nshell_snapshot = true\n")
    events = ["SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"]
    hooks = {}
    for e in events:
        entry = {"hooks": [{"type": "command", "command": hook_command(log, "parent-codex", e), "timeout": 30}]}
        if e == "PreToolUse":
            entry["matcher"] = "*"
        hooks[e] = [entry]
    (home / "conf" / "hooks.json").write_text(json.dumps({"hooks": hooks}, indent=2))
    live = pathlib.Path(os.path.expanduser("~/.codex/auth.json")).resolve()
    link = home / "conf" / "auth.json"
    if not link.is_symlink():
        link.symlink_to(live)
    env = dict(os.environ)
    for k in STRIP:
        env.pop(k, None)
    env["CODEX_HOME"] = str(home / "conf")
    prompt = (f"Run this exact shell command once with exec_command (it may take up to a few minutes), "
              f"then reply with the single word DONE. Do nothing else.\n\n{command}")
    start = time.time()
    done = subprocess.run(["codex", "exec", "--json", "--skip-git-repo-check", "--dangerously-bypass-hook-trust",
                           "-s", "workspace-write", "-C", str(out), prompt], cwd=out, env=env, capture_output=True,
                          text=True, timeout=900, stdin=subprocess.DEVNULL)
    (home / "exec.jsonl").write_text(done.stdout)
    (home / "stderr.txt").write_text(done.stderr)
    auth = "symlink intact" if link.is_symlink() else "NOT A SYMLINK"
    if not link.is_symlink() and link.exists():
        shutil.copyfile(link, live)
        os.chmod(live, 0o600)
        link.unlink()
        auth = "REPLACED: Codex wrote a regular auth.json; copied over the live file"
    append(log, {"tag": "parent-codex", "event": "exit", "code": done.returncode,
                 "wall_s": round(time.time() - start, 1), "auth": auth})
    print(f"parent codex: exit {done.returncode}; auth {auth}")


def summarize(log):
    for line in pathlib.Path(log).read_text().splitlines():
        r = json.loads(line)
        if r["event"] in ("exit",):
            print(r["tag"], "exit", r.get("code"), r.get("wall_s"), r.get("auth", ""))
            continue
        chain = " < ".join(f"{a.get('comm', '?')}:{a['pid']}" for a in r.get("ancestry", []))
        print(f"{r['tag']} {r['event']} sid={r.get('payload', {}).get('session_id')} pidns={r.get('pidns')} "
              f"nspid={r.get('nspid')}")
        print("  env:", json.dumps(r.get("env")))
        print("  ancestry:", chain)


if __name__ == "__main__":
    verb = sys.argv[1]
    if verb == "hook":
        hook(*sys.argv[2:5])
    elif verb == "child":
        child(sys.argv[2], sys.argv[3])
    elif verb == "parent-codex":
        parent_codex(sys.argv[2], sys.argv[3])
    elif verb == "summarize":
        summarize(sys.argv[2])
    else:
        raise SystemExit(f"unknown verb {verb}")
