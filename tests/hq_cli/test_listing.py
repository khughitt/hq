"""Layouts of the pretty `hq sessions` listing: two text columns, one, none, and scaled names."""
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


@pytest.mark.parametrize("width", [1, 2, 30, 40, 60, 80, 100, 140, 200])
def test_no_line_passes_the_terminal_and_colour_changes_no_text(listing, width):
    plain = shown(listing, width)
    if width >= 30:   # a single field can be wider than that
        assert all(color.display_width(line) <= width for line in plain), plain
    assert [strip(line) for line in shown(listing, width, "--color", "always")] == plain


def test_a_wide_terminal_takes_one_line_per_session(listing):
    lines = shown(listing, 160)
    assert len(lines) == 4   # the heading and three sessions
    assert lines[1].split()[:5] == ["al", "claude", SID[:8], "now", "al-abcdef"]
    assert "Contract output" in lines[1] and "Improve the listing" in lines[1]


def test_at_100_columns_a_session_shows_its_title_or_its_prompt(listing):
    head, linked, unlinked, outside = shown(listing, 100)
    column = head.index("title or prompt")
    assert linked[column:] == "Contract output for the session listing"
    assert unlinked[column:] == "short" and outside[column:] == "(cwd missing) outside"


def test_without_a_linked_task_the_text_is_the_prompt(listing):
    stub_list(listing)
    for width in (100, 160):
        head, first, *_ = shown(listing, width)
        assert first[head.index("prompt"):].startswith("Improve the listing") and first.endswith("…")
        assert "title" not in head


def test_text_goes_below_the_columns_only_without_room_beside_them(listing):
    """The columns and their gaps take 45 cells here, and text needs 16."""
    assert len(shown(listing, 61)) == 4
    lines = shown(listing, 60)
    assert len(lines) == 8 and lines[1] == "  title or prompt"
    assert lines[3] == "  Contract output for the session listing" and lines[5] == "  short"


def test_text_below_the_columns_takes_the_terminal_width(listing):
    listing.extra["TASKS_STUB_TOTALS"] = "{}"
    alpha = listing.project("a-project-with-a-name-of-forty-characters")
    claude_session(listing.home / ".claude", SID, alpha, display=PROMPT)
    projects(listing, **{"p" * 40: alpha})
    stub_list(listing)
    lines = shown(listing, 80)
    assert lines[1] == "  prompt" and 78 <= color.display_width(lines[3]) <= 80


@pytest.mark.parametrize("width", [100, 160])
def test_a_long_location_leaves_room_for_the_text(env, width):
    alpha = env.project("alpha")
    deep = alpha / ".worktrees" / ("w" * 60) / ("d" * 60)
    deep.mkdir(parents=True)
    claude_session(env.home / ".claude", SID, deep, display="still shown")
    projects(env, al=alpha)
    stub_list(env, {"id": "al-abcdef", "title": "Contract output", "status": "doing",
                    "claim": {"session": f"claude-code:{SID}", "live": True, "seen": "2026-12-25T10:00:00Z"}})
    line = shown(env, width)[1]
    assert "@www" in line and line.endswith("… Contract output" if width == 100 else "… still shown")


def test_a_worktree_named_for_the_shown_task_is_not_repeated(env):
    alpha = env.project("alpha")
    for name in ("al-abcdef", "other"):
        (alpha / ".worktrees" / name / "src").mkdir(parents=True)
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / "al-abcdef" / "src", display="mine")
    claude_session(env.home / ".claude", SID2, alpha / ".worktrees" / "other", display="theirs")
    projects(env, al=alpha)
    stub_list(env, {"id": "al-abcdef", "title": "Contract output", "status": "doing"})
    lines = "\n".join(shown(env, 160))
    assert "/src mine" in lines and "@al-abcdef" not in lines and "@other theirs" in lines


def test_a_piped_listing_assumes_100_columns(listing):
    del listing.extra["COLUMNS"]
    result = listing.run("sessions")
    assert result.stdout.split("\n\n")[0].splitlines() == shown(listing, 100)


def scaled(env, width: int, **extra) -> str:
    result = env.run("sessions", "--color", "always", COLUMNS=str(width),
                     **{"HQ_TEXT_SIZING": "always", "COLORTERM": "truecolor", **extra})
    assert result.returncode == 0, result.stderr
    return result.stdout


BESIDE = re.compile(r"s=2:n=1:d=2:w=([1-7]):v=2")


def blocks(out: str) -> list[str]:
    """Each session's text, between moves that make its two terminal rows and pass the second."""
    return re.findall(r"\n\x1b\[1A([^\n]*)\n\n", out)


def cells(block: str) -> int:
    """Terminal cells of a block: scaled runs by their width, spaces between them by count."""
    sized = sum(2 * int(m[1]) if (m := re.search(r"w=(\d+)", controls)) else 2 * len(text)
                for controls, text in OSC_66.findall(block))
    return sized + color.display_width(strip(OSC_66.sub("", block)))


