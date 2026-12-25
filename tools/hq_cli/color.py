"""Colour for `hq sessions` and `hq usage`: class hues and one vivid-to-gray ramp, used as
the sessions age colormap and the usage reset colormap. A project's sessions take the
ramp in that project's hue. Names can be scaled with kitty text sizing.

Colours are defined in OKLCH and kept inside the lightness band where text reads at
3:1 or better on both a dark and a light terminal background. Output is 24-bit when
COLORTERM says the terminal takes it; otherwise each colour has a hand-picked xterm-256
stand-in from the entries that pass the same check. Project RGB colours and their
terminal stand-ins both come from `tasks resolve`."""
import math
import re
import unicodedata
from dataclasses import dataclass
from functools import cache

import palette

__all__ = ["BOLD", "Colour", "DIM", "Painter", "WORK", "age_colour", "beside_scaled", "char_width",
           "display_width", "harness_colour", "pack_fields", "painter", "project_colour", "ramp_colour", "reset_colour",
           "scaled_name"]

RGB = tuple[int, int, int]

# Age scale: log-spaced from a minute to 90 days; older rows take the oldest colour.
AGE_MIN_S = 60
AGE_MAX_S = 90 * 86_400
# One hue, newest vivid and lighter, oldest near gray and darker (OKLCH L, C).
AGE_HUE = 175
AGE_NEW = (0.65, 0.10)
AGE_OLD = (0.52, 0.015)


def oklch(lightness: float, chroma: float, hue: float) -> RGB:
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
              -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
              -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_)
    r, g, b = (round(255 * encode(min(1.0, max(0.0, c)))) for c in linear)
    return r, g, b


def encode(linear: float) -> float:
    return 12.92 * linear if linear <= 0.0031308 else 1.055 * linear ** (1 / 2.4) - 0.055


def decode(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def oklab(rgb: RGB) -> tuple[float, float, float]:
    r, g, b = (decode(c) for c in rgb)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


@dataclass(frozen=True)
class Colour:
    rgb: RGB
    index: int   # the xterm-256 stand-in


def project_colour(text: str, index: int) -> Colour:
    """Read tasks' RGB and xterm-256 index; ValueError for malformed values."""
    if not isinstance(text, str) or not re.fullmatch(r"#[0-9a-f]{6}", text):
        raise ValueError(f"{text!r} is not #rrggbb")
    rgb = (int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16))
    if type(index) is not int or not 0 <= index <= 255:
        raise ValueError(f"color_256 {index!r} is not an integer in 0..255")
    return Colour(rgb, index)


PALETTE = palette.load()
WORK = Colour(oklch(0.64, 0.16, 335), 169)


def harness_colour(name: str) -> Colour | None:
    colour = PALETTE.harness(name)
    return Colour(colour.rgb, colour.xterm) if colour else None


# The age ramp in xterm-256, in equal steps of the log scale (under ~10m, 2h, 20h, 9d,
# older). No legible vivid teal there is lighter than the grays, so the ladder falls in
# chroma, from teal to gray, and the two grays fall in lightness. They are close (3.5
# OKLab dE), but the next darker gray, 241, is under 3:1 on a dark background.
AGE_LADDER = (29, 30, 66, 243, 242)


def age_position(age_s: float) -> float:
    """0 for a minute old or newer, 1 for AGE_MAX_S or older, log-linear between."""
    if age_s <= AGE_MIN_S:
        return 0.0
    return min(1.0, math.log(age_s / AGE_MIN_S) / math.log(AGE_MAX_S / AGE_MIN_S))


def ramp_colour(t: float) -> Colour:
    """0 is the vivid end, 1 the gray end; values outside are clamped."""
    t = min(1.0, max(0.0, t))
    rgb = oklch(AGE_NEW[0] + t * (AGE_OLD[0] - AGE_NEW[0]), AGE_NEW[1] + t * (AGE_OLD[1] - AGE_NEW[1]), AGE_HUE)
    return Colour(rgb, AGE_LADDER[min(len(AGE_LADDER) - 1, int(t * len(AGE_LADDER)))])


def age_colour(age_s: float, project: Colour | None = None) -> Colour:
    """In the project's own hue when it has one, so a project's rows read as a group."""
    if project is None:
        return ramp_colour(age_position(age_s))
    return project_ramp(project.rgb, age_position(age_s))


# xterm-256 entries that keep 3:1 contrast on both a dark (#1e1e1e) and a white background:
# their relative luminance lies between those two limits.
LEGIBLE_LUMINANCE = (3 * (0.2126 * decode(0x1e) + 0.7152 * decode(0x1e) + 0.0722 * decode(0x1e) + 0.05) - 0.05,
                     1.05 / 3 - 0.05)


