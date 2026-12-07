"""Parse the hq remap command and resolve its declared homes."""

from pathlib import Path
import sys

import harness_remap

from . import homes

__all__ = ["add_parser", "run"]


def add_parser(commands):
    parser = commands.add_parser("remap", help="relocate session stores after a checkout move",
                                 description="Remap session stores. The default is a read-only dry run.")
    parser.add_argument("mapping", type=Path, help="TOML file containing old and new paths")
    parser.add_argument("--home", type=Path, help="user home containing the declared stores (default: current home)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="back up and rewrite matched stores")
    mode.add_argument("--verify", action="store_true", help="check the stores after remapping")
    mode.add_argument("--restore", type=Path, metavar="BACKUP", help="restore the stores from a completed backup")


def run(args):
    home = (args.home or Path.home()).absolute()
    mode = "restore" if args.restore is not None else "apply" if args.apply else "verify" if args.verify else "dry"
    try:
        declared = homes.load(home)["homes"]
        return harness_remap.execute(args.mapping, home, declared, mode, args.restore)
    except (homes.RegistryError, harness_remap.RemapError) as error:
        print(f"hq remap: {error}", file=sys.stderr)
        return 1
