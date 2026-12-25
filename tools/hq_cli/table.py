"""Aligned cells for hq's pretty output: text is measured and clipped plain, then painted."""
from collections.abc import Sequence
from dataclasses import dataclass

from .color import Painter, char_width, display_width

__all__ = ["Cell", "clip", "clip_parts", "column_widths", "line"]

GAP = "  "


@dataclass(frozen=True)
class Cell:
    text: str
    params: tuple[str, ...] = ()   # SGR parameters
    right: bool = False


def clip(text: str, width: int) -> str:
    """At most `width` display cells, ending in an ellipsis when text was cut."""
    if display_width(text) <= width:
        return text
    used, kept = 0, ""
    for char in text:
        used += char_width(char)
        if used > width - 1:
            break
        kept += char
    return kept.rstrip() + "…" if width > 0 else ""


def clip_parts(parts: Sequence[Cell], width: int) -> list[Cell]:
    """Space-separated parts within `width` cells: the part that crosses the edge is cut and
    the rest dropped."""
    kept: list[Cell] = []
    for part in parts:
        text = clip(part.text, width)
        if not text:
            break
        kept.append(Cell(text, part.params))
        if text != part.text:
            break
        width -= display_width(text) + 1
    return kept


def column_widths(rows: Sequence[Sequence[Cell]]) -> list[int]:
    return [max(display_width(cell.text) for cell in column) for column in zip(*rows, strict=True)]


def line(cells: Sequence[Cell], widths: Sequence[int], painter: Painter) -> str:
    """One row, padded outside the escapes so styling never changes visible cells."""
    padded = []
    for cell, width in zip(cells, widths, strict=True):
        pad = " " * (width - display_width(cell.text))
        text = painter.paint(cell.text, *cell.params)
        padded.append(pad + text if cell.right else text + pad)
    return GAP.join(padded).rstrip()
