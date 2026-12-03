#!/usr/bin/env python3
"""Render an inactive Claude Code Stop candidate from the qualified HQ donor."""

import argparse
import json
import sys
import tomllib
from pathlib import Path


# The operator tree holding the route table and its subscriber templates (just setup creates it).
OPERATOR = Path(__file__).resolve().parent.parent / "local"


def absolute(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("use an absolute directory")
    return path.resolve()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=absolute, required=True, help="isolated qualification home")
    parser.add_argument("--relay-bin-dir", type=absolute, required=True, help="directory of the pinned relay launcher")
    parser.add_argument("--operator", type=absolute, default=OPERATOR,
                        help="operator tree with harnesses/hook-routes.toml and relay/ (default: this checkout's local/)")
    args = parser.parse_args()
    donor = json.loads((args.operator / "relay/subscribers.donor-2.template.json").read_text())
    if donor["schema"] != 2:
        parser.error("the donor-2 source must use subscriber schema 2")
    routes = tomllib.loads((args.operator / "harnesses/hook-routes.toml").read_text())
    search_path = [str(args.relay_bin_dir), *[
        str(args.home / entry[2:]) if entry.startswith("~/") else entry
        for entry in routes["search_path"]
    ]]
    for subscriber in donor["subscribers"]:
        subscriber["argv"] = [part.replace("@HOME@", str(args.home)) for part in subscriber["argv"]]
    delivery = {
        "name": "addressed-delivery",
        "purpose": "addressed-delivery",
        "role": "guard",
        "harnesses": ["claude-code"],
        "kinds": ["turn-end"],
        "nativeEvents": ["Stop"],
        "argv": ["relay", "addressed", "stop"],
        "timeoutMs": 750,
    }
    json.dump({"schema": 3, "searchPath": list(dict.fromkeys(search_path)),
               "subscribers": [*donor["subscribers"], delivery]}, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
