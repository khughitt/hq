"""Prepare and exercise one side inside its disposable mount, PID and network namespaces."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread

ROOT = Path.home().parent
HOME = ROOT / "home"
SYNC = HOME / "d"
CWD = SYNC / "demo"
HQ = SYNC / "hq"
CONFIG = HOME / ".config"
CASE = json.loads((ROOT / "request.json").read_bytes())
# bwrap may set PWD. Launch children only with these named, fixture-owned values.
ENV = {name: os.environ[name] for name in (
    "HOME", "PATH", "LANG", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
if not all(Path(ENV[name]).is_relative_to(ROOT) for name in ENV if name not in {"PATH", "LANG", "GIT_CONFIG_NOSYSTEM"}):
    raise ValueError("fixture environment escaped its root")


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)


def git(repo, *args):
    res = subprocess.run(["/usr/bin/git", "-C", repo, *args], env=ENV, text=True, capture_output=True)
    if res.returncode:
        raise ValueError(f"fixture git {args}: {res.stderr}")
    return res.stdout.strip()


def initialize(repo):
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    if (Path(git(repo, "rev-parse", "--show-toplevel")) != repo
            or not Path(git(repo, "rev-parse", "--absolute-git-dir")).is_relative_to(repo)):
        raise ValueError(f"wrong Git repository: {repo}")


def prepare():
    home_kind = ".codex-work" if CASE["home"] == "codex-work" else ".codex"
    transcript = HOME / (".claude/projects/fixture/session.jsonl" if CASE["harness"] == "claude-code"
                         else f"{home_kind}/sessions/rollout.jsonl")
    payload = dict(CASE["payload"], cwd=str(CWD), transcript_path=str(transcript))
    write(ROOT / "payload.json", json.dumps(payload))
    write(ROOT / "environment.json", json.dumps(ENV))
    write(HOME / ".gitconfig", "[user]\n name = Fixture\n email = replay@example.invalid\n")
    projects = ["demo", "lore", "ops"]
    for project in projects:
        initialize(SYNC / project)
    records = HOME / "records"
    initialize(records)
    registry = "[projects]\n" + "".join(f'{p} = "{SYNC/p}"\n' for p in projects)
    registry += "[records]\n" + "".join(f'{p} = "{records/p}"\n' for p in projects)
    write(CONFIG / "tasks/projects.toml", registry)
    for project in projects:
        write(records / project / "tasks/.config.toml",
              f'prefix = "{project}"\nprofile = "personal"\nstage = "pre-release"\n'
              f'[checkout]\nkind = "detached"\npath = "{SYNC / project}"\n')
    private = "\n".join(f'[profile.{p}]\ngh_account="fixture"\ngit_identity="Fixture <replay@example.invalid>"'
                        for p in ("personal", "external", "work"))
    write(records / "lore/profiles.toml", "invalid [" if CASE["case"] == "profile-unresolved" else private)
    write(SYNC / "lore/fragment.txt", "fixture instructions\n")
    write(SYNC / "lore/delivered.txt", "old\n" if CASE["case"] == "stale-lore-fragment" else "fixture instructions\n")
    write(CONFIG / "hostkit/config.toml", f'[storage]\nsync_root="{SYNC}"\nanchor_name=".fixture-anchor"\n'
                                        '[sync]\nignore_xattr="user.fixture.ignore"\n')
    write(CWD / "tracked", "fixture\n")
    git(CWD, "add", "tracked")
    git(CWD, "commit", "-qm", "fixture")
    if CASE["case"] == "index-needing-repair":
        (CWD / ".git/index").unlink()
    if CASE["case"] == "project-halted":
        res = subprocess.run(
            [ROOT / "owners/tasks", "add", "Fixture halt", "--tag", "halt",
             "--size", "xs", "--complexity", "low", "--process", "direct", "-p", "0"],
            cwd=CWD, env=ENV, text=True, capture_output=True,
        )
        if res.returncode:
            raise ValueError(f"fixture tasks add: {res.stderr or res.stdout}")
    if "refresh" in CASE["selected"].values():
        # agy replaced its settings link with a regular file; the refresh heals it into local/.
        initialize(HQ)
        app, config = HOME / ".gemini/antigravity-cli", HOME / ".gemini/config"
        write(HQ / "links.toml", '[harness.agy]\nhome = "~/.gemini/antigravity-cli"\nadopt = ["settings.json"]\n'
                                 'anchors = ["~/.gemini/config/skills.json"]\n[harness.agy.links]\n'
                                 '"settings.json" = "local/harnesses/agy/settings.json"\n\n'
                                 '[harness.agy-config]\nhome = "~/.gemini/config"\n[harness.agy-config.links]\n'
                                 '"skills.json" = "harnesses/agy/skills.json"\n')
        write(HQ / "harnesses/agy/skills.json", "{}\n")
        write(HQ / ".gitignore", "local/\n")
        git(HQ, "add", "links.toml", "harnesses", ".gitignore")
        git(HQ, "commit", "-qm", "fixture")
        write(HQ / "local/harnesses/agy/settings.json", "{}\n")
        config.mkdir(parents=True)
        (config / "skills.json").symlink_to(HQ / "harnesses/agy/skills.json")
        write(app / "settings.json", '{"model":"fixture-pick"}\n')
    if "capture" in CASE["selected"].values():
        (SYNC / "thoughts").mkdir()
        write(CONFIG / "mindful/runtime.json", json.dumps({"dataRoot": str(SYNC / "thoughts"), "port": 3331}))
    return {}


class Queue(BaseHTTPRequestHandler):
    def do_POST(self):
        op = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/api/op" or op != {"kind": "triage.queue", "limit": 0}:
            self.send_error(400)
            return
        full = CASE["case"] == "capture-queue-nonempty"
        data = json.dumps({"result": {"pending": 2 if full else 0, "changed": 0,
                                      "oldestCapturedAt": "2026-01-01T00:00:00Z" if full else None,
                                      "rows": []}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def invoke(argv, payload):
    return subprocess.run(argv, input=payload, cwd=CWD, env=ENV, text=True, capture_output=True, timeout=65)


def observation(policy, context, success, diagnostic):
    value = {"context": context}
    if policy == "index":
        stage = git(CWD, "ls-files", "--stage", "tracked")
        success = success and bool(stage) and not git(CWD, "diff", "--cached", "--name-only")
        value["staged"] = stage
        if CASE["case"] == "index-needing-repair":
            success = success and "rebuilt" in context
    if policy == "refresh":
        link = HOME / ".gemini/antigravity-cli/settings.json"
        value["linked"] = link.is_symlink()
        value["settings"] = (HQ / "local/harnesses/agy/settings.json").read_text()
        success = success and value["linked"] and "fixture-pick" in value["settings"]
    if policy == "capture":
        if CASE["case"] == "capture-queue-nonempty":
            success = success and "2 awaiting triage" in context
        else:
            success = success and context == ""
    if policy == "profile":
        success = success and context.startswith("profile: ")
        success = success and (context.startswith("profile: unresolved") == (CASE["case"] == "profile-unresolved"))
    if policy == "stale":
        success = success and bool(context) == (CASE["case"] == "stale-lore-fragment")
    if policy == "halt":
        if CASE["case"] == "project-halted":
            success = success and context.startswith("halt: demo is under stop-work halt ") and "(Fixture halt)" in context
        else:
            success = success and context == ""
    return {"ok": bool(success), "value": value, "diagnostic": diagnostic}


def exercise(side):
    payload = (ROOT / "payload.json").read_text()
    if side == "native":
        answers = {}
        commands = {"profile": SYNC / "lore/hooks/claude-profile", "capture": SYNC / "ops/hooks/capture-notice",
                    "stale": SYNC / "ops/hooks/claude-sessionstart", "index": SYNC / "ops/hooks/claude-sessionstart",
                    "halt": SYNC / "ops/hooks/claude-sessionstart",
                    "refresh": HQ / ".githooks/harness-state-refresh"}
        by_command = {}
        for policy in CASE["policies"]:
            command = commands[policy]
            if command not in by_command:
                by_command[command] = invoke([command], payload)
            result = by_command[command]
            context = result.stdout
            if policy in {"stale", "index", "halt"}:
                # The composite donor emits distinct stale, halt and index lines.
                if policy == "index":
                    pieces = [line for line in context.splitlines(keepends=True) if line.startswith("index:")]
                elif policy == "halt":
                    pieces = [line for line in context.splitlines(keepends=True) if line.startswith(("halt:", "tasks:"))]
                else:
                    pieces = [line for line in context.splitlines(keepends=True)
                              if not line.startswith(("index:", "halt:", "tasks:"))]
                context = "".join(pieces)
            if policy in {"capture", "index"}:
                context = context.removesuffix("\n")
            answers[policy] = observation(policy, context, result.returncode == 0 and not result.stderr, result.stderr)
        return answers
    (ROOT / "relay-started").touch()
    result = invoke(["/usr/bin/node", str(Path(sys.argv[2]) / "bin/relay.js"), "hook", "--harness", CASE["harness"],
                     "--outer-ms", str(CASE["budget"]), "--subscribers", str(ROOT / "candidate/subscribers.json"),
                     CASE["event"]], payload)
    problems = [s for s in result.stderr.splitlines() if not s.startswith(("SESSION_HANDLE_UNAVAILABLE:", "PROCESS_UNAVAILABLE:"))]
    failures = {}
    global_errors = []
    composition_errors = []
    selected = CASE["selected"]
    config = json.loads((ROOT / "candidate/subscribers.json").read_bytes())
    forwarding_observers = {s["name"] for s in config["subscribers"]
                            if s["name"] in selected and s["role"] == "observer" and not s.get("privateFields")}
    for diagnostic in problems:
        prefix, _, detail = diagnostic.partition(": ")
        name = detail.partition(" ")[0]
        if prefix in {"NOTICE_FAILED", "NOTICE_DROPPED", "SUBSCRIBER_FAILED", "SUBSCRIBER_SKIPPED",
                      "ADDRESSED_DELIVERY_FAILED"} and name in selected:
            failures[name] = diagnostic
        elif prefix == "registry" and detail:
            # Publication follows notice collection. Its failure can accompany a delivered reply.
            composition_errors.append(diagnostic)
        elif prefix in forwarding_observers and detail:
            if prefix in failures:
                failures[prefix] += "\n" + diagnostic
            else:
                composition_errors.append(diagnostic)
        else:
            global_errors.append(diagnostic)
    if result.returncode or global_errors:
        diagnostic = f"relay exit {result.returncode}: {result.stderr} native reply: {result.stdout}"
        return {p: {"ok": False, "value": None, "diagnostic": diagnostic} for p in CASE["policies"]}
    reply = json.loads(result.stdout) if result.stdout else {}
    delivered = reply.get("hookSpecificOutput", {}).get("additionalContext", "")
    observed = ROOT / "observations.jsonl"
    records = [json.loads(line) for line in observed.read_text().splitlines()] if observed.exists() else []
    # A combined reply must contain the exact contribution of each observed notice in order.
    # The runtime owns validation, parsing failures and overflow diagnostics.
    notice_policies = {"profile", "capture", "index", "stale", "halt"}
    contributions = []
    for item in records:
        if (item["subscriber"] not in failures and item["stdout"] and item["status"] == 0
                and selected[item["subscriber"]] in notice_policies):
            reply_context = json.loads(item["stdout"]).get("context")
            if reply_context:
                contributions.append(reply_context)
    delivered_ok = delivered == "\n".join(contributions)
    if delivered:
        delivered_ok = delivered_ok and reply["hookSpecificOutput"]["hookEventName"] == CASE["event"]
    answers = {}
    composition_errors.extend(msg for name, msg in failures.items() if selected[name] not in CASE["policies"])
    if composition_errors:
        answers["_composition"] = composition_errors
    for policy in CASE["policies"]:
        policy_failures = [msg for name, msg in failures.items() if selected[name] == policy]
        if policy_failures:
            answers[policy] = {"ok": False, "value": None, "diagnostic": "\n".join(policy_failures)}
            continue
        hits = [r for r in records if CASE["selected"][r["subscriber"]] == policy]
        success = len(hits) == 1 and hits[0]["status"] == 0
        context = ""
        if len(hits) == 1 and hits[0]["stdout"] and policy != "refresh":
            context = json.loads(hits[0]["stdout"]).get("context", "")
        answers[policy] = observation(policy, context, success and delivered_ok,
                                      result.stderr + (f"native reply: {result.stdout}" if not success or not delivered_ok else ""))
    return answers


def main(action):
    if action == "prepare":
        return prepare()
    elif "capture" in CASE["selected"].values():
        # Each bwrap invocation owns its loopback device and fixed native API port.
        with HTTPServer(("127.0.0.1", 3331), Queue) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                return exercise(action)
            finally:
                server.shutdown()
                thread.join()
    else:
        return exercise(action)


if __name__ == "__main__":
    namespace = os.readlink("/proc/self/ns/pid")
    if namespace == sys.argv[3] or os.readlink("/proc/1/ns/pid") != namespace:
        raise ValueError("replay requires a private PID namespace and its own proc filesystem")
    print(json.dumps(main(sys.argv[1])))