def test_scaled_names_follow_project_totals(listing):
    found = [OSC_66.findall(block)[0] for block in blocks(scaled(listing, 120))]
    assert found[:2] == [("s=2", "al"), ("s=2:n=3:d=5:w=4:v=2", "longer")]   # 6 cells at 3/5 need 4
    assert found[2] == ("s=2:n=1:d=2:w=3:v=2", "…/gone")   # no project, so normal size


@pytest.mark.parametrize("width", [75, 100, 101, 120, 160, 161])
def test_all_text_beside_a_scaled_name_is_centred_on_it(listing, width):
    out = scaled(listing, width)
    found = blocks(out)
    assert len(found) == 3
    for block in found:
        assert not strip(OSC_66.sub("", block)).strip()   # nothing but spaces outside the runs
        for controls, text in OSC_66.findall(block)[1:]:
            assert 2 * int(BESIDE.fullmatch(controls)[1]) == color.display_width(text)
        assert cells(block) <= width
    head = strip(out.splitlines()[0])
    for name in ("harness", "session", "task"):
        value = {"harness": "claude", "session": SID[:8], "task": "al-abcdef"}[name]
        # A task id is wider than one run, so match its first characters.
        before = found[0][:re.search(rf";{value[:8]}", found[0]).start()]
        assert cells(before[:before.rindex("\x1b]66")]) == head.index(name)


def test_one_cell_separates_the_parts_of_a_scaled_text(env):
    """An odd part ends in a blank cell of its own; an even one does not."""
    alpha = env.project("alpha")
    for name in ("odds", "src", "ab漢"):   # five cells with the slash, four, and a blank inside
        (alpha / name).mkdir()
    claude_session(env.home / ".claude", SID, alpha / "odds", display="first")
    claude_session(env.home / ".claude", SID2, alpha / "src", display="second", age_s=60)
    projects(env, al=alpha)
    env.extra["TASKS_STUB_TOTALS"] = json.dumps({"al": 9})
    claude_session(env.home / ".claude", "c" * 8 + SID[8:], alpha / "ab漢", display="third", age_s=120)
    first, second, third = (strip(OSC_66.sub(r"\2", block)) for block in blocks(scaled(env, 120)))
    assert "  /odds first" in first and "  /src second" in second and "/ab 漢 third" in third


def test_a_scaled_title_that_fits_is_not_cut(listing):
    title = "a漢b漢c漢d漢"   # twelve cells, and sixteen once each odd run takes a blank
    stub_list(listing, {"id": "al-abcdef", "title": title, "status": "doing",
                        "claim": {"session": f"claude-code:{SID}", "live": True, "seen": "2026-12-25T10:00:00Z"}})
    assert title in OSC_66.sub(r"\2", blocks(scaled(listing, 160))[0]).replace(" ", "")


def test_a_scaled_listing_shows_the_text_of_a_plain_one(listing):
    for block, plain in zip(blocks(scaled(listing, 170)), shown(listing, 160)[1:]):
        words = "".join(text for _, text in OSC_66.findall(block))
        assert re.sub(r"\s", "", words)[:60] == re.sub(r"\s", "", plain)[:60]


@pytest.mark.parametrize("text", ["a", "even", "odd", "漢字", "a漢" * 9, "a" + "漢" * 20, "e\u0301" * 30, "x" * 57,
                                  "an emoji 🎉 between", "a 🗑 b"])
def test_centred_runs_hold_whole_scaled_cells(text):
    drawn, taken = color.beside_scaled(text)
    runs = OSC_66.findall(drawn)
    assert "".join(run for _, run in runs).replace(" ", "") == text.replace(" ", "")
    assert OSC_66.sub("", drawn) == "" and not any(run.startswith("\u0301") for _, run in runs)
    widths = [2 * int(BESIDE.fullmatch(controls)[1]) for controls, _ in runs]
    assert widths == [color.display_width(run) for _, run in runs] and taken == sum(widths)


def test_a_wide_character_or_an_emoji_shares_no_run():
    """kitty draws a run holding an emoji and other text as empty boxes."""
    def runs(text):
        return [run for _, run in OSC_66.findall(color.beside_scaled(text)[0])]
    assert runs("ok 漢字 🎉🎉 go") == ["ok  ", "漢", "字", "  ", "🎉", "🎉", " go "]
    assert runs("a 🗑\ufe0f b") == ["a ", "🗑\ufe0f ", " b"]
    assert runs("a → b ✓") == ["a → b ✓ "]
    assert runs("⚠\ufe0f ok 1\ufe0f\u20e3") == ["⚠\ufe0f ", " ok ", "1\ufe0f\u20e3 "]


def test_a_right_aligned_run_takes_its_blank_cell_first():
    assert color.beside_scaled("now", right=True) == ("\x1b]66;s=2:n=1:d=2:w=2:v=2; now\x07", 4)
    assert color.beside_scaled("now") == ("\x1b]66;s=2:n=1:d=2:w=2:v=2;now \x07", 4)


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
