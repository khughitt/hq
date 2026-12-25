"""`hq sessions` ANSI/TTY/OKLab/WCAG contrast, project-colour, and narrow-picker tests."""
import json
import os
from pathlib import Path
import pty
import subprocess
import sys

import pytest

import harness_stores
from hq_cli import color
from sessions_testing import (  # noqa: F401  (env is a pytest fixture)
    ANSI, SID, SID2, TOOL,
    claude_session, env, history, launched, populate_all, projects, prompt, strip, transcript,
)

DARK = (0x1e, 0x1e, 0x1e)
LIGHT = (0xff, 0xff, 0xff)


def decode(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


CUBE = (0, 95, 135, 175, 215, 255)


def xterm256_rgb(index: int) -> tuple[int, int, int]:
    if index >= 232:
        gray = 8 + 10 * (index - 232)
        return gray, gray, gray
    index -= 16
    return CUBE[index // 36], CUBE[index // 6 % 6], CUBE[index % 6]


def oklab(rgb) -> tuple[float, float, float]:
    r, g, b = (decode(c) for c in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def populate_classes(env) -> None:
    """Every class: both harnesses, both homes, a gone cwd, an archived thread, a spread of ages."""
    populate_all(env)
    claude_session(env.home / ".claude", "cccccccc-3333-4333-8333-000000000003", env.root / "removed",
                   display="gone-cwd", age_s=3 * 86_400)
    history(env.home / ".claude", prompt("dddddddd-4444-4444-8444-000000000004", env.project("alpha"), "old"))
    transcript(env.home / ".claude", "dddddddd-4444-4444-8444-000000000004", age_s=200 * 86_400)
    worktree = env.project("beta") / ".worktrees" / "feature"
    worktree.mkdir(parents=True)
    claude_session(env.home / ".claude", "eeeeeeee-5555-4555-8555-000000000005", worktree, display="in-worktree",
                   age_s=7200)
    claude_session(env.home / ".claude", "ffffffff-6666-4666-8666-000000000006", env.project("beta") / ".worktrees"
                   / "removed", display="gone-worktree", age_s=7300)
    projects(env, al=env.project("alpha"), be=env.project("beta"))
    project_colors(env, al=ALPHA_COLOR)


ALPHA_COLOR = "#2f9fb1"
ALPHA_STAND_IN = 67   # tasks resolver color_256 for #2f9fb1


def project_colors(env, **colors: str) -> None:
    env.extra["TASKS_STUB_COLORS"] = json.dumps(colors)
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({prefix: ALPHA_STAND_IN for prefix in colors})


def test_default_never_and_auto_into_a_pipe_are_plain(env):
    populate_classes(env)
    for args in ((), ("--color", "auto"), ("--color", "never")):
        result = env.run("sessions", "--archived", *args, COLORTERM="truecolor")
        assert result.returncode == 0, result.stderr
        assert "\x1b" not in result.stdout


def test_color_never_wins_on_a_terminal(env):
    populate_classes(env)
    assert "\x1b" not in run_tty(env, "sessions", "--color", "never")


@pytest.mark.parametrize("colorterm", ["truecolor", "24bit", "", "xterm"])
def test_color_always_strips_to_the_plain_listing_exactly(env, colorterm):
    populate_classes(env)
    plain = env.run("sessions", "--archived", "--color", "never")
    painted = env.run("sessions", "--archived", "--color", "always", COLORTERM=colorterm)
    assert painted.returncode == 0, painted.stderr
    assert "\x1b[" in painted.stdout
    assert strip(painted.stdout) == plain.stdout


def test_color_depth_follows_colorterm(env):
    populate_classes(env)
    truecolor = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    fallback = env.run("sessions", "--color", "always").stdout
    assert "38;2;" in truecolor and "38;5;" not in truecolor
    assert "38;5;" in fallback and "38;2;" not in fallback


def test_color_always_ignores_no_color(env):
    populate_classes(env)
    assert "\x1b[" in env.run("sessions", "--color", "always", NO_COLOR="1").stdout


def run_tty(env, *args: str, **extra: str) -> str:
    """Run hq with stdout on a pseudo-terminal; returns what it wrote there."""
    leader, follower = pty.openpty()
    environment = {"HOME": str(env.home), "PATH": str(env.bin), **env.extra, **extra}
    process = subprocess.run([sys.executable, str(TOOL), *args], env=environment, stdout=follower,
                             stderr=subprocess.PIPE, text=True, cwd=env.root)
    os.close(follower)
    chunks = []
    while True:
        try:
            chunk = os.read(leader, 65536)
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    os.close(leader)
    assert process.returncode == 0, process.stderr
    return b"".join(chunks).decode()


def test_color_auto_paints_a_terminal_and_the_default_does_not(env):
    populate_classes(env)
    assert "\x1b" not in run_tty(env, "sessions")
    assert "\x1b[" in run_tty(env, "sessions", "--color", "auto")
    assert "\x1b[" in run_tty(env, "sessions", HQ_COLOR="auto")


@pytest.mark.parametrize("value, painted", [("0", False), ("1", False), ("", True)])
def test_color_auto_on_a_terminal_follows_no_color(env, value, painted):
    populate_classes(env)
    assert ("\x1b[" in run_tty(env, "sessions", NO_COLOR=value, HQ_COLOR="auto")) is painted
    assert ("\x1b[" in run_tty(env, "sessions", "--color", "auto", NO_COLOR=value)) is painted
    assert "\x1b[" in run_tty(env, "sessions", "--color", "always", NO_COLOR=value)


def row_for(output: str, text: str) -> str:
    return next(line for line in output.splitlines() if text in strip(line))


def test_color_classes(env):
    populate_classes(env)
    out = env.run("sessions", "--archived", "--show-home", "--color", "always", COLORTERM="truecolor").stdout
    painter = color.Painter("truecolor")
    claude, codex = "38;2;217;126;56", "38;2;75;153;215"
    assert f"\x1b[{claude}mclaude\x1b[0m" in row_for(out, "claude-personal")
    assert f"\x1b[{codex}mcodex\x1b[0m" in row_for(out, "codex-personal")
    work = f"\x1b[{color.BOLD};{painter.fg(color.WORK)}mwork\x1b[0m"
    assert work in row_for(out, "claude-work") and work in row_for(out, "codex-work")
    assert "\x1b[0m   personal  \x1b[" in row_for(out, "claude-personal")   # personal stays plain
    gone = row_for(out, "gone-cwd")
    assert "\x1b[1;38;2;219;66;65m(cwd missing)\x1b[0m" in gone
    assert f"\x1b[{color.DIM}m…/removed\x1b[0m" in gone
    archived = row_for(out, "codex-archived")
    cells = [cell for cell in ANSI.split(archived) if cell.strip()]
    codes = ANSI.findall(archived)
    openings = [code for code in codes if code != "\x1b[0m"]
    assert len(openings) == len(cells) and all(code.startswith(f"\x1b[{color.DIM};") or code == f"\x1b[{color.DIM}m"
                                               for code in openings)
    assert f"\x1b[{color.DIM};{codex}mcodex\x1b[0m" in archived


def test_color_worktree_name_is_dimmed(env):
    populate_classes(env)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    listed = row_for(out, "in-worktree")
    assert listed.startswith("be ") and f"\x1b[{color.DIM}m@feature\x1b[0m in-worktree" in listed
    gone = row_for(out, "gone-worktree")
    assert gone.startswith(f"\x1b[{color.DIM}mbe\x1b[0m") and f"\x1b[{color.DIM}m@removed\x1b[0m" in gone


@pytest.mark.parametrize("colorterm, fg", [("truecolor", "38;2;47;159;177"), ("", f"38;5;{ALPHA_STAND_IN}")])
def test_color_project_prefix_takes_its_project_colour(env, colorterm, fg):
    """The prefix, not the worktree and relpath after it, which stay dimmed."""
    alpha = env.project("alpha")
    (alpha / ".worktrees" / "feature" / "src").mkdir(parents=True)
    claude_session(env.home / ".claude", SID, alpha, display="top")
    claude_session(env.home / ".claude", SID2, alpha / ".worktrees" / "feature" / "src", display="below",
                   age_s=60)
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    out = env.run("sessions", "--color", "always", COLORTERM=colorterm).stdout
    assert f"\x1b[{fg}mal\x1b[0m  " in row_for(out, "top")
    below = row_for(out, "below")
    assert below.startswith(f"\x1b[{fg}mal\x1b[0m  ") and f"\x1b[{color.DIM}m@feature/src\x1b[0m below" in below


def test_color_project_prefix_dims_with_a_gone_worktree(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha / ".worktrees" / "removed", display="gone")
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    gone = row_for(out, "gone")
    assert gone.startswith(f"\x1b[{color.DIM};38;2;47;159;177mal\x1b[0m")
    assert f"\x1b[{color.DIM}m@removed\x1b[0m" in gone


def test_color_project_without_a_colour_stays_plain(env):
    alpha, beta = env.project("alpha"), env.project("beta")
    claude_session(env.home / ".claude", SID, alpha, display="coloured")
    claude_session(env.home / ".claude", SID2, beta, display="uncoloured", age_s=60)
    projects(env, al=alpha, be=beta)
    project_colors(env, al=ALPHA_COLOR)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    assert "\x1b[38;2;47;159;177mal\x1b[0m" in row_for(out, "coloured")
    assert next(line for line in out.splitlines() if strip(line).endswith("uncoloured")).startswith("be ")


def test_color_project_prefix_dims_with_its_row(env):
    populate_classes(env)
    out = env.run("sessions", "--archived", "--color", "always", COLORTERM="truecolor", COLUMNS="240").stdout
    assert f"\x1b[{color.DIM};38;2;47;159;177mal\x1b[0m" in row_for(out, "codex-archived")


@pytest.mark.parametrize("value", ["2f9fb1", "#2f9fb", "#2f9fbz", "#2f9fb1x", "#2F9FB1", 7])
def test_malformed_project_colour_is_an_error(env, value):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    project_colors(env, al=value)
    result = env.run("sessions")
    assert result.returncode == 1 and "tasks resolve" in result.stderr and "color" in result.stderr


def test_project_colour_uses_resolver_terminal_index(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha, display="resolved-index")
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"al": 160})
    result = env.run("sessions", "--color", "always")
    assert result.returncode == 0, result.stderr
    assert "\x1b[38;5;160mal\x1b[0m" in row_for(result.stdout, "resolved-index")


@pytest.mark.parametrize("index", [None, True, -1, 256, 67.5, "67"])
def test_malformed_project_terminal_index_is_an_error(env, index):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    env.extra["TASKS_STUB_COLOR_256"] = json.dumps({"al": index})
    result = env.run("sessions")
    assert result.returncode == 1 and "color_256" in result.stderr


def test_missing_project_terminal_index_is_an_error(env):
    alpha = env.project("alpha")
    claude_session(env.home / ".claude", SID, alpha)
    projects(env, al=alpha)
    project_colors(env, al=ALPHA_COLOR)
    env.extra["TASKS_STUB_COLOR_256"] = "{}"
    result = env.run("sessions")
    assert result.returncode == 1 and "color_256" in result.stderr


def test_color_age_cell_takes_the_ramp_of_its_project(env):
    populate_classes(env)
    out = env.run("sessions", "--color", "always", COLORTERM="truecolor").stdout
    painter = color.Painter("truecolor")
    hue = color.Colour((0x2f, 0x9f, 0xb1), ALPHA_STAND_IN)
    assert f"\x1b[{painter.age(200 * 86_400, hue)}m" in row_for(out, " old")
    assert f"\x1b[{painter.age(0, hue)}mnow\x1b[0m" in row_for(out, "claude-personal")
    # A project without a colour, and a cwd outside every project, take the neutral ramp.
    assert f"\x1b[{painter.age(0)}mnow\x1b[0m" in row_for(out, "claude-work")
    assert f"\x1b[{painter.age(3 * 86_400)}m3d\x1b[0m" in row_for(out, "gone-cwd")
    assert painter.age(0, hue) != painter.age(0)


def test_age_position_is_log_scaled_and_clamped():
    assert color.age_position(0) == color.age_position(color.AGE_MIN_S) == 0
    assert color.age_position(color.AGE_MAX_S) == color.age_position(10 * color.AGE_MAX_S) == 1
    hour, day = color.age_position(3600), color.age_position(86_400)
    assert 0.3 < hour < 0.4 and 0.6 < day < 0.7   # linear would put both near 0
    sweep = [color.age_position(color.AGE_MIN_S * 1.01 ** i) for i in range(1200)]
    assert all(a < b for a, b in zip(sweep, sweep[1:]) if b < 1)


def test_age_colormap_is_monotone_in_age():
    """24-bit lightness falls at every doubling of age (finer steps sit inside 8-bit
    rounding). The xterm-256 ladder is walked in order, every step used, and falls in
    chroma, then in lightness where chroma ties (the grays)."""
    doublings = [color.AGE_MIN_S * 2 ** i for i in range(18)]
    lightness = [oklab(color.age_colour(age).rgb)[0] for age in doublings]
    assert all(a > b for a, b in zip(lightness, lightness[1:])), lightness
    fine = [color.AGE_MIN_S * 1.02 ** i for i in range(700)]
    steps = [color.AGE_LADDER.index(color.age_colour(age).index) for age in fine]
    assert all(a <= b for a, b in zip(steps, steps[1:])) and set(steps) == set(range(len(color.AGE_LADDER)))
    # Equal log steps: under ~10m, 2h, 20h, 9d, older (README).
    ages = (5 * 60, 30 * 60, 6 * 3600, 3 * 86_400, 30 * 86_400)
    assert [color.age_colour(age).index for age in ages] == list(color.AGE_LADDER)
    span = color.AGE_MAX_S / color.AGE_MIN_S
    for step in range(1, len(color.AGE_LADDER)):
        edge = color.AGE_MIN_S * span ** (step / len(color.AGE_LADDER))
        assert color.age_colour(edge * 0.999).index == color.AGE_LADDER[step - 1]
        assert color.age_colour(edge * 1.001).index == color.AGE_LADDER[step]

    def chroma_lightness(index):
        lab = oklab(xterm256_rgb(index))
        return round((lab[1] ** 2 + lab[2] ** 2) ** 0.5, 2), lab[0]
    ladder = [chroma_lightness(index) for index in color.AGE_LADDER]
    assert ladder == sorted(ladder, reverse=True) and len(set(ladder)) == len(ladder)


def contrast(a, b) -> float:
    def luminance(rgb):
        r, g, b = (decode(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def test_colors_read_on_dark_and_light_backgrounds():
    ages = [color.AGE_MIN_S * 1.1 ** i for i in range(130)]
    colours = [*(a.colour for a in harness_stores.ADAPTERS if a.colour), color.WORK, *map(color.age_colour, ages)]
    for rgb in [c.rgb for c in colours] + [xterm256_rgb(c.index) for c in colours]:
        assert contrast(rgb, DARK) >= 3 and contrast(rgb, LIGHT) >= 3, rgb


def test_project_ramps_read_on_dark_and_light_backgrounds_in_every_hue():
    """A project may declare any colour, so sweep hues at the vividness projects use and at gray."""
    ages = [color.AGE_MIN_S * 4 ** i for i in range(9)]
    for chroma in (0.0, 0.05, 0.15):
        for hue in range(0, 360, 20):
            project = color.Colour(color.oklch(0.65, chroma, hue), 67)
            for shade in (color.age_colour(age, project) for age in ages):
                for rgb in (shade.rgb, xterm256_rgb(shade.index)):
                    assert contrast(rgb, DARK) >= 3 and contrast(rgb, LIGHT) >= 3, (chroma, hue, rgb)


def test_a_project_ramp_keeps_the_hue_and_fades_with_age():
    import math
    project = color.Colour((0x2f, 0x9f, 0xb1), ALPHA_STAND_IN)
    _, a, b = oklab(project.rgb)
    fresh, old = oklab(color.age_colour(0, project).rgb), oklab(color.age_colour(90 * 86_400, project).rgb)
    assert abs(math.atan2(b, a) - math.atan2(fresh[2], fresh[1])) < 0.1
    assert fresh[0] > old[0] and math.hypot(*fresh[1:]) > 3 * math.hypot(*old[1:])


@pytest.mark.parametrize("pick", [lambda c: c.rgb, lambda c: xterm256_rgb(c.index)], ids=["truecolor", "256"])
def test_harness_hues_are_apart(pick):
    """Every pair of harness colours, since any two can sit side by side in a listing."""
    import itertools
    for first, second in itertools.combinations((a for a in harness_stores.ADAPTERS if a.colour), 2):
        a, b = oklab(pick(first.colour)), oklab(pick(second.colour))
        assert 100 * sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5 >= 15, (first.alias, second.alias)


# Records its argv to $FZF_ARGS, then picks as FZF_STUB does.
FZF_RECORDING = """#!{python}
import json, os, sys
open(os.environ["FZF_ARGS"], "w").write(json.dumps(sys.argv[1:]))
data = sys.stdin.read()
lines = data.split(chr(0)) if "--read0" in sys.argv else data.splitlines()
open(os.environ["FZF_ARGS"] + ".input", "w").write(data)
print(next(line for line in lines if line.split("\\t")[0] == os.environ["FZF_PICK"]))
"""


@pytest.mark.parametrize("when, painted", [("always", True), ("never", False)])
def test_fzf_gets_ansi_only_with_colour(env, tmp_path, when, painted):
    populate_all(env)
    env.script("fzf", FZF_RECORDING.format(python=sys.executable))
    record = tmp_path / "fzf-args.json"
    out = launched(env.run("sessions", "-i", "--color", when, FZF_PICK="1", FZF_ARGS=str(record)))
    assert out["tool"] in ("claude", "codex")
    assert ("--ansi" in json.loads(record.read_text())) is painted
    assert ("\x1b[" in Path(str(record) + ".input").read_text()) is painted


def test_numbered_prompt_is_painted_like_the_listing(env):
    populate_all(env)
    listing = env.run("sessions", "--color", "always", COLUMNS="240").stdout.splitlines()[1:-2]
    assert len(listing) == 4
    result = env.run("sessions", "-i", "--color", "always", input="1\n", COLUMNS="245")
    assert result.returncode == 0, result.stderr
    assert all(f"{n:>3}  {line}" in result.stdout for n, line in enumerate(listing, 1))
    assert "\x1b[" in result.stdout


@pytest.mark.parametrize("fzf", [False, True])
def test_narrow_picker_keeps_each_session_and_its_details(env, tmp_path, fzf):
    alpha = env.project("alpha")
    projects(env, alpha=alpha)
    claude_session(env.home / ".claude", SID, alpha, display="Check the nearby report, then file it")
    record = tmp_path / "fzf-args.json"
    if fzf:
        env.script("fzf", FZF_RECORDING.format(python=sys.executable))
    result = env.run("sessions", "-i", "--color", "never", input="1\n", COLUMNS="28",
                     FZF_PICK="1", FZF_ARGS=str(record))
    assert launched(result)["tool"] == "claude"
    if fzf:
        assert "--read0" in json.loads(record.read_text())
        data = Path(str(record) + ".input").read_text()
        row, end = data.split("\0")
        assert end == "" and row.startswith("1\t")
        details = row.split("\t", 1)[1]
    else:
        details = result.stdout.split("1 of 1 shown")[0]
        assert details.count("1  alpha") == 1
    assert "alpha" in details and "claude" in details and SID[:8] in details
    assert "Check the nearby" in details
    assert "\n" in details and all(len(line) <= 28 for line in details.splitlines())
