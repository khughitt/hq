"""Command line for the hook route table."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from home_links.manifest import ManifestError, load as load_links

from . import equivalence, manifests, operator
from .build_entry import build_entry, read_json
from .deploy import deploy, live_files, reconcile_base, review_files
from .preflight import installed_versions, run as preflight
from .qualification import qualification_findings
from .records import RECORDS, write_entry
from .references import changed_codex_entries, donor_references
from .render import candidate_table, check_live, next_table, render_candidate, render_live, render_next
from .rules import checkout_path_findings, route_status, validate
from .table import EXTENSION_WRAPPERS, HQ, load, load_candidate
from .verify import verify_live

__all__ = ["main"]

# Commands whose output depends on the launch path @HQ@ expands to.
_RENDERING = {"render", "check", "validate", "verify-live", "deploy", "preflight", "manifests"}


def _owner_evidence(text):
    match = re.fullmatch(r"([a-z]+)=([a-z0-9][a-z0-9-]*-[0-9a-f]{6}:[^/\s]+)", text)
    if match is None:
        raise argparse.ArgumentTypeError("expected policy=TASK:ATTACHMENT")
    return match.groups()


def _report(findings):
    for finding in findings:
        print(f"{finding.where}: {finding.code}: {finding.message}", file=sys.stderr)
    return int(any(finding.blocking for finding in findings))


def _write_review(out, files, *, candidate):
    if candidate:
        manifest = {
            "kind": "candidate",
            "files": {path: sha256(data).hexdigest() for path, data in sorted(files.items())},
        }
        files = {**files, "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}
    out = out.absolute()
    if out.is_symlink():
        raise ValueError(f"review directory cannot be a symlink: {out}")
    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    if any(out.iterdir()):
        raise ValueError(f"review directory must be empty: {out}")
    for name, data in files.items():
        destination = out / name
        if not destination.resolve().is_relative_to(out):
            raise ValueError(f"review output is outside its directory: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as target:
            target.write(data)


def _render(args, table):
    if args.variant == "next":
        _write_review(args.out, render_next(table, args.home), candidate=False)
    elif args.variant == "candidate":
        _write_review(args.out, render_candidate(table, args.slice, args.home), candidate=True)
    else:
        home = args.home.absolute()
        record = operator.read_render(table.root)
        if record is not None:
            operator.check_render_home(record, home)
        findings = validate(table, home=home)
        if findings:
            return _report(findings)
        for name, data in render_live(table, home).items():
            destination = table.root / name
            if not destination.exists() or destination.read_bytes() != data:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
        operator.write_render(table.root, operator.Render(home, table.launch))
    return 0


def _build_entry(args, table):
    entry = build_entry(table, args.home, args.relay_commit, args.judge, read_json(args.evidence), home=Path.home())
    harness = table.homes[args.home].harness
    write_entry(table.root / RECORDS, harness, {"task": args.task, "tools": args.tools}, entry)
    print(f"{RECORDS}/{harness}.build.json\t{entry['relayCommit']}\t{entry['configDigest']}")
    return 0


def _manifests(args, table):
    home = Path.home()
    if args.next:
        table = next_table(table, home)
    elif args.candidate is not None:
        table = candidate_table(table, args.candidate, home)
    else:
        findings = validate(table, home=home)
        if findings:
            return _report(findings)
    for line in manifests.build(table, home, name=args.home, events=args.event, baseline=args.baseline,
                                tools=args.tools.absolute(), relay=args.relay.absolute(), version=args.version,
                                out=args.out.absolute()):
        print(line)
    return 0


def _home_links(table):
    """Map each settings output and extension wrapper to the home link the links manifest serves it through."""
    checkout = table.root.parent
    entries, _ = load_links(checkout, manifest=table.source / "links.toml",
                            overlay=table.root / "links.toml", resolve_projects=False)
    by_target = {entry.target: entry.link for entry in entries if entry.kind == "link"}
    outputs = [settings.path for settings in table.homes.values()]
    outputs += [extension.output for extension in table.extensions.values()]
    served = {output: table.root / output for output in outputs}
    served |= {EXTENSION_WRAPPERS[name]: checkout / EXTENSION_WRAPPERS[name] for name in table.extensions}
    return {name: by_target[target] for name, target in served.items() if target in by_target}


def _status(args, table):
    if args.donor is not None:
        for ref in donor_references(table, args.donor):
            print(f"{ref.kind}\t{ref.where}")
    elif args.changed_codex_entries:
        for entry in changed_codex_entries(table.root, args.base, render_live(table, Path.home())):
            print(entry)
    else:
        routes = route_status(table)
        for route in routes:
            print(json.dumps(asdict(route)))
        versions = {}
        if any(state and state.kind in ("relay", "ask") for r in routes for state in (r.state, r.next)):
            versions = installed_versions(os.environ.get("PATH", os.defpath))
        for finding in qualification_findings(table, versions=versions):
            print(json.dumps(asdict(finding)))
    return 0


def main(argv):
    parser = argparse.ArgumentParser(prog="hook-routes", description=__doc__)
    parser.add_argument("--table", type=Path,
                        help="route table (default: this checkout's local/harnesses/hook-routes.toml)")
    parser.add_argument("--launch", type=Path,
                        help="checkout installed hooks run from, for @HQ@ (default: the table's render.toml)")
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render", help="rewrite tracked wiring or render a proposed cutover")
    render.add_argument("--home", type=Path, default=Path.home(), help="home used in relay commands")
    variants = render.add_subparsers(dest="variant")
    next_render = variants.add_parser("next", help="render the table's proposed cutover into a review directory")
    candidate = variants.add_parser("candidate", help="render a candidate slice for qualification")
    candidate.add_argument("slice", type=Path)
    for variant in (next_render, candidate):
        variant.add_argument("--out", type=Path, required=True)
        variant.add_argument("--home", type=Path, default=argparse.SUPPRESS)
    commands.add_parser("check", help="check rendered hook wiring against the table")
    validate_cmd = commands.add_parser("validate", help="validate the table and render it in memory, comparing no outputs")
    validate_cmd.add_argument("--no-checkout-paths", action="store_true",
                              help="refuse any checkout path in bindings, subscribers, or companion settings")
    commands.add_parser("verify-live", help="compare the render with the files the homes and relay serve now"
                        ).add_argument("--home", type=Path, default=Path.home())
    deploy_cmd = commands.add_parser("deploy", help="install live or reviewed target subscriber files")
    deploy_modes = deploy_cmd.add_subparsers(dest="variant", required=True)
    deploy_modes.add_parser("live")
    deploy_modes.add_parser("next").add_argument("directory", type=Path)
    commands.add_parser("reconcile-base", help="show the live relay reconciliation config base")
    commands.add_parser("preflight", help="check the installed host").add_argument("--next", type=Path)
    replay = commands.add_parser("equivalence", help="compare frozen relay candidates with native fixture callers")
    replay.add_argument("--next", required=True, type=Path)
    replay.add_argument("--out", required=True, type=Path)
    replay.add_argument("--candidate", type=Path, help="the slice the review directory was rendered from")
    replay.add_argument("--owner-evidence", type=_owner_evidence, action="append", default=[], metavar="policy=TASK:ATTACHMENT",
                        help="the record of a policy its own project replays, for one the fixture cases do not cover")
    build = commands.add_parser("build-entry", help="record the build entry of a composition hq measured")
    build.add_argument("--home", required=True, metavar="NAME", help="the table's home that runs the composition")
    build.add_argument("--relay-commit", required=True, metavar="SHA", help="the relay commit measured")
    build.add_argument("--judge", required=True, type=Path, nargs="+", metavar="FILE", help="outputs of relay's judge.mjs")
    build.add_argument("--evidence", required=True, type=Path, metavar="FILE",
                       help="JSON: per EVENT:ROLE, policyEquivalence lines and any latencyRuling quoted from the user")
    build.add_argument("--tools", required=True, metavar="SHA", help="the relay commit the runner and judge ran from")
    build.add_argument("--task", required=True, metavar="ID", help="the hq task that measured it")
    bundle = commands.add_parser("manifests", help="write the manifests relay's latency runner times for a home's routes")
    bundle.add_argument("--home", required=True, metavar="NAME", help="the table's home whose routes are measured")
    bundle.add_argument("--event", required=True, nargs="+", metavar="EVENT", help="the route keys relay is given")
    bundle.add_argument("--baseline", required=True, metavar="COMMIT",
                        help="the operator commit whose recorded composition is the baseline")
    proposed = bundle.add_mutually_exclusive_group()
    proposed.add_argument("--next", action="store_true", help="measure the table's proposed cutover, not its live lines")
    proposed.add_argument("--candidate", type=Path, metavar="FILE", help="measure a candidate slice, not the live lines")
    bundle.add_argument("--tools", required=True, type=Path, metavar="RELAY",
                        help="a relay checkout holding the qualification tools")
    bundle.add_argument("--relay", required=True, type=Path, metavar="CHECKOUT", help="a checkout of the candidate's relay")
    bundle.add_argument("--version", required=True, metavar="V", help="the harness version the measurement records")
    bundle.add_argument("--out", required=True, type=Path, metavar="DIR", help="the bundle directory, which must not exist")
    status = commands.add_parser("status", help="show route states, donor references or changed Codex trust keys")
    modes = status.add_mutually_exclusive_group()
    modes.add_argument("--donor", metavar="PATH")
    modes.add_argument("--changed-codex-entries", action="store_true")
    status.add_argument("--base", metavar="REF")

    args = parser.parse_args(argv)
    if args.command == "status" and bool(args.base) != args.changed_codex_entries:
        status.error("--changed-codex-entries and --base REF must be used together")
    path = args.table if args.table is not None else operator.table_path(HQ)
    try:
        if args.table is None and not path.is_file():
            raise operator.MissingOperator(f"{path}: no operator route table; run just setup")
        if args.launch is not None and not args.launch.is_absolute():
            raise ValueError(f"--launch must be an absolute path: {args.launch}")
        record = operator.read_render(path.parent.parent)
        launch = args.launch or (record.launch if record else None)
        if launch is None and args.command in _RENDERING:
            raise operator.MissingOperator(f"no launch path for {path}: run just setup, or pass --launch")
        table = load(path, source=HQ, launch=launch)
        if args.command == "validate":
            findings = validate(table)
            if args.no_checkout_paths:
                findings.extend(checkout_path_findings(table))
            if not findings:
                render_live(table, Path.home())
            return _report(findings)
        if args.command == "verify-live":
            return _report(verify_live(table, args.home, _home_links(table)))
        if args.command == "check":
            findings = validate(table)
            return _report(findings or qualification_findings(table) + check_live(table, Path.home()))
        if args.command == "reconcile-base":
            print(reconcile_base(table, Path.home()))
            return 0
        if args.command == "deploy":
            findings = validate(table)
            if findings:
                return _report(findings)
            home = Path.home()
            files = live_files(table, home) if args.variant == "live" else review_files(table, home, args.directory)
            for path in deploy(files, home):
                print(path)
            return 0
        if args.command == "equivalence":
            if args.out.exists():
                raise ValueError(f"evidence destination already exists: {args.out}")
            if args.candidate is not None:
                table = load_candidate(table, args.candidate)
            with tempfile.TemporaryDirectory(prefix="hook-equivalence-") as scratch:
                rows = equivalence.run(table, args.next, equivalence.DEFAULT_CASES,
                                       scratch=Path(scratch), path_env=os.environ.get("PATH", os.defpath),
                                       owner_evidence=dict(args.owner_evidence))
            with args.out.open("x") as evidence:
                for row in rows:
                    print(row.line, file=evidence)
            return int(any(row.status == "failed" for row in rows))
        if args.command == "preflight":
            home = Path.home()
            if args.next is None:
                drift = check_live(table, home)
                if drift:
                    return _report(drift)
            return _report(preflight(table, home=home, path_env=os.environ.get("PATH", os.defpath),
                                     next_dir=args.next))
        if args.command == "build-entry":
            return _build_entry(args, table)
        if args.command == "manifests":
            return _manifests(args, table)
        if args.command == "status":
            return _status(args, table)
        return _render(args, table)
    except operator.MissingOperator as error:
        print(f"hook-routes: {error}", file=sys.stderr)
        return 2
    except (ManifestError, OSError, KeyError, TypeError, ValueError) as error:
        print(f"hook-routes: {error}", file=sys.stderr)
        return 1
