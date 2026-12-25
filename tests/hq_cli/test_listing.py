"""Layouts of the pretty `hq sessions` listing: one line, two lines, narrow, and scaled names."""
import json
import re

import pytest

from hq_cli import color
from sessions_testing import (  # noqa: F401  (env is a pytest fixture)
    SID, SID2, TID, claude_session, codex_db, env, projects, stub_list, strip, thread,
)

PROMPT = "Improve the listing 漢字 so that each row leads with its project and says what the session is about " * 2
OSC_66 = re.compile(r"\x1b\]66;([^;]*);([^\x07]*)\x07")


@pytest.fixture
def listing(env):
    alpha, longer = env.project("alpha"), env.project("longer")
    claude_session(env.home / ".claude", SID, alpha, display=PROMPT)
    claude_session(env.home / ".claude", SID2, longer, display="short", age_s=3600)
    codex_db(env.home / ".codex", [thread(env.home / ".codex", TID, env.root / "gone", age_s=7200, name="outside")])
    projects(env, al=alpha, longer=longer)
    env.extra["TASKS_STUB_COLORS"] = json.dumps({"al": "#2f9fb1"})
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"al": 67})
    env.extra["TASKS_STUB_TOTALS"] = json.dumps({"al": 1500, "longer": 3, "other": 40})
    stub_list(env, {"id": "al-abcdef", "title": "Contract output for the session listing", "status": "doing",
                    "claim": {"session": f"claude-code:{SID}", "live": True, "seen": "2026-12-25T10:00:00Z"}})
    return env


def shown(env, width: int, *args: str, **extra) -> list[str]:
    result = env.run("sessions", *args, COLUMNS=str(width), **extra)
    assert result.returncode == 0, result.stderr
    return result.stdout.split("\n\n")[0].splitlines()


@pytest.mark.parametrize("width", [30, 40, 60, 80, 100, 140, 200])
def test_no_line_passes_the_terminal_and_colour_changes_no_text(listing, width):
    plain = shown(listing, width)
    assert all(color.display_width(line) <= width for line in plain), plain
    assert [strip(line) for line in shown(listing, width, "--color", "always")] == plain


def test_a_wide_terminal_takes_one_line_per_session(listing):
    lines = shown(listing, 160)
    assert len(lines) == 4   # the heading and three sessions
    assert lines[1].split()[:5] == ["al", "claude", SID[:8], "now", "al-abcdef"]
    assert "Contract output" in lines[1] and "Improve the listing" in lines[1]


def test_at_100_columns_the_prompt_takes_the_second_line(listing):
    lines = shown(listing, 100)
    assert len(lines) == 8 and lines[1] == "  prompt"
    assert lines[2].endswith("Contract output for the session listing")
    assert lines[3].startswith("  Improve the listing") and lines[3].endswith("…")
    assert lines[5] == "  short"
    assert lines[7] == "  (cwd missing) outside"


def test_a_piped_listing_assumes_100_columns(listing):
    del listing.extra["COLUMNS"]
    result = listing.run("sessions")
    assert result.stdout.split("\n\n")[0].splitlines() == shown(listing, 100)


def scaled(env, width: int, **extra) -> str:
    result = env.run("sessions", "--color", "always", COLUMNS=str(width),
                     **{"HQ_TEXT_SIZING": "always", "COLORTERM": "truecolor", **extra})
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_scaled_names_follow_project_totals(listing):
    found = OSC_66.findall(scaled(listing, 120))
    assert found == [("s=2", "al"), ("s=2:n=3:d=5:w=4:v=2", "longer")]   # 6 cells at 3/5 need 4


def test_a_scaled_row_moves_past_the_name_on_both_lines(listing):
    out = scaled(listing, 120)
    blocks = re.findall(r"\n\x1b\[1A([^\n]*)\n\x1b\[(\d+)C([^\n]*)", out)
    assert len(blocks) == 3
    for first, column, second in blocks:
        name = "".join(text for _, text in OSC_66.findall(first))
        spec = [controls for controls, _ in OSC_66.findall(first)]
        width = sum(2 * int(m[1]) if (m := re.search(r"w=(\d+)", s)) else 2 * len(name) for s in spec)
        rest = strip(OSC_66.sub("", first))
        if spec:
            assert width + len(rest) - len(rest.lstrip()) == int(column)
        assert int(column) + color.display_width(strip(second)) <= 120
        assert width + color.display_width(rest) <= 120
    assert "Improve the listing" in blocks[0][2] and "short" in blocks[1][2]


@pytest.mark.parametrize("extra", [{"HQ_TEXT_SIZING": "never"}, {"HQ_TEXT_SIZING": "auto"},
                                   {"HQ_TEXT_SIZING": "auto", "TERM": "xterm-kitty"}])
def test_names_stay_plain_without_a_kitty_terminal(listing, extra):
    assert "\x1b]66" not in scaled(listing, 120, **extra)   # a pipe is not one


def test_names_stay_plain_without_colour_or_room(listing):
    assert "\x1b]66" not in listing.run("sessions", HQ_TEXT_SIZING="always").stdout
    assert "\x1b]66" not in scaled(listing, 40)


def test_auto_sizing_needs_kitty_outside_tmux():
    from hq_cli import output
    painted, plain = color.Painter("truecolor"), color.Painter(None)
    kitty = {"TERM": "xterm-kitty"}
    assert output.text_sizing(kitty, True, painted)
    assert not output.text_sizing({**kitty, "TMUX": "/tmp/x"}, True, painted)
    assert not output.text_sizing({"TERM": "xterm-256color"}, True, painted)
    assert not output.text_sizing(kitty, False, painted) and not output.text_sizing(kitty, True, plain)


def test_the_picker_never_scales_names(listing):
    result = listing.run("sessions", "-i", "--color", "always", input="1\n", HQ_TEXT_SIZING="always")
    assert result.returncode == 0, result.stderr
    assert "\x1b]66" not in result.stdout


def test_nothing_follows_a_part_that_was_cut():
    """The cut leaves two spare cells here: before a wide character, and after a space."""
    from hq_cli.table import Cell, clip_parts
    assert clip_parts([Cell("aaa 漢x"), Cell("next")], 6) == [Cell("aaa…")]
    assert clip_parts([Cell("aaa"), Cell("next")], 6) == [Cell("aaa"), Cell("n…")]
