"""The places that the drawing sheet of KiCad takes on a page: its frame, its title block, other parts.

KiCad draws them: a plot of the sheet with the drawing sheet has more items than a plot without it. Thus
the places are correct for each drawing sheet, also for the one of a project. With no window, the page
settings of the API give no path for a schematic whose project has an own one.
"""

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .board_reader import number
from .schematic_picture import plot_sheet
from .session import KicadError

# The left, the top, the right and the bottom edge in mm.
Box = tuple[float, float, float, float]

_PAIR = re.compile(r"([-0-9.]+)[ ,]+([-0-9.]+)")
# Parts that are nearer than one step of the drawing grid are one area: no item goes between them.
_GAP = 2.54
# A line that touches the frame is not in it. A single line in the frame (a centering mark) takes no area.
_THIN = 0.1


@dataclass(frozen=True)
class DrawingSheet:
    """The inside of the frame, and the areas in it that the drawing sheet takes, the largest first.

    frame: None when the drawing sheet has no rectangle around the page.
    """

    frame: Box | None
    taken: tuple[Box, ...] = ()

    def text(self) -> str:
        """The places for a drawing, as [left, top, right, bottom]."""
        if self.frame is None:
            return (
                "The drawing sheet has no rectangle as its frame: look at the picture of the sheet"
            )
        text = f"Inside of the frame: {_shown(self.frame)}"
        if not self.taken:
            return f"{text}. The drawing sheet has no title block"
        areas = ", ".join(map(_shown, self.taken))
        return f"{text}. Title block and other parts of the drawing sheet: {areas}"


def drawing_sheet_of(schematic: Any, sheet: Any) -> DrawingSheet:
    """The places of the drawing sheet on a sheet of the schematic.

    Raises:
        KicadError: KiCad did not plot the sheet.
    """
    return read_drawing_sheet(
        plot_sheet(schematic, sheet), plot_sheet(schematic, sheet, drawing_sheet=False)
    )


def read_drawing_sheet(svg: str, without: str) -> DrawingSheet:
    """The places of the drawing sheet from the plots of a sheet with it and without it."""
    root, view = _parse(svg), view_of(svg)
    drawn = Counter(_outlines(root)) - Counter(_outlines(_parse(without)))
    boxes, frames = [], []
    for points in drawn:
        xs, ys = {x for x, _ in points}, {y for _, y in points}
        box = (min(xs), min(ys), max(xs), max(ys))
        boxes.append(box)
        large = box[2] - box[0] > view[2] / 2 and box[3] - box[1] > view[3] / 2
        if large and len(xs) == len(ys) == 2 and len(points) >= 4:
            frames.append(box)
    if not frames:
        return DrawingSheet(None)
    frame = min(frames, key=_area)
    inside = [_common(box, frame) for box in boxes if box not in frames and _in(box, frame)]
    areas = [box for box in _joined(inside) if min(box[2] - box[0], box[3] - box[1]) > _THIN]
    return DrawingSheet(frame, tuple(sorted(areas, key=_area, reverse=True)))


def view_of(svg: str) -> tuple[float, float, float, float]:
    """The left and the top edge, the width and the height of a plot."""
    view = [float(value) for value in _parse(svg).get("viewBox", "").split()]
    if len(view) != 4:
        raise KicadError("The SVG file of KiCad has no size.")
    return view[0], view[1], view[2], view[3]


def _parse(svg: str) -> ET.Element:
    try:
        return ET.fromstring(svg)
    except ET.ParseError as error:
        raise KicadError(f"The SVG file of KiCad is not readable: {error}") from error


def _outlines(root: ET.Element) -> Iterable[tuple[tuple[float, float], ...]]:
    """The points of each path and the corners of each picture.

    KiCad draws the letters as paths. The elements <text> are only for a search: nobody sees them.
    """
    for element in root.iter():
        kind = element.tag.rpartition("}")[2]
        if kind == "path":
            pairs = _PAIR.findall(element.get("d", ""))
            if pairs:
                yield tuple((float(x), float(y)) for x, y in pairs)
        elif kind == "image":
            x, y, width, height = (
                float(element.get(name, "0")) for name in ("x", "y", "width", "height")
            )
            yield ((x, y), (x + width, y), (x + width, y + height), (x, y + height))


def _area(box: Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _in(box: Box, frame: Box) -> bool:
    """Tell if a part of the box is in the frame."""
    return (
        box[0] < frame[2] - _THIN
        and box[2] > frame[0] + _THIN
        and box[1] < frame[3] - _THIN
        and box[3] > frame[1] + _THIN
    )


def _common(box: Box, frame: Box) -> Box:
    return (
        max(box[0], frame[0]),
        max(box[1], frame[1]),
        min(box[2], frame[2]),
        min(box[3], frame[3]),
    )


def _joined(boxes: Iterable[Box]) -> list[Box]:
    """Join the boxes that touch or almost touch."""
    areas: list[Box] = []
    for box in boxes:
        while near := next((area for area in areas if _near(area, box)), None):
            areas.remove(near)
            box = (
                min(box[0], near[0]),
                min(box[1], near[1]),
                max(box[2], near[2]),
                max(box[3], near[3]),
            )
        areas.append(box)
    return areas


def _near(one: Box, two: Box) -> bool:
    return (
        one[0] <= two[2] + _GAP
        and two[0] <= one[2] + _GAP
        and one[1] <= two[3] + _GAP
        and two[1] <= one[3] + _GAP
    )


def _shown(box: Box) -> str:
    # KiCad counts a page in 1/1000 inch: an A3 page is 419.989 mm wide.
    return f"[{', '.join(number(round(value, 1)) for value in box)}]"
