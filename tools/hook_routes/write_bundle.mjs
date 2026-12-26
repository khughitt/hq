// Turn hq's route descriptions into the manifests relay's latency runner times, with relay's own tools.
//   node write_bundle.mjs --check TOOLS < route    give relay's validator the manifest one description
//                                                  becomes; exit 3 with its message when it refuses
//   node write_bundle.mjs < request                write the bundle and print `sha256  file` for each
//                                                  manifest set and workload, then a `#` line for each
//                                                  route timed at the wider outer budget
// TOOLS is a relay checkout that holds scripts/hook-qualification. What a manifest may say is relay's
// decision: this file lays a manifest out and calls relay's checks on it. It keeps none of their rules.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { hostname } from 'node:os';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const REFUSED = 3;
// The runner's fixture contract (run.mjs, candidate-config.mjs): one program per subscriber role, found
// through the runner's own directories, each given the workload's subscriber timeout.
const NATIVE_PROGRAM = 'relay-fixture-native';
const SEARCH_PATH = ['@WORK@/bin', '@FIXTURE@/bin', '/usr/bin', '/bin'];
const SUBSCRIBER_TIMEOUT_MS = 1000;
// The outer budget of a route whose fixture subscribers the candidate does not admit within the workload's
// own. relay's runbook names it for six-subscriber Claude Code SessionStart; which routes need it is asked
// of the candidate relay's budget check, and each is printed.
const WIDER_OUTER_MS = 30000;
const PAYLOADS = { agy: 'agy-route-templates.json', 'claude-code': 'claude-code-payloads.json', codex: 'codex-decode-inputs.json' };

const sha = (bytes) => createHash('sha256').update(bytes).digest('hex');
const load = (file) => import(pathToFileURL(file).href);
const readJson = (file) => JSON.parse(readFileSync(file, 'utf8'));
const fail = (message) => { throw new Error(message); };
const slug = (text) => text.toLowerCase().replace(/[^a-z0-9]+/g, '-');
const routeSlug = (route) => slug(route.case === null ? route.event : `${route.event}-${route.case}`);
const where = (route) => `${route.harness} ${route.event}${route.case === null ? '' : ` ${route.case}`}`;

/** The manifest of one description. `frozen` holds what only a written bundle knows. */
function manifestOf(route, frozen) {
  const relayed = route.deployed !== null;
  const shell = ['/bin/sh', '-c', `'@FIXTURE@/bin/${NATIVE_PROGRAM}'`];
  const branch = ({ name, role, migrates }) => {
    if (role === 'deployed-relay') {
      // Positional arguments keep quoted paths whole after the runner fills its placeholders.
      return { name, role, argv: ['/bin/sh', '-c', '"$@"', 'relay', '@NODE@', '@DEPLOYED@', 'hook', '--harness', route.harness,
        '--outer-ms', String(route.deployed.outerMs), '--subscribers', `@CONFIG@/${frozen.deployed.config}`, route.event] };
    }
    return migrates
      ? { name, role, migrates: true, fixture: NATIVE_PROGRAM, argv: shell }
      : { name, role, migrates: false, settingsEntry: name, fixture: NATIVE_PROGRAM, argv: [`@FIXTURE@/bin/${NATIVE_PROGRAM}`] };
  };
  const invocations = (names) => names.map((name) => `candidate:${name}`);
  return {
    schema: 1, host: frozen.host, harness: route.harness, version: frozen.version, mode: 'interactive', event: route.event,
    ...(route.case === null ? {} : { case: route.case }),
    baselineKind: relayed ? 'deployed-relay-plus-native' : 'native-only',
    settings: frozen.settings,
    inventory: { relayedEvents: relayed || route.relayed_cases !== null ? [route.event] : [],
      ...(route.relayed_cases === null ? {} : { relayedCases: { [route.event]: route.relayed_cases } }) },
    schedule: frozen.schedule, fixture: 'fixture',
    ...(relayed ? { deployed: frozen.deployed } : {}),
    candidate: frozen.candidate,
    branches: route.baseline.map(branch),
    ...(route.added.length ? { candidateBranches: route.added.map(({ name }) => ({ name, role: 'native', settingsEntry: name, fixture: NATIVE_PROGRAM, argv: shell })) } : {}),
    ...(route.candidate_only === null ? {} : { candidateOnly: route.candidate_only }),
    ...(route.notices.length ? { candidateNotices: invocations(route.notices) } : {}),
    ...(route.observers.length ? { candidateObservers: invocations(route.observers) } : {}),
    replacementMap: route.paired.map(([baseline, name]) => ({ invocation: name, baseline, candidate: `candidate:${name}` })),
    payload: frozen.payload, padField: frozen.padField,
    noSubscriber: { ...(relayed ? { deployed: frozen.emptyDeployed } : {}), candidate: frozen.emptyCandidate },
  };
}