def xterm_rgb(index: int) -> RGB:
    if index >= 232:
        return (8 + 10 * (index - 232),) * 3
    levels = (0, 95, 135, 175, 215, 255)
    index -= 16
    return levels[index // 36], levels[index // 6 % 6], levels[index % 6]


@cache
def _legible_xterm() -> dict[int, tuple[float, float, float]]:
    low, high = LEGIBLE_LUMINANCE
    return {index: oklab(xterm_rgb(index)) for index in range(16, 256)
            if low <= sum(w * decode(c) for w, c in zip((0.2126, 0.7152, 0.0722), xterm_rgb(index))) <= high}


@cache
def project_ramp(rgb: RGB, t: float) -> Colour:
    """The age ramp turned to a project's hue, no more vivid than the project's own colour."""
    _, a, b = oklab(rgb)
    vivid = min(math.hypot(a, b), AGE_NEW[1])
    shade = oklch(AGE_NEW[0] + t * (AGE_OLD[0] - AGE_NEW[0]), vivid + t * (min(vivid, AGE_OLD[1]) - vivid),
                  math.degrees(math.atan2(b, a)))
    lab = oklab(shade)
    index = min(_legible_xterm().items(), key=lambda entry: math.dist(entry[1], lab))[0]
    return Colour(shade, index)


def reset_colour(ahead: float) -> Colour:
    """A quota reset by the fraction of its window still ahead, linear: a whole window
    ahead (the window just began) is vivid, a reset about to happen is gray."""
    return ramp_colour(1.0 - ahead)


DIM = PALETTE.roles["muted"].sgr
BOLD = "1"


@dataclass(frozen=True)
class Painter:
    """Wraps text in SGR codes; `depth` None paints nothing."""
    depth: str | None   # None, "truecolor" or "256"

    def fg(self, colour: Colour) -> str:
        if self.depth == "truecolor":
            return "38;2;{};{};{}".format(*colour.rgb)
        return f"38;5;{colour.index}"

    def role(self, name: str) -> tuple[str, ...]:
        role = PALETTE.roles[name]
        params = (role.sgr,) if role.sgr else ()
        if role.colour:
            params += (self.fg(Colour(role.colour.rgb, role.colour.xterm)),)
        return params

    def age(self, age_s: float, project: Colour | None = None) -> str:
        return self.fg(age_colour(age_s, project))

    def paint(self, text: str, *params: str) -> str:
        if self.depth is None or not text or not params:
            return text
        return f"\x1b[{';'.join(params)}m{text}\x1b[0m"


def char_width(char: str) -> int:
    if unicodedata.category(char) in {"Mn", "Me", "Cf"}:
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def display_width(text: str) -> int:
    return sum(map(char_width, re.sub(r"\x1b\[[0-9;]*m", "", text)))


# kitty text sizing (OSC 66), as `tasks projects` draws names: a block two rows tall holding
# text at up to twice the normal size, in log-spaced fractions of that.
NAME_ROWS = 2
NAME_SIZES = ((3, 5), (2, 3), (3, 4), (5, 6), (1, 1))
KITTY_RUN = 7   # kitty limits a run's explicit width to seven scaled cells
EMOJI = "\U0001f000"   # the first of the blocks that hold emoji, some of them one cell wide
EMOJI_STYLE = "\ufe0f"   # asks for the emoji form of the character before it


def scaled_name(name: str, total: int, largest: int) -> tuple[str, int]:
    """An ASCII project prefix scaled by its share of the largest total on a log scale,
    centred over its two rows, and the terminal cells it takes."""
    along = math.log1p(total) / math.log1p(largest) if largest else 1
    top, bottom = NAME_SIZES[min(int(along * len(NAME_SIZES)), len(NAME_SIZES) - 1)]
    if top == bottom:
        return f"\x1b]66;s={NAME_ROWS};{name}\x07", NAME_ROWS * len(name)
    length = KITTY_RUN * bottom // top
    text, cells = "", 0
    for start in range(0, len(name), length):
        run = name[start:start + length]
        width = math.ceil(len(run) * top / bottom)
        text += f"\x1b]66;s={NAME_ROWS}:n={top}:d={bottom}:w={width}:v=2;{run}\x07"
        cells += NAME_ROWS * width
    return text, cells


def beside_scaled(text: str, *, right: bool = False) -> tuple[str, int]:
    """Text at normal size, centred over the two rows of a scaled name so that both share a
    midline, and the terminal cells it takes: always an even number, as a run at half scale
    fills whole scaled cells. An odd run takes a blank cell, before it when the text is
    aligned `right`. Wide characters and emoji each get a run of their own: kitty spaces the
    first unevenly within one, and draws a run holding an emoji and other text as empty boxes."""
    runs: list[list] = []   # text, cells, whether it is closed
    for char, after in zip(text, text[1:] + " "):
        width = char_width(char)
        alone = width == 2 or char >= EMOJI or after == EMOJI_STYLE
        if width and (not runs or runs[-1][2] or alone or runs[-1][1] == NAME_ROWS * KITTY_RUN):
            runs.append(["", 0, alone])
        if runs:   # a zero-width character stays with the one before it
            runs[-1][0] += char
            runs[-1][1] += width
    drawn, total = "", 0
    for run, cells, _ in runs:
        scaled = math.ceil(cells / NAME_ROWS)
        blank = " " * (NAME_ROWS * scaled - cells)
        drawn += f"\x1b]66;s={NAME_ROWS}:n=1:d={NAME_ROWS}:w={scaled}:v=2;{blank + run if right else run + blank}\x07"
        total += NAME_ROWS * scaled
    return drawn, total


def pack_fields(fields, width: int, *, indent: str = "") -> list[str]:
    """Use field boundaries to reflow a row, even when the fields carry SGR."""
    lines = []
    line = indent
    for field in (field for field in fields if field):
        candidate = f"{line}  {field}" if line != indent else indent + field
        if line != indent and display_width(candidate) > width:
            lines.append(line)
            line = indent + field
        else:
            line = candidate
    if line != indent:
        lines.append(line)
    return lines


def painter(when: str, isatty: bool, environ: dict[str, str]) -> Painter:
    """`always` and `never` win; `auto` paints a terminal unless NO_COLOR is set."""
    on = when == "always" or (when == "auto" and isatty and not environ.get("NO_COLOR"))
    if not on:
        return Painter(None)
    return Painter("truecolor" if environ.get("COLORTERM") in ("truecolor", "24bit") else "256")
