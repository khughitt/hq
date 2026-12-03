"""Colour for `hq sessions` and `hq usage`: class hues and one vivid-to-gray ramp, used as
the sessions age colormap and the usage reset colormap.

Colours are defined in OKLCH and kept inside the lightness band where text reads at
3:1 or better on both a dark and a light terminal background. Output is 24-bit when
COLORTERM says the terminal takes it; otherwise each colour has a hand-picked xterm-256
stand-in from the entries that pass the same check. Project RGB colours and their
terminal stand-ins both come from `tasks resolve`."""
import math
import re
import unicodedata
from dataclasses import dataclass

import palette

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


def age_colour(age_s: float) -> Colour:
    return ramp_colour(age_position(age_s))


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

    def age(self, age_s: float) -> str:
        return self.fg(age_colour(age_s))

    def paint(self, text: str, *params: str) -> str:
        if self.depth is None or not text or not params:
            return text
        return f"\x1b[{';'.join(params)}m{text}\x1b[0m"


def display_width(text: str) -> int:
    plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return sum(0 if unicodedata.category(char) in {"Mn", "Me", "Cf"} else
               2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in plain)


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
