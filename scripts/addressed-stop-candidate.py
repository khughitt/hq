#!/usr/bin/env python3
"""Render an inactive Claude Code Stop candidate from the personal home's live Stop composition."""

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


def stop_template(operator: Path) -> Path:
    """The tracked template of the file the personal Claude Code home's Stop relay line runs."""
    routes = tomllib.loads((operator / "harnesses/hook-routes.toml").read_text())
    (name,) = [line["subscriber_file"] for binding in routes["homes"]["claude"]["bindings"]
               if binding["event"] == "Stop" for line in binding["lines"] if "subscriber_file" in line]
    return operator / routes["subscriber_files"][name]["output"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=absolute, required=True, help="isolated qualification home")
    parser.add_argument("--relay-bin-dir", type=absolute, required=True, help="directory of the pinned relay launcher")
    parser.add_argument("--operator", type=absolute, default=OPERATOR,
                        help="operator tree with harnesses/hook-routes.toml and relay/ (default: this checkout's local/)")
    args = parser.parse_args()
    live = json.loads(stop_template(args.operator).read_text().replace("@HOME@", str(args.home)))
    if live["schema"] != 3:
        parser.error("the personal Claude Code Stop line must use a schema-3 subscriber file")
    search_path = [str(args.relay_bin_dir), *live["searchPath"]]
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
               "subscribers": [*live["subscribers"], delivery]}, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
