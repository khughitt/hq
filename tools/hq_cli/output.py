"""The output controls every hq command shares, as ops docs/cli-conventions.md defines them:
`--json`, `--pretty` and `--color` before or after the command, `HQ_FORMAT` and `HQ_COLOR`,
and `HQ_TEXT_SIZING` for kitty text sizing."""
import argparse
from collections.abc import Iterator, Mapping
import json
import shutil
import sys

from . import color

__all__ = ["OutputError", "add_flags", "check", "fail", "painter", "text_sizing", "terminal_width", "wants_json"]

FORMATS = ("json", "pretty")
WHEN = ("auto", "always", "never")
UNKNOWN_WIDTH = 100


class OutputError(ValueError):
    """An environment setting holds a value outside its closed set."""


def _parsers(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    yield parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                yield from _parsers(child)


def add_flags(top: argparse.ArgumentParser) -> None:
    """Add the controls to a finished parser and every command under it. A command's own
    copy sets nothing when absent, so a flag given before the command keeps its value."""
    for parser in _parsers(top):
        default = {} if parser is top else {"default": argparse.SUPPRESS}
        parser.color = False   # argparse's own coloured help; hq paints only when asked
        parser.add_argument("--json", action="store_true", help="JSON output (also HQ_FORMAT=json)", **default)
        parser.add_argument("--pretty", action="store_true",
                            help="text for a person (also HQ_FORMAT=pretty)", **default)
        parser.add_argument("--color", choices=WHEN,
                            help="color pretty output: auto (when stdout is a terminal and NO_COLOR is unset "
                                 "or empty), always, or never (the default; also HQ_COLOR)", **default)


def _setting(env: Mapping[str, str], name: str, allowed: tuple[str, ...]) -> str | None:
    value = env.get(name)
    if value is not None and value not in allowed:
        raise OutputError(f"{name} must be one of {', '.join(allowed)}, not {value!r}")
    return value


def check(env: Mapping[str, str]) -> None:
    """Refuse an invalid setting even when a flag outranks it."""
    _setting(env, "HQ_FORMAT", FORMATS)
    _setting(env, "HQ_COLOR", WHEN)
    _setting(env, "HQ_TEXT_SIZING", WHEN)


def wants_json(args: argparse.Namespace, env: Mapping[str, str], default: str) -> bool:
    """A flag, then HQ_FORMAT, then the command's default."""
    if args.json or args.pretty:
        return args.json
    return (_setting(env, "HQ_FORMAT", FORMATS) or default) == "json"


def painter(args: argparse.Namespace, env: Mapping[str, str], isatty: bool) -> color.Painter:
    """A flag wins; without one a nonempty NO_COLOR suppresses colour, then HQ_COLOR applies."""
    when = args.color
    if when is None:
        when = "never" if env.get("NO_COLOR") else _setting(env, "HQ_COLOR", WHEN) or "never"
    return color.painter(when, isatty, env)


def text_sizing(env: Mapping[str, str], isatty: bool, paint: color.Painter) -> bool:
    """Whether names may use kitty text sizing. `auto` needs colour on a kitty terminal
    outside tmux, as in tasks."""
    choice = _setting(env, "HQ_TEXT_SIZING", WHEN) or "auto"
    if paint.depth is None or choice == "never":
        return False
    return choice == "always" or (isatty and env.get("TERM") == "xterm-kitty" and not env.get("TMUX"))


def terminal_width() -> int:
    return shutil.get_terminal_size((UNKNOWN_WIDTH, 0)).columns


def fail(message: str, kind: str, as_json: bool) -> None:
    print(json.dumps({"error": {"kind": kind, "detail": message}}) if as_json else f"hq: {message}",
          file=sys.stderr)