/** relay's validator on one description, with placeholders where a bundle has identities. */
async function check(tools, route) {
  const { validateManifest, checkDeployedBranch } = await load(join(tools, 'scripts/hook-qualification/baseline.mjs'));
  const zero = '0'.repeat(64), name = routeSlug(route);
  const manifest = manifestOf(route, {
    host: 'unfrozen', version: 'unfrozen', schedule: { kind: 'serial', evidence: 'unfrozen' },
    settings: { repository: 'hq-local', commit: zero.slice(0, 40), path: 'unfrozen', blob: zero.slice(0, 40) },
    deployed: { version: 'unfrozen', relayEntry: '/unfrozen/bin/relay.js', packageSha256: zero, configSha256: zero,
      config: `deployed-${name}.json`, fileList: 'unfrozen', outerMs: route.deployed?.outerMs },
    candidate: { config: `candidate-${name}.json`, configSha256: zero },
    payload: {}, padField: [], emptyDeployed: 'unfrozen.json', emptyCandidate: 'unfrozen.json',
  });
  validateManifest(manifest, { harness: route.harness, event: route.event });
  checkDeployedBranch(manifest);
}

async function write({ tools, relay, out, version, harness, settings, routes }) {
  const scripts = join(tools, 'scripts/hook-qualification');
  const baseline = await load(join(scripts, 'baseline.mjs'));
  const { packageFiles, packageListing } = await load(join(scripts, 'deployment.mjs'));
  const { deployedRelayBinding } = await load(join(scripts, 'hook-settings.mjs'));
  const { agyGroup, deployedAgyRelayBinding } = await load(join(scripts, 'agy-hooks.mjs'));
  const { recordedSettings } = await load(join(scripts, 'settings-root.mjs'));
  const { renderTemplate } = await load(join(scripts, 'candidate-config.mjs'));
  const candidateRelay = await load(join(relay, 'src/index.js'));
  const workloadFile = join(scripts, 'workload.json'), workload = readJson(workloadFile);
  const payloads = readJson(join(scripts, PAYLOADS[harness] ?? fail(`relay holds no payloads for ${harness}`))).manifests;
  const schedule = workload.qualification.schedules[harness] ?? fail(`relay's workload has no ${harness} schedule`);
  const adapter = candidateRelay.adapterFor(harness), host = hostname();

  // The baseline's settings, read as relay's wiring check will read them from the same commit.
  const recorded = recordedSettings(settings.root, settings), snapshot = `${recorded}\n`;
  const identity = { repository: 'hq-local', commit: settings.commit, path: settings.path, blob: settings.blob, liveSha256: sha(snapshot) };
  const bindingOf = (event) => harness === 'agy'
    ? deployedAgyRelayBinding(agyGroup(recorded).table, event) : deployedRelayBinding(JSON.parse(recorded).hooks, event, harness);
  const rendered = (text) => JSON.parse(renderTemplate(text, { work: '/work', fixture: '/fixture' }));

  mkdirSync(out, { mode: 0o700 });
  try {
    execFileSync(process.execPath, [join(scripts, 'run.mjs'), '--prepare', '--output', out], { stdio: ['ignore', 'ignore', 'inherit'] });
    const programs = readJson(join(out, 'fixture/programs.json'));
    writeFileSync(join(out, 'settings-snapshot.json'), snapshot, { mode: 0o600 });
    const put = (name, value) => {
      const text = `${JSON.stringify(value, null, 2)}\n`;
      writeFileSync(join(out, 'fixture/config', name), text, { mode: 0o600 });
      return text;
    };
    /** Each selected subscriber with its own fields and its role's fixture program; `kept` runs its own command. */
    const standIns = (source, selected, kept = null) => selected.map(({ name, role }) => {
      const entries = source.subscribers.filter((entry) => entry?.name === name);
      if (entries.length !== 1) fail(`subscriber ${name} is not named exactly once in its file`);
      const program = `relay-fixture-${role}`;
      if (name !== kept && !Object.hasOwn(programs, program)) fail(`relay's fixture has no program for the ${role} ${name}`);
      return { ...entries[0], ...(name === kept ? {} : { argv: [program] }), timeoutMs: SUBSCRIBER_TIMEOUT_MS };
    });
    /** One frozen copy of each installed relay a baseline runs. */
    const packages = new Map();
    const capture = (installed) => {
      if (!packages.has(installed)) {
        const release = readJson(join(installed, 'package.json')).version;
        if (!/^[0-9A-Za-z.+-]+$/.test(release)) fail(`${installed}: unusable relay version ${release}`);
        const directory = join(out, `deployed-relay-${release}`), fileList = `deployed-files-${release}.sha256`;
        if ([...packages.values()].some((other) => other.directory === directory)) fail(`two installed relays report version ${release}`);
        const listing = packageListing(installed);
        for (const file of packageFiles(installed)) {
          mkdirSync(dirname(join(directory, file)), { recursive: true });
          copyFileSync(join(installed, file), join(directory, file));
        }
        if (packageListing(directory) !== listing) fail(`the installed relay ${release} changed while it was copied`);
        writeFileSync(join(out, fileList), listing);
        packages.set(installed, { release, directory, fileList, sha256: sha(listing) });
      }
      return packages.get(installed);
    };

    const sets = new Map(), widened = [];
    /** One route's manifest and fixture configurations, added to its event's set. */
    const add = async (route) => {
      const { event } = route, name = routeSlug(route);
      const kind = adapter.hookEvents[event]?.kind ?? fail('the candidate relay has no such event');
      const selector = { harness, nativeEvent: event, kind };
      /** The subscribers a relay selects from a file, which must be the ones the composition recorded. */
      const select = (api, source, wanted, side) => {
        const selected = api.matchSubscribers(api.validateSubscribers(structuredClone(source)), selector);
        const names = selected.map((subscriber) => subscriber.name), recordedNames = wanted.subscribers.map((subscriber) => subscriber.name);
        if (JSON.stringify(names) !== JSON.stringify(recordedNames)) {
          fail(`the ${side} relay selects ${names.join(', ') || 'nothing'}, and its composition recorded ${recordedNames.join(', ') || 'nothing'}`);
        }
        return selected;
      };

      if (sha(route.config) !== route.candidate.configDigest) fail('the candidate subscriber file is not the one its composition recorded');
      const source = JSON.parse(route.config);
      if (source.schema !== 3) fail(`the runner times a schema 3 candidate, and this subscriber file is schema ${source.schema}`);
      const addressed = route.candidate_only === null ? null : route.candidate_only.slice('candidate:'.length);
      const candidateName = `candidate-${name}.json`, emptyCandidate = 'empty-schema3.json';
      const candidateText = put(candidateName, { schema: 3, searchPath: SEARCH_PATH,
        subscribers: standIns(source, select(candidateRelay, source, route.candidate, 'candidate'), addressed) });
      put(emptyCandidate, { schema: 3, searchPath: SEARCH_PATH, subscribers: [] });
      const candidateFixture = rendered(candidateText);
      const admitted = candidateRelay.validateSubscribers(structuredClone(candidateFixture));
      if (candidateRelay.matchSubscribers(admitted, selector).length !== candidateFixture.subscribers.length) fail('a candidate fixture subscriber does not select the event');

      let deployed = null, deployedFixture = null, emptyDeployed = null, live = null;
      if (route.deployed !== null) {
        const binding = bindingOf(event), raw = readFileSync(binding.config);
        if (sha(raw) !== route.deployed.configDigest) {
          fail(`${binding.config} is not the subscriber file the baseline recorded; a replaced file stays installed until its measurement passes`);
        }
        if (binding.outerMs !== route.deployed.outerMs) fail('the recorded relay line and its composition name different outer budgets');
        const copy = capture(dirname(dirname(binding.entry)));
        const api = await load(join(copy.directory, 'src/index.js'));
        if (typeof api.validateSubscribers !== 'function' || typeof api.matchSubscribers !== 'function') fail(`relay ${copy.release} exports no subscriber validator`);
        live = JSON.parse(raw.toString('utf8'));
        const body = (subscribers) => ({ schema: live.schema, ...(live.schema === 3 ? { searchPath: SEARCH_PATH } : {}), subscribers });
        const deployedName = `deployed-${name}.json`;
        deployedFixture = rendered(put(deployedName, body(standIns(live, select(api, live, route.deployed, 'deployed')))));
        api.validateSubscribers(structuredClone(deployedFixture));
        emptyDeployed = `empty-schema${live.schema}.json`;
        put(emptyDeployed, body([]));
        deployed = { version: copy.release, relayEntry: join(copy.directory, 'bin/relay.js'), packageSha256: copy.sha256,
          configSha256: sha(raw), config: deployedName, fileList: copy.fileList, outerMs: binding.outerMs };
      }

      const payload = payloads.find((entry) => entry.harness === harness && entry.event === event && (entry.case ?? null) === route.case)
        ?? fail('relay holds no payload for it');
      const manifest = manifestOf(route, { host, version, settings: identity, schedule, deployed, emptyDeployed, emptyCandidate,
        candidate: { config: candidateName, configSha256: sha(candidateText), sourceConfigSha256: route.candidate.configDigest },
        payload: payload.payload, padField: payload.padField });
      // Every check the runner makes of a manifest and its configurations before it times anything.
      baseline.validateManifest(manifest, { harness, event });
      baseline.checkDeployedBranch(manifest);
      const configs = { candidate: candidateFixture, deployed: deployedFixture === null ? [] : [live, deployedFixture] };
      baseline.checkAddition(manifest, configs);
      baseline.checkNotices(manifest, configs);
      baseline.checkObservers(manifest, configs);
      baseline.checkRetainedWork(manifest, baseline.workLists({ deployed: deployedFixture, candidate: candidateFixture,
        native: route.baseline.filter((branch) => branch.migrates).map((branch) => branch.name) }));

      // The runner gives the candidate the workload's outer budget, which must admit the fixture's subscribers.
      const cap = adapter.outerTimeouts.max?.[event.split(':', 1)[0]] ?? Infinity;
      const admits = (outerMs) => {
        try { candidateRelay.checkBudget(admitted, candidateRelay.budgetFor({ harness, nativeEvent: event, outerMs: Math.min(outerMs, cap) }), selector); return true; }
        catch { return false; }
      };
      const outerMs = [workload.qualification.outerMs, WIDER_OUTER_MS].find(admits)
        ?? fail(`the candidate admits its ${candidateFixture.subscribers.length} fixture subscribers within neither ${workload.qualification.outerMs} nor ${WIDER_OUTER_MS} ms`);
      if (outerMs !== workload.qualification.outerMs) widened.push(`# ${where(route)}: timed at the ${outerMs} ms outer budget, since the candidate does not admit its fixture subscribers within the workload's ${workload.qualification.outerMs} ms`);
      const set = sets.get(event) ?? sets.set(event, { manifests: [], outerMs }).get(event);
      set.manifests.push(manifest);
      set.outerMs = Math.max(set.outerMs, outerMs);
    };
    for (const route of routes) {
      // A failure names its route, relay's refusals included, and stays the kind of failure it was.
      await add(route).catch((error) => { throw Object.assign(new Error(`${where(route)}: ${error?.message ?? error}`), { code: error?.code }); });
    }

    const lines = [];
    for (const [event, { manifests, outerMs }] of sets) {
      const text = `${JSON.stringify({ schema: 1, host, manifests }, null, 2)}\n`;
      writeFileSync(join(out, `${slug(event)}-set.json`), text, { mode: 0o600 });
      // Every bound stays as relay wrote it; only the outer budget of a wider route differs.
      const frozen = outerMs === workload.qualification.outerMs ? readFileSync(workloadFile, 'utf8')
        : `${JSON.stringify({ ...workload, qualification: { ...workload.qualification, outerMs } }, null, 2)}\n`;
      writeFileSync(join(out, `${slug(event)}-workload.json`), frozen, { mode: 0o600 });
      lines.push(`${sha(text)}  ${slug(event)}-set.json`, `${sha(frozen)}  ${slug(event)}-workload.json`);
    }
    return [...lines, ...widened];
  } catch (error) {
    rmSync(out, { recursive: true, force: true });
    throw error;
  }
}

try {
  const [flag, tools, ...rest] = process.argv.slice(2);
  const request = JSON.parse(readFileSync(0, 'utf8'));
  if (flag === '--check' && tools !== undefined && rest.length === 0) await check(tools, request);
  else if (flag === undefined) {
    process.umask(0o077);
    for (const line of await write(request)) console.log(line);
  } else fail('usage: node write_bundle.mjs [--check TOOLS] < request');
} catch (error) {
  console.error(error.message);
  process.exitCode = error?.code === 'BASELINE_INVALID' ? REFUSED : 1;
}
