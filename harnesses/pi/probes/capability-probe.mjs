// Probe the pinned Pi CLI's shell, skill-loading and controller-wake behaviour over RPC
// against a scripted loopback Anthropic fixture, a synthetic key and disposable state.
// Prints one JSON line per case with its verdict and portable observations; scratch paths
// are written as <scratch>. Any failed expectation exits nonzero.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const SCRIPT = fileURLToPath(import.meta.url);
const MODEL = { provider: "anthropic", modelId: "claude-haiku-5-5" };
const FAKE_KEY = "loopback-probe-key";
const DEADLINE_MS = 15_000;
const SKILL = "probe-skill";
const SKILL_FIRST = "SKILL-FIRST-LINE";
const SKILL_END = "SKILL-END-MARKER";
const SKILL_LINES = 1500;
const WAKE_DELAY_S = 2;
const WAKE_WATCH_MS = 10_000;
const SHELL_COMMAND = 'echo "argv0=$0 bash=${BASH_VERSION:-} zsh=${ZSH_VERSION:-}"; echo ===';

function runIsolated() {
  const pin = join(dirname(SCRIPT), "..");
  const manifest = JSON.parse(readFileSync(join(pin, "package.json"), "utf8"));
  const version = manifest.dependencies["@earendil-works/pi-coding-agent"];
  const install = resolve(process.env.PI_INSTALL_ROOT ?? join(homedir(), ".local/share/pi"), version);
  const cli = join(install, "node_modules", ".bin", "pi");
  assert(existsSync(cli), `Pi ${version} is missing at ${install}. Run just pi-install first.`);
  assert(
    readFileSync(join(install, "package-lock.json")).equals(readFileSync(join(pin, "package-lock.json"))),
    "Installed Pi lock differs from the checkout. Run just pi-install first.",
  );
  assert(existsSync("/bin/bash") && existsSync("/bin/zsh"), "The shell cases need /bin/bash and /bin/zsh.");

  const scratch = realpathSync(mkdtempSync(join(tmpdir(), "pi-capability-probe-")));
  try {
    mkdirSync(join(scratch, "tmp"));
    const result = spawnSync("bwrap", [
      "--unshare-net", "--unshare-pid", "--die-with-parent",
      "--ro-bind", "/", "/", "--bind", scratch, scratch, "--dev", "/dev", "--proc", "/proc",
      "--chdir", scratch, "--", process.execPath, SCRIPT, "run", cli, version,
    ], {
      // SHELL names zsh so the default case shows whether pi's bash tool follows it.
      env: { PATH: process.env.PATH, HOME: scratch, LANG: "C.UTF-8", SHELL: "/bin/zsh", TMPDIR: join(scratch, "tmp") },
      stdio: "inherit",
      timeout: 180_000,
      killSignal: "SIGKILL",
    });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(`Isolated probe exited with ${result.signal ?? result.status}`);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

async function waitFor(label, predicate, deadline = DEADLINE_MS) {
  const until = Date.now() + deadline;
  while (Date.now() < until) {
    const value = await predicate();
    if (value) return value;
    await delay(15);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

function startPi(cli, args, cwd, agentDir) {
  const child = spawn(process.execPath, [
    cli, "--mode", "rpc", "--provider", MODEL.provider, "--model", MODEL.modelId,
    "--thinking", "off", "--no-extensions", "--no-prompt-templates", "--no-mcp", "--no-approve",
    "--no-context-files", "--session-dir", join(cwd, "sessions"), ...args,
  ], {
    cwd,
    env: {
      PATH: process.env.PATH, HOME: process.env.HOME, LANG: "C.UTF-8", SHELL: process.env.SHELL,
      TMPDIR: process.env.TMPDIR, PI_CODING_AGENT_DIR: agentDir, PI_OFFLINE: "1", PI_TELEMETRY: "0",
      PI_SKIP_VERSION_CHECK: "1",
    },
    stdio: ["pipe", "pipe", "inherit"],
  });
  const events = [];
  let exited;
  let parseError;
  createInterface({ input: child.stdout }).on("line", (line) => {
    try {
      events.push({ at: Date.now(), msg: JSON.parse(line) });
    } catch (error) {
      parseError = new Error(`Invalid pi RPC JSON: ${line}`, { cause: error });
    }
  });
  const closed = once(child, "close").then(([code, signal]) => (exited = { code, signal }));
  closed.catch((error) => { parseError = error; });
  child.stdin.on("error", (error) => { parseError = error; });
  const read = (label, predicate) => waitFor(label, () => {
    if (parseError) throw parseError;
    const found = events.find(({ msg }) => predicate(msg));
    if (found) return found;
    if (exited) throw new Error(`pi exited before ${label}: ${JSON.stringify(exited)}`);
    return undefined;
  });
  return {
    events,
    async prompt(id, message) {
      child.stdin.write(`${JSON.stringify({ id, type: "prompt", message })}\n`);
      const reply = await read(`${id} response`, (msg) => msg.type === "response" && msg.id === id);
      assert.equal(reply.msg.success, true, JSON.stringify(reply.msg));
      return read(`${id} settlement`, (msg) => msg.type === "agent_settled");
    },
    async finish() {
      child.stdin.end();
      const result = await closed;
      if (parseError) throw parseError;
      assert.deepEqual(result, { code: 0, signal: null });
    },
    async cleanup() {
      if (!exited) child.kill("SIGKILL");
      await closed;
    },
  };
}

// Serves scripted replies; `reply(body, index)` returns { text } or { tool, input }. Requests are
// recorded whole so a case can inspect the system prompt, user messages and tool results.
async function withAnthropic(reply, probe) {
  const calls = [];
  let failure;
  const server = createServer(async (req, res) => {
    try {
      const url = new URL(req.url, "http://127.0.0.1");
      assert.equal(req.method, "POST");
      assert.equal(url.pathname, "/v1/messages");
      assert.equal(req.headers["x-api-key"], FAKE_KEY);
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const body = JSON.parse(Buffer.concat(chunks));
      const index = calls.push({ at: Date.now(), body }) - 1;
      const next = reply(body, index);
      res.writeHead(200, { "content-type": "text/event-stream" });
      const emit = (type, fields = {}) => res.write(`event: ${type}\ndata: ${JSON.stringify({ type, ...fields })}\n\n`);
      emit("message_start", {
        message: {
          type: "message", id: `msg_probe_${index}`, role: "assistant", model: body.model,
          content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: 10, output_tokens: 1 },
        },
      });
      if (next.tool) {
        assert(body.tools?.some((tool) => tool.name === next.tool), `Pi did not advertise ${next.tool}`);
        emit("content_block_start", {
          index: 0, content_block: { type: "tool_use", id: `toolu_probe_${index}`, name: next.tool, input: {} },
        });
        emit("content_block_delta", {
          index: 0, delta: { type: "input_json_delta", partial_json: JSON.stringify(next.input) },
        });
      } else {
        emit("content_block_start", { index: 0, content_block: { type: "text", text: "" } });
        emit("content_block_delta", { index: 0, delta: { type: "text_delta", text: next.text } });
      }
      emit("content_block_stop", { index: 0 });
      emit("message_delta", {
        delta: { stop_reason: next.tool ? "tool_use" : "end_turn", stop_sequence: null },
        usage: { output_tokens: 5 },
      });
      emit("message_stop");
      res.end();
    } catch (error) {
      failure ??= error;
      if (res.headersSent) res.destroy();
      else res.writeHead(400).end();
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    await probe(`http://127.0.0.1:${server.address().port}`, calls);
  } catch (error) {
    throw failure ?? error;
  } finally {
    server.closeAllConnections();
    await new Promise((done) => server.close(done));
  }
  if (failure) throw failure;
}

const blocksText = (content) => (typeof content === "string" ? content
  : content.map((block) => (block.type === "text" ? block.text
    : block.type === "tool_result" ? blocksText(block.content ?? "") : "")).join(""));
const systemText = (body) => blocksText(body.system ?? "");
const firstUserText = (body) => blocksText(body.messages.find((msg) => msg.role === "user").content);
const lastToolResult = (body) => {
  const result = body.messages.filter((msg) => Array.isArray(msg.content)).flatMap((msg) => msg.content)
    .findLast((block) => block.type === "tool_result");
  assert(result, `Request carries no tool_result: ${JSON.stringify(body.messages.map((msg) => msg.role))}`);
  return blocksText(result.content ?? "");
};

let scratchRoot;
const portable = (value) => JSON.parse(JSON.stringify(value).replaceAll(scratchRoot, "<scratch>"));
function say(name, verdict, observed) {
  console.log(JSON.stringify(portable({ case: name, verdict, observed })));
}

function makeCase(name) {
  const cwd = resolve(name);
  const agentDir = join(cwd, "agent");
  mkdirSync(join(cwd, "sessions"), { recursive: true });
  mkdirSync(agentDir);
  return { cwd, agentDir };
}

function writeModels(agentDir, url) {
  writeFileSync(join(agentDir, "models.json"), JSON.stringify({
    providers: { anthropic: { baseUrl: url, apiKey: FAKE_KEY } },
  }));
}

function writeSkill(dir) {
  const lines = [SKILL_FIRST];
  for (let i = 1; i < SKILL_LINES - 1; i += 1) lines.push(`line ${String(i).padStart(5, "0")} ${"x".repeat(32)}`);
  lines.push(SKILL_END);
  const body = `---\nname: ${SKILL}\ndescription: Synthetic skill larger than pi's 50 KB tool output cap.\n---\n${lines.join("\n")}\n`;
  const file = join(dir, SKILL, "SKILL.md");
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, body);
  return { file, bytes: statSync(file).size, lines: SKILL_LINES };
}

async function probeShell(cli, name, settings) {
  const { cwd, agentDir } = makeCase(name);
  if (settings) writeFileSync(join(agentDir, "settings.json"), JSON.stringify(settings));
  let output;
  await withAnthropic((_body, index) => (index === 0
    ? { tool: "bash", input: { command: SHELL_COMMAND } }
    : { text: "done" }), async (url, calls) => {
    writeModels(agentDir, url);
    const pi = startPi(cli, [], cwd, agentDir);
    try {
      await pi.prompt("shell", "Run the shell check.");
      assert.equal(calls.length, 2);
      output = lastToolResult(calls[1].body);
      await pi.finish();
    } finally {
      await pi.cleanup();
    }
  });
  const ran = /zsh=\S/.test(output) ? "zsh" : /bash=\S/.test(output) ? "bash" : "unknown";
  return {
    ran, argv0: output.match(/^argv0=(\S*)/m)?.[1] ?? null, output, settings: settings ?? null,
    env_shell: process.env.SHELL,
    unquoted_equals_echoed: /^===$/m.test(output),
  };
}

async function probeSkills(cli, name, { args = [], prompt, readWith, explicitSkill = false }) {
  const { cwd, agentDir } = makeCase(name);
  // Discovered from the agent directory, or passed with --skill when explicitSkill is set.
  const skill = writeSkill(explicitSkill ? join(cwd, "explicit-skills") : join(agentDir, "skills"));
  const extra = explicitSkill ? ["--skill", join(cwd, "explicit-skills", SKILL)] : [];
  const observed = { args: [...args, ...(explicitSkill ? ["--skill", "<skill-dir>"] : [])], skill_bytes: skill.bytes, skill_lines: skill.lines };
  await withAnthropic((_body, index) => {
    if (index === 0 && readWith === "read") return { tool: "read", input: { path: skill.file } };
    if (index === 0 && readWith === "bash") return { tool: "bash", input: { command: `cat ${skill.file}` } };
    return { text: "done" };
  }, async (url, calls) => {
    writeModels(agentDir, url);
    const pi = startPi(cli, [...args, ...extra], cwd, agentDir);
    try {
      await pi.prompt("skills", prompt);
      const first = calls[0].body;
      const system = systemText(first);
      observed.tools = first.tools.map((tool) => tool.name).sort();
      observed.catalog = system.includes("<available_skills>");
      observed.catalog_lists_skill = system.includes(`<name>${SKILL}</name>`);
      observed.catalog_instruction = system.match(/^(Use the read tool to load a skill's file|Use bash to load a skill's file|Load a skill's file)/m)?.[0] ?? null;
      const user = firstUserText(first);
      observed.prompt_expanded = user.includes(`<skill name="${SKILL}"`);
      observed.prompt_literal = user.startsWith(`/skill:${SKILL}`);
      observed.prompt_has_first_line = user.includes(SKILL_FIRST);
      observed.prompt_has_end_marker = user.includes(SKILL_END);
      observed.prompt_bytes = Buffer.byteLength(user);
      if (readWith) {
        assert.equal(calls.length, 2);
        const result = lastToolResult(calls[1].body);
        observed.tool = readWith;
        observed.tool_result_bytes = Buffer.byteLength(result);
        observed.tool_result_has_first_line = result.includes(SKILL_FIRST);
        observed.tool_result_has_end_marker = result.includes(SKILL_END);
        observed.truncation_notice = result.match(/\[Showing[^\]]*\]/)?.[0]
          ?.replace(/Full output: \S+?\]/, "Full output: <temp-file>]") ?? null;
      } else {
        assert.equal(calls.length, 1);
      }
      await pi.finish();
    } finally {
      await pi.cleanup();
    }
  });
  return observed;
}

async function probeShellWake(cli) {
  const { cwd, agentDir } = makeCase("wake");
  const marker = join(cwd, "background-done");
  const observed = { delay_s: WAKE_DELAY_S, watch_ms_after_child: WAKE_WATCH_MS };
  await withAnthropic((_body, index) => (index === 0
    ? { tool: "bash", input: { command: `(sleep ${WAKE_DELAY_S}; echo done > ${marker}) </dev/null >/dev/null 2>&1 &` } }
    : index === 1 ? { text: "WAITING" } : { text: "WOKEN" }), async (url, calls) => {
    writeModels(agentDir, url);
    const pi = startPi(cli, [], cwd, agentDir);
    try {
      const settled = await pi.prompt("wake", "Start the background job and wait for it.");
      observed.settled_before_child = !existsSync(marker);
      await waitFor("background child marker", () => existsSync(marker), WAKE_DELAY_S * 1000 + DEADLINE_MS);
      const childDone = Date.now();
      await delay(WAKE_WATCH_MS);
      observed.model_requests = calls.length;
      observed.model_requests_after_child = calls.filter((call) => call.at >= childDone).length;
      observed.events_after_settle = [...new Set(pi.events.filter(({ at }) => at > settled.at).map(({ msg }) => msg.type))];
      observed.quiet_after_settle = observed.events_after_settle.length === 0;
      await pi.finish();
    } finally {
      await pi.cleanup();
    }
  });
  return observed;
}

function check(name, observed, expectations) {
  const failed = Object.entries(expectations).filter(([key, want]) => observed[key] !== want).map(([key]) => key);
  say(name, failed.length ? "fail" : "pass", observed);
  return failed.length ? [`${name}: ${failed.join(", ")}`] : [];
}

async function run(cli, version) {
  scratchRoot = process.cwd();
  console.log(JSON.stringify({ probe: "pi-capability", version }));
  const failures = [];
  failures.push(...check("shell-default", await probeShell(cli, "shell-default"),
    { ran: "bash", argv0: "/bin/bash", unquoted_equals_echoed: true }));
  failures.push(...check("shell-shellpath", await probeShell(cli, "shell-shellpath", { shellPath: "/bin/zsh" }),
    { ran: "zsh", argv0: "/bin/zsh", unquoted_equals_echoed: false }));
  failures.push(...check("skills-read", await probeSkills(cli, "skills-read", {
    prompt: "Load the probe skill.", readWith: "read",
  }), {
    catalog: true, catalog_lists_skill: true, catalog_instruction: "Use the read tool to load a skill's file",
    tool_result_has_first_line: true, tool_result_has_end_marker: false,
  }));
  failures.push(...check("skills-bash", await probeSkills(cli, "skills-bash", {
    args: ["--tools", "bash"], prompt: "Load the probe skill.", readWith: "bash",
  }), {
    catalog: true, catalog_instruction: "Use bash to load a skill's file",
    tool_result_has_first_line: false, tool_result_has_end_marker: true,
  }));
  failures.push(...check("skills-command", await probeSkills(cli, "skills-command", {
    prompt: `/skill:${SKILL} go`,
  }), { prompt_expanded: true, prompt_has_first_line: true, prompt_has_end_marker: true }));
  failures.push(...check("skills-disabled", await probeSkills(cli, "skills-disabled", {
    args: ["--no-skills"], prompt: `/skill:${SKILL} go`,
  }), { catalog: false, prompt_expanded: false, prompt_literal: true }));
  failures.push(...check("skills-disabled-explicit", await probeSkills(cli, "skills-disabled-explicit", {
    args: ["--no-skills"], prompt: `/skill:${SKILL} go`, explicitSkill: true,
  }), { catalog: true, prompt_expanded: true }));
  failures.push(...check("wake-shell-background", await probeShellWake(cli),
    { settled_before_child: true, quiet_after_settle: true, model_requests: 2, model_requests_after_child: 0 }));
  if (failures.length) throw new Error(`Unexpected observations: ${failures.join("; ")}`);
}

const [mode, ...args] = process.argv.slice(2);
switch (mode) {
  case undefined: runIsolated(); break;
  case "run": await run(...args); break;
  default: throw new Error(`Unexpected probe mode: ${mode}`);
}
