// Binds pi's events to the relay release that relay.json, in pi's agent directory, names.
// tools/hook_routes renders that file from the operator's [extensions.pi] (docs/hook-routes.md),
// so the binding, its binary and its subscriber file come from one release and this file names none.
// A missing or invalid relay.json stops pi: a pet that never appears is harder to notice.
// `pi -ne` starts pi without extensions.
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const FIELDS = ["node", "package", "subscribersPath"] as const;
type Pins = Record<(typeof FIELDS)[number], string>;

// pi's own rule for the directory: an empty variable counts as unset, and ~ is the home.
function agentDir(): string {
  const configured = process.env.PI_CODING_AGENT_DIR;
  return configured ? configured.replace(/^~(?=\/|$)/, () => homedir()) : join(homedir(), ".pi/agent");
}

function readPins(path: string): Pins {
  const pins = JSON.parse(readFileSync(path, "utf8"));
  if (pins === null || typeof pins !== "object") throw new Error("expected a JSON object");
  for (const field of FIELDS) {
    if (typeof pins[field] !== "string" || !isAbsolute(pins[field])) throw new Error(`${field} must be an absolute path`);
  }
  return pins;
}

export default async function relay(pi: ExtensionAPI) {
  const path = join(agentDir(), "relay.json");
  try {
    const { node, package: release, subscribersPath } = readPins(path);
    const { bind } = await import(pathToFileURL(join(release, "integrations/pi/index.js")).href);
    bind(pi, { node, bin: join(release, "bin/relay.js"), subscribersPath });
  } catch (error) {
    throw new Error(`cannot bind relay from ${path}: ${error instanceof Error ? error.message : error}`, { cause: error });
  }
}
