// Call the selected installation's public relay API with one JSON request on stdin.
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

async function run(runtime, op, payload) {
  if (!['load', 'budget', 'routes', 'qualify', 'observed', 'project', 'parse-guard', 'parse-notice', 'combine'].includes(op)) {
    throw new Error(`unsupported operation: ${op}`);
  }
  const manifest = join(runtime, 'package.json');
  const pkg = JSON.parse(readFileSync(manifest, 'utf8'));
  const require = createRequire(manifest);
  const api = async (subpath) => {
    if (pkg.name !== 'relay' || !Object.hasOwn(pkg.exports, subpath)) {
      throw new Error(`relay does not export ${subpath}`);
    }
    const specifier = subpath === '.' ? 'relay' : 'relay' + subpath.slice(1);
    return import(pathToFileURL(require.resolve(specifier)));
  };
  const relay = await api('.');
  if (op === 'load') {
    await relay.loadSubscribers({ configDir: dirname(payload.path), subscribersPath: payload.path });
    return {};
  }
  const { harness, event, outerMs } = payload;
  if (op === 'project') {
    const normalized = relay.normalizeHookEvent(harness, event, payload.raw, { invokingCwd: payload.invokingCwd });
    return relay.projectEnvelope(normalized, payload.subscriber, payload.registry);
  }
  if (op === 'parse-guard') return relay.parseReply(payload.output);
  if (op === 'parse-notice') return relay.parseNoticeReply(payload.output);
  if (op === 'combine') return relay.combineContext([], payload.contexts);
  if (op === 'qualify' || op === 'observed') {
    // The committed record merged with the probing host's shared observations file (when the
    // payload names one; an absent file adds nothing) and then the host contract store.
    const { parseQualification, mergeQualification, qualifyRoutes } = await api('./qualification');
    const { storePath, readContractObservations, readSharedObservations } = await api('./qualification/store');
    if (payload.observations && typeof readSharedObservations !== 'function') {
      throw new Error('this relay cannot read a shared observations file; pin relay v0.11.0 or later');
    }
    const shared = payload.observations ? await readSharedObservations(payload.observations, harness) : [];
    const observations = [...shared, ...await readContractObservations(storePath(harness), harness)];
    const qualification = mergeQualification(parseQualification(payload.record), observations);
    if (op === 'observed') {
      // The harness versions with a cell observed passed or drift on this platform, for a static
      // check. not-applicable does not count: a run that established nothing still writes it for
      // every check a route's event cannot have.
      return [...new Set(qualification.cells.filter((o) => o.platform === payload.platform && ['passed', 'drift'].includes(o.cell.status))
        .map((o) => o.version))];
    }
    // Admission of routes another relay installs, each route resolved per check for the
    // target's version and mode.
    return qualifyRoutes({ harness, qualification, routes: payload.routes, target: payload.target });
  }
  const subscribers = relay.validateSubscribers(payload.config);
  if (op === 'routes') {
    // The routes a binding installs, as the relay that runs it selects them.
    const { requiredRoutes } = await api('./qualification');
    return requiredRoutes({ harness, subscribers, bindings: [{ event, outerMs }] });
  }
  const budget = relay.budgetFor({ harness, nativeEvent: event, outerMs });
  const { kind } = relay.adapterFor(harness).hookEvents[event];
  const selector = { harness, nativeEvent: event, kind };
  const admitted = relay.checkBudget(subscribers, budget, selector);
  const selected = payload.tool
    ? relay.matchSubscribers(subscribers, { ...selector, tool: { name: { status: 'valid', value: payload.tool } } })
    : admitted;
  return { kind, subscribers: selected.map(({ name }) => name) };
}

try {
  const [runtime, op] = process.argv.slice(2);
  const result = await run(runtime, op, JSON.parse(readFileSync(0, 'utf8')));
  process.stdout.write(JSON.stringify(result) + '\n');
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
