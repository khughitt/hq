"""`hq quiesce`: the local user's front door to Relay's quiet-host hold (docs/quiet-host.md).

Each verb drives the `relay quiet-host` CLI; strong holds (shared-subsystem,
save-for-shutdown) go to hq_cli.quiesce_strong, which drives `relay broadcast`. A request's
reason is kept HQ-local (Relay's `open` has no reason field). Nothing here writes Tasks or
signals a process."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from quiet_host import coverage, fence, store
from quiet_host.strong import coverage as strong_coverage

from . import quiesce_strong

__all__ = ["add_parser", "run"]

GUIDANCE = ("A quiet-host hold refuses other agent sessions' competing starts until it is released "
            "or expires; a strong hold (shared-subsystem, save-for-shutdown) refuses their writes until "
            "they park and holds until released. A release never resets turn or spend pauses, task halts, "
            "approval gates or another hold, and never resumes a parked task.")
CHECKOUT = Path(__file__).resolve().parents[2]
DEFAULT_SLICE_S = 590
MAX_SLICE_S = 600
TEXT_LIMIT = 256
WAIT_EXIT = {"released": 0, "still held": 3, "cancelled": 4, "service unavailable at last known expiry": 5,
             "service unavailable": 1}
_DURATION = re.compile(r"([0-9]{1,9})([smh])")
_UNIT_MS = {"s": 1000, "m": 60_000, "h": 3_600_000}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class UsageError(Exception):
    """Bad input, refused before any Relay call (exit 2)."""


class RelayError(Exception):
    """Relay refused or failed (exit 1)."""


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def add_parser(commands) -> None:
    raw = argparse.RawDescriptionHelpFormatter
    top = commands.add_parser("quiesce", help="request, inspect, wait on and release a quiet-host hold",
                              description=GUIDANCE, formatter_class=raw)
    sub = top.add_subparsers(dest="quiesce_command", required=True)

    def verb(name, text):
        p = sub.add_parser(name, help=text, description=f"{text}. {GUIDANCE}", formatter_class=raw)
        return p

    req = verb("request", "ask Relay to hold the host quiet for one exempt session")
    req.add_argument("--id", required=True, type=uuid_text, help="caller-generated request UUID; reuse it on retry")
    req.add_argument("--purpose", required=True, help="quiet-host, shared-subsystem or save-for-shutdown")
    req.add_argument("--scope", required=True, help="host for quiet-host; the protected subsystem's name "
                                                    "for a strong hold")
    req.add_argument("--reason", required=True, help="why the host must be quiet (kept by HQ)")
    req.add_argument("--deadline", required=True, help="acquisition deadline: 90s, 15m, 2h or ISO-8601 with offset")
    req.add_argument("--expires", help="quiet-host hold expiry, strictly later than the deadline (a strong "
                                       "hold has none)")
    req.add_argument("--exempt", help="agent id of the one session left running")
    req.add_argument("--exempt-reason", help="why that session is exempt")
    req.add_argument("--exempt-releaser", action="store_true", help="the exempt session may release a "
                                                                    "quiet-host hold")
    req.add_argument("--external-gap", action="append", help="a writer outside this host's fence (strong holds; "
                                                             "at most four)")
    req.add_argument("--json", action="store_true")
    for name, text in (("status", "show the recorded hold state"),
                       ("verify", "refresh every row through HQ's verifier, then show the state")):
        p = verb(name, text)
        p.add_argument("id", type=uuid_text)
        p.add_argument("--json", action="store_true")
        if name == "verify":
            p.add_argument("--operation-id", type=uuid_text, help="replay one row's check (strong holds)")
    wait = verb("wait", "wait one slice for the hold's release")
    wait.add_argument("id", type=uuid_text)
    wait.add_argument("--slice", type=int, default=DEFAULT_SLICE_S, help=f"seconds, 1-{MAX_SLICE_S} "
                                                                         f"(default {DEFAULT_SLICE_S})")
    wait.add_argument("--attachment-id", type=uuid_text)
    wait.add_argument("--json", action="store_true")
    rel = verb("release", "release the hold (takes a verified read first)")
    rel.add_argument("id", type=uuid_text)
    rel.add_argument("--operation-id", type=uuid_text)
    rel.add_argument("--json", action="store_true")
    ext = verb("extend", "move the hold's expiry later")
    ext.add_argument("id", type=uuid_text)
    ext.add_argument("--revision", required=True, type=int)
    ext.add_argument("--expires", required=True)
    ext.add_argument("--operation-id", type=uuid_text)
    ext.add_argument("--json", action="store_true")


def uuid_text(text: str) -> str:
    try:
        return str(uuid.UUID(text))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a UUID") from None


def when(text: str, now: int, flag: str) -> int:
    """A duration from now or an ISO-8601 time with an offset, in epoch milliseconds."""
    match = _DURATION.fullmatch(text)
    if match:
        return now + int(match.group(1)) * _UNIT_MS[match.group(2)]
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise UsageError(f"{flag} {text!r} is neither a duration (90s, 15m, 2h) nor an ISO-8601 time") from None
    if moment.tzinfo is None:
        raise UsageError(f"{flag} {text!r} needs a UTC offset")
    return int(moment.timestamp() * 1000)


def text_value(text: str, flag: str) -> str:
    if not text or _CONTROL.search(text) or len(text.encode()) > TEXT_LIMIT:
        raise UsageError(f"{flag} must be 1-{TEXT_LIMIT} bytes with no control characters")
    return text


def iso(ms) -> str:
    if not isinstance(ms, int):
        return "unknown"
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def relay_bin(env) -> str:
    return env.get("HQ_RELAY") or str(CHECKOUT / "relay" / "bin" / "relay")


def call_relay(env, argv: list[str]) -> tuple[int, str, str]:
    out = subprocess.run([relay_bin(env), *argv], env=env, capture_output=True, text=True, check=False,
                         stdin=subprocess.DEVNULL)
    return out.returncode, out.stdout, out.stderr


def relay_json(env, argv: list[str]) -> dict:
    code, out, err = call_relay(env, argv)
    if code != 0:
        sys.stderr.write(err)
        raise RelayError(f"relay {' '.join(argv[:2])} failed (exit {code})")
    try:
        reply = json.loads(out)
    except ValueError:
        raise RelayError(f"relay {' '.join(argv[:2])} printed no JSON reply") from None
    if not isinstance(reply, dict):
        raise RelayError(f"relay {' '.join(argv[:2])} printed no JSON object")
    return reply


def emit(args, reply: dict, lines: list[str]) -> None:
    print(json.dumps(reply) if args.json else "\n".join(lines), flush=True)


def request(args, env, paths: strong_coverage.Paths) -> int:
    now = now_ms()
    if args.purpose not in ("quiet-host", *fence.STRONG_PURPOSES):
        raise UsageError(f"--purpose {args.purpose!r} is not available; use quiet-host, "
                         + " or ".join(fence.STRONG_PURPOSES))
    reason = text_value(args.reason, "--reason")
    deadline = when(args.deadline, now, "--deadline")
    if deadline <= now:
        raise UsageError(f"--deadline {iso(deadline)} is not in the future")
    if args.purpose in fence.STRONG_PURPOSES:
        return quiesce_strong.request(args, env, paths, relay_bin(env), now, reason, deadline,
                                      lambda reply, lines: emit(args, reply, lines))
    if args.scope != "host":
        raise UsageError(f"--scope {args.scope!r} is not available; use host")
    if args.external_gap:
        raise UsageError("--external-gap is for strong holds")
    if args.expires is None:
        raise UsageError("a quiet-host hold needs --expires")
    expires = when(args.expires, now, "--expires")
    if expires <= deadline:
        raise UsageError(f"--expires {iso(expires)} is not strictly later than the deadline {iso(deadline)}")
    if args.exempt is None and (args.exempt_reason is not None or args.exempt_releaser):
        raise UsageError("--exempt-reason and --exempt-releaser need --exempt")
    if args.exempt is not None and args.exempt_reason is None:
        raise UsageError("--exempt needs --exempt-reason")
    exemption = None
    if args.exempt is not None and args.exempt_reason is not None:
        exempt_reason = text_value(args.exempt_reason, "--exempt-reason")
        listing = relay_json(env, ["list", "--json"])
        agents = (listing.get("snapshot") or {}).get("agents") or {}
        row = agents.get(args.exempt)
        if not isinstance(row, dict) or not isinstance(row.get("process"), dict):
            raise RelayError(f"{args.exempt} has no live registry row with a process handle (relay list --json)")
        exemption = {"member": {"agentId": args.exempt, "process": row["process"]}, "reason": exempt_reason,
                     "releaser": bool(args.exempt_releaser)}
    store.save_reason(env, args.id, reason)
    argv = ["quiet-host", "open", args.id, "--deadline", str(deadline), "--expires-at", str(expires)]
    if exemption is None:
        reply = relay_json(env, argv)
    else:
        with tempfile.TemporaryDirectory(dir=store.quiesce_dir(env)) as scratch:
            path = os.path.join(scratch, "exemption.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(exemption, handle)
            reply = relay_json(env, [*argv, "--exemption", path])
    emit(args, reply, [f"request {args.id} queued (revision {reply.get('revision')}); not yet acquired"])
    return 0


def _yes(value) -> str:
    return "yes" if value is True else "no" if value is False else "unknown"


def _row(row: dict) -> str:
    obs = row.get("observation") or {}
    waits = row.get("waits") or []
    reason = f" ({row['reason']})" if row.get("reason") else ""
    outcome = row.get("release") or "-"
    return (f"  {row.get('agentId')}: {row.get('state', 'unknown')}{reason}; live {row.get('live')}, "
            f"fenced {_yes(obs.get('fenced'))}, load {obs.get('load') or 'unknown'}, "
            f"stopped {_yes(obs.get('stopped'))}, waits {len(waits)}, release {outcome}")


def _launch(launch: dict) -> str:
    return (f"  {launch.get('label')} ({launch.get('id')}): {launch.get('state')} ({launch.get('reason')}); "
            f"live {launch.get('live')}, entered {iso(launch.get('enteredAt'))}")


def render(view: dict, reason: str | None) -> list[str]:
    state = "released" if view.get("close") else "active"
    lines = [f"request {view.get('id')}: quiet-host, {state}, revision {view.get('revision')}",
             f"reason: {reason if reason is not None else 'not recorded by this host'}",
             f"expires: {iso(view.get('expiresAt'))}"]
    if view.get("close"):
        lines.append(f"released at {iso(view['close'].get('at'))}")
    if "rows" not in view:
        lines.append("your row:")
        lines.append(_row(view.get("row") or {}))
        return lines
    missed = " (missed)" if view.get("deadlineMissed") else ""
    lines += [f"deadline: {iso(view.get('deadline'))}{missed}",
              f"verdict: {view.get('verdict')} since {iso(view.get('verdictSince'))}",
              f"assumption: {view.get('assumption')}"]
    if view.get("inventoryUnavailable") or view.get("overflow"):
        lines.append("inventory incomplete: some sessions may be missing from the rows")
    lines.append("rows:")
    lines += [_row(row) for row in view.get("rows") or []] or ["  (none)"]
    # Relay counts each admitted launch as load in every active hold; an older Relay sends none.
    lines.append("launches:")
    lines += [_launch(launch) for launch in view.get("launches") or []] or ["  (none)"]
    lines.append("coverage:")
    coverage = view.get("coverage")
    if coverage is None:
        lines.append("  unknown (the verifier gave no coverage)")
    for entry in coverage or []:
        covered = "covered" if entry.get("covered") else "uncovered"
        gaps = "; ".join(entry.get("gaps") or []) or "no gaps"
        lines.append(f"  {entry.get('harness')}: {covered}, version {entry.get('version')}, "
                     f"mode {entry.get('mode')}, configuration {entry.get('configuration')}: {gaps}")
    for gap in view.get("gaps") or []:
        lines.append(f"  gap: {gap}")
    release = view.get("release")
    if release:
        lines.append(f"release: requested; all discharged: {_yes(release.get('allDischarged'))}; "
                     f"all continued: {_yes(release.get('allContinued'))}")
    return lines


def show(args, env, verified: bool) -> int:
    argv = ["quiet-host", "status", args.id] + (["--verified"] if verified else [])
    view = relay_json(env, argv)
    emit(args, view, render(view, store.read_reason(env, args.id)))
    return 0


def wait(args, env) -> int:
    if not 1 <= args.slice <= MAX_SLICE_S:
        raise UsageError(f"--slice must be 1-{MAX_SLICE_S} seconds")
    argv = ["quiet-host", "wait", args.id, "--slice-ms", str(args.slice * 1000)]
    if args.attachment_id:
        argv += ["--attachment-id", args.attachment_id]
    code, out, err = call_relay(env, argv)
    try:
        reply = json.loads(out)
    except ValueError:
        reply = None
    if not isinstance(reply, dict) or reply.get("outcome") not in WAIT_EXIT:
        sys.stderr.write(err)
        raise RelayError(f"relay quiet-host wait failed (exit {code})")
    outcome = reply["outcome"]
    line = {"released": lambda: f"released at revision {(reply.get('close') or {}).get('revision')}",
            "still held": lambda: f"still held until {iso(reply.get('expiresAt'))}: "
                                  f"run hq quiesce wait {args.id} again",
            "cancelled": lambda: "cancelled",
            "service unavailable at last known expiry":
                lambda: f"service unavailable at last known expiry {iso(reply.get('expiresAt'))}",
            "service unavailable": lambda: "service unavailable"}[outcome]()
    emit(args, reply, [line])
    return WAIT_EXIT[outcome]


def release(args, env) -> int:
    operation = args.operation_id or str(uuid.uuid4())
    print(f"operation id {operation}", file=sys.stderr if args.json else sys.stdout, flush=True)
    code, _, err = call_relay(env, ["quiet-host", "status", args.id, "--verified"])
    if code != 0:
        sys.stderr.write(err)
        print("hq quiesce: pre-release verified read failed: refusals may be unrecorded as stopped",
              file=sys.stderr, flush=True)
    reply = relay_json(env, ["quiet-host", "close", args.id, "--operation-id", operation])
    revision = (reply.get("close") or {}).get("revision")
    emit(args, reply, [f"release requested at revision {revision}; discharge and continuation not yet verified "
                       f"(run hq quiesce verify {args.id})"])
    return 0


def extend(args, env) -> int:
    expires = when(args.expires, now_ms(), "--expires")
    if expires <= now_ms():
        raise UsageError(f"--expires {iso(expires)} is not in the future")
    if args.revision < 1:
        raise UsageError("--revision must be at least 1")
    operation = args.operation_id or str(uuid.uuid4())
    print(f"operation id {operation}", file=sys.stderr if args.json else sys.stdout, flush=True)
    reply = relay_json(env, ["quiet-host", "extend", args.id, "--revision", str(args.revision),
                             "--expires-at", str(expires), "--operation-id", operation])
    emit(args, reply, [f"extended to {iso(reply.get('expiresAt'))} (revision {reply.get('revision')})"])
    return 0


def run(args, env: dict[str, str], paths: strong_coverage.Paths | None = None) -> int:
    paths = paths or strong_coverage.default_paths(str(CHECKOUT))
    try:
        if args.quiesce_command == "request":
            return request(args, env, paths)
        strong = fence.read(env, args.id) is not None

        def out(reply, lines):
            emit(args, reply, lines)
        if strong and args.quiesce_command in ("wait", "extend"):
            raise UsageError(f"{args.id} is a strong hold: it has no expiry to wait on or extend; "
                             f"use hq quiesce status or release")
        if strong and args.quiesce_command == "verify":
            return quiesce_strong.verify(args, env, relay_bin(env), now_ms, out, paths)
        if strong and args.quiesce_command == "status":
            return quiesce_strong.status(args, env, relay_bin(env), out)
        if strong and args.quiesce_command == "release":
            return quiesce_strong.release(args, env, relay_bin(env), now_ms, out)
        if args.quiesce_command in ("status", "verify"):
            return show(args, env, args.quiesce_command == "verify")
        if args.quiesce_command == "wait":
            return wait(args, env)
        if args.quiesce_command == "release":
            return release(args, env)
        return extend(args, env)
    except (UsageError, quiesce_strong.Usage) as error:
        print(f"hq quiesce: {error}", file=sys.stderr)
        return 2
    except (RelayError, OSError, quiesce_strong.Failure, fence.FenceFull, fence.FenceConflict,
            fence.FenceUnreadable, coverage.CoverageError) as error:
        print(f"hq quiesce: {error}", file=sys.stderr)
        return 1
