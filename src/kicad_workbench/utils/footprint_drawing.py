"""A new footprint: the pads from the datasheet, with the body, the silkscreen and the courtyard."""

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from ..errors import InputError
from .board_reader import number
from .library_text import FOOTPRINT_FORMAT, GENERATOR, at, effects, quoted

SILK_LINE, FAB_LINE, COURTYARD_LINE = 0.12, 0.1, 0.05
SILK_TO_BODY = 0.11  # From the edge of the body to the center of the line.
SILK_TO_PAD = 0.2
# The mark of pad 1: the radius of a triangle, and of a dot for a body smaller than SMALL.
ARROW, DOT, SMALL = 0.3, 0.125, 1.5
CORNER, LARGEST_CORNER = 0.25, 0.25  # A part of the shorter side, and mm.
TEXT, SMALLEST_TEXT = 1.0, 0.5

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class PasteOpenings:
    """A grid of openings for the solder paste of a pad, around its center, before its rotation."""

    columns: int
    rows: int
    width: float
    height: float
    dx: float = 0
    dy: float = 0

    def centers(self) -> list[tuple[float, float]]:
        """The centers of the openings, from the center of the pad."""
        return [
            ((column - (self.columns - 1) / 2) * self.dx, (row - (self.rows - 1) / 2) * self.dy)
            for row in range(self.rows)
            for column in range(self.columns)
        ]


@dataclass(frozen=True)
class NewPad:
    """A pad of a new footprint, in mm, Y downwards. A drill makes a through-hole pad."""

    number: str
    x: float
    y: float
    width: float
    height: float
    shape: str = "roundrect"
    rotation: float = 0
    drill: tuple[float, ...] = ()
    plated: bool = True
    paste: float = 1
    openings: PasteOpenings | None = None

    def box(self) -> Box:
        """The box around the pad: left, top, right, bottom."""
        turn = math.radians(self.rotation)
        sin, cos = abs(math.sin(turn)), abs(math.cos(turn))
        half = (
            (self.width * cos + self.height * sin) / 2,
            (self.width * sin + self.height * cos) / 2,
        )
        return self.x - half[0], self.y - half[1], self.x + half[0], self.y + half[1]

    def corners(self) -> list[tuple[float, float]]:
        """The corners of the rectangle around the pad, with its rotation."""
        half = self.width / 2, self.height / 2
        return [
            self.place(x * half[0], y * half[1]) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ]

    def place(self, x: float, y: float) -> tuple[float, float]:
        """The place of a point of the pad, given from its center and before its rotation."""
        turn = math.radians(-self.rotation)  # Y goes downwards, and a rotation is to the left.
        sin, cos = math.sin(turn), math.cos(turn)
        return self.x + x * cos - y * sin, self.y + x * sin + y * cos

    def paste_part(self) -> float:
        """The part of the area that gets solder paste."""
        if self.drill:
            return 0
        if grid := self.openings:
            area = grid.columns * grid.rows * grid.width * grid.height
            return area / (self.width * self.height)
        return self.paste


@dataclass(frozen=True)
class NewFootprint:
    """The data of a new footprint. The body is its width and its height, around (0, 0)."""

    name: str
    pads: list[NewPad]
    body: tuple[float, float]
    description: str
    keywords: str = ""
    courtyard: float | None = None
    model: str = ""
    mask_margin: float | None = None


def repeated(pad: NewPad, count: int, dx: float, dy: float) -> list[NewPad]:
    """A row of equal pads. The number increases by one: 1, 2, 3 or A1, A2, A3."""
    if count == 1:
        return [pad]
    found = re.fullmatch(r"(.*?)(\d+)", pad.number)
    if count < 1 or not (dx or dy) or not found:
        raise InputError(
            f"The row of the pad {pad.number!r} needs a count of 1 or more, a step (dx or dy) and "
            "a number at the end of its pad number."
        )
    prefix, first = found[1], int(found[2])
    return [
        replace(
            pad,
            number=f"{prefix}{first + index}",
            x=round(pad.x + index * dx, 6),
            y=round(pad.y + index * dy, 6),
        )
        for index in range(count)
    ]


def gap(one: NewPad, two: NewPad) -> float:
    """The distance of the rectangles of two pads, 0 when they touch."""
    a, b = one.corners(), two.corners()
    # Two rectangles are apart when there is a gap between them in the direction of a side.
    apart = 0.0
    for shape in (a, b):
        for start, end in ((shape[0], shape[1]), (shape[1], shape[2])):
            length = math.dist(start, end)
            axis = (end[0] - start[0]) / length, (end[1] - start[1]) / length
            along = [[x * axis[0] + y * axis[1] for x, y in corners] for corners in (a, b)]
            apart = max(apart, min(along[0]) - max(along[1]), min(along[1]) - max(along[0]))
    if apart < 1e-6:
        return 0
    # The nearest points of two rectangles that are apart: one of them is a corner.
    return min(
        _distance(corner, other[index - 1], other[index])
        for shape, other in ((a, b), (b, a))
        for corner in shape
        for index in range(4)
    )


def _distance(
    point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]
) -> float:
    """The distance of a point to a line from start to end."""
    side = end[0] - start[0], end[1] - start[1]
    part = (point[0] - start[0]) * side[0] + (point[1] - start[1]) * side[1]
    part = min(max(part / (side[0] ** 2 + side[1] ** 2), 0), 1)
    return math.dist(point, (start[0] + part * side[0], start[1] + part * side[1]))


def smallest_gap(pads: list[NewPad]) -> tuple[float, str, str] | None:
    """The smallest distance between two pads with different numbers, and their numbers."""
    gaps = [
        (gap(one, two), one.number, two.number)
        for index, one in enumerate(pads)
        for two in pads[index + 1 :]
        if one.number != two.number
    ]
    return min(gaps, default=None)


def extent(pads: Iterable[NewPad]) -> Box:
    """The box around all pads."""
    boxes = [pad.box() for pad in pads]
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def check_footprint(footprint: NewFootprint) -> None:
    """Refuse the data that make no correct footprint.

    Raises:
        InputError: A size is not possible, or two pads with different numbers touch.
    """
    if not footprint.pads:
        raise InputError("Give the pads of the footprint.")
    if min(footprint.body) <= 0 or (footprint.courtyard or 0) < 0:
        raise InputError(
            "The body needs a width and a height, and the courtyard cannot be negative."
        )
    for pad in footprint.pads:
        if min(pad.width, pad.height) <= 0 or any(size <= 0 for size in pad.drill):
            raise InputError(f"The pad {pad.number!r} needs a width, a height and a drill above 0.")
        if not 0 <= pad.paste <= 1:
            raise InputError(f"The paste of the pad {pad.number!r} must be from 0 to 1.")
        if pad.openings:
            _check_openings(pad, pad.openings)
        if pad.shape == "circle" and pad.width != pad.height:
            raise InputError(f"The pad {pad.number!r} is a circle: the two sizes must be equal.")
        if pad.plated and not pad.number:
            raise InputError("Each pad with copper needs a number.")
        if pad.drill and pad.plated:
            hole = pad.drill if len(pad.drill) == 2 else pad.drill * 2
            if hole[0] >= pad.width or hole[1] >= pad.height:
                raise InputError(f"The drill of the pad {pad.number!r} leaves no copper around it.")
        if not pad.drill and not pad.plated:
            raise InputError("A pad that is not plated needs a drill.")
    nearest = smallest_gap(footprint.pads)
    if nearest and nearest[0] == 0:
        raise InputError(f"The pads {nearest[1]} and {nearest[2]} touch.")


def _check_openings(pad: NewPad, grid: PasteOpenings) -> None:
    if pad.drill or pad.paste != 1:
        raise InputError(
            f"The pad {pad.number!r}: give the openings or the part of the paste, and no openings "
            "for a pad with a drill."
        )
    if min(grid.columns, grid.rows) < 1 or min(grid.width, grid.height) <= 0:
        raise InputError(f"The openings of the pad {pad.number!r} need a count and a size above 0.")
    for count, step, size, side in (
        (grid.columns, grid.dx, grid.width, pad.width),
        (grid.rows, grid.dy, grid.height, pad.height),
    ):
        if count > 1 and step <= size:
            raise InputError(
                f"The openings of the pad {pad.number!r} touch: dx and dy are the distances of "
                "their centers."
            )
        if (count - 1) * step + size > side + 1e-6:
            raise InputError(f"The openings of the pad {pad.number!r} are larger than the pad.")


def footprint_text(footprint: NewFootprint) -> str:
    """The text of a footprint file."""
    half = footprint.body[0] / 2, footprint.body[1] / 2
    body = -half[0], -half[1], half[0], half[1]
    pads = extent(footprint.pads)
    margin = footprint.courtyard
    if margin is None:
        margin = 0.15 if min(footprint.body) < SMALL else 0.25
    courtyard = (
        _down(min(body[0], pads[0]) - margin),
        _down(min(body[1], pads[1]) - margin),
        -_down(-max(body[2], pads[2]) - margin),
        -_down(-max(body[3], pads[3]) - margin),
    )
    first = next((pad for pad in footprint.pads if pad.number in ("1", "A1")), None)
    size = min(TEXT, max(round(max(footprint.body) / 4, 2), SMALLEST_TEXT))
    angle = 90 if footprint.body[1] > footprint.body[0] else 0
    through = any(pad.drill and pad.plated for pad in footprint.pads)
    smd = any(not pad.drill for pad in footprint.pads)
    kind = "smd" if smd else "through_hole" if through else "exclude_from_pos_files"
    middle = (courtyard[0] + courtyard[2]) / 2
    mark, mark_top = _mark(body, courtyard, first, footprint.pads) if first else ("", 0)
    parts = [
        f"(footprint {quoted(footprint.name)} (version {FOOTPRINT_FORMAT}) "
        f'(generator "{GENERATOR}") (layer "F.Cu")',
        f"(descr {quoted(footprint.description)}) (tags {quoted(footprint.keywords)}) (attr {kind})",
        *(
            [f"(solder_mask_margin {number(footprint.mask_margin)})"]
            if footprint.mask_margin is not None
            else []
        ),
        _property("Reference", "REF**", middle, min(courtyard[1], mark_top) - TEXT, "F.SilkS"),
        _property("Value", footprint.name, middle, courtyard[3] + TEXT, "F.Fab"),
        f'(fp_text user "${{REFERENCE}}" {at(0, 0, angle)} (layer "F.Fab") '
        f"{effects(size, round(size * 0.15, 3))})",
        *_polygon(_body_corners(body, first), "F.Fab", FAB_LINE),
        *_silkscreen(body, footprint.pads),
        *_polygon(_corners(courtyard), "F.CrtYd", COURTYARD_LINE),
        *(text for pad in footprint.pads for text in _pad(pad)),
    ]
    if mark:
        parts.append(mark)
    if footprint.model:
        parts.append(
            f"(model {quoted(footprint.model)} (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) "
            "(rotate (xyz 0 0 0)))"
        )
    return "\n".join(parts) + ")\n"


def _down(value: float) -> float:
    """The next lower value on the grid of 0.01 mm."""
    return math.floor(value * 100 + 1e-6) / 100


def _property(name: str, value: str, x: float, y: float, layer: str) -> str:
    return (
        f"(property {quoted(name)} {quoted(value)} {at(x, y)} (layer {quoted(layer)}) "
        f"{effects(TEXT, 0.15)})"
    )


def _line(start: tuple[float, float], end: tuple[float, float], layer: str, width: float) -> str:
    return (
        f"(fp_line (start {number(start[0])} {number(start[1])}) "
        f"(end {number(end[0])} {number(end[1])}) "
        f"(stroke (width {width}) (type solid)) (layer {quoted(layer)}))"
    )


def _polygon(points: list[tuple[float, float]], layer: str, width: float) -> list[str]:
    ends = [*points[1:], points[0]]
    return [_line(a, b, layer, width) for a, b in zip(points, ends, strict=True)]


def _corners(box: Box) -> list[tuple[float, float]]:
    return [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]


def _body_corners(body: Box, first: NewPad | None) -> list[tuple[float, float]]:
    """The outline of the body, with a cut corner near pad 1."""
    corners = _corners(body)
    if first is None:
        return corners
    cut = min(1.0, (body[2] - body[0]) / 4, (body[3] - body[1]) / 4)
    near = min(range(4), key=lambda index: math.dist(corners[index], (first.x, first.y)))
    result = []
    for index, corner in enumerate(corners):
        if index != near:
            result.append(corner)
            continue
        for other in (corners[index - 1], corners[(index + 1) % 4]):
            part = cut / math.dist(corner, other)
            result.append(
                tuple(a + (b - a) * part for a, b in zip(corner, other, strict=True))  # type: ignore[arg-type]
            )
    return result


def _silkscreen(body: Box, pads: list[NewPad]) -> list[str]:
    """The outline of the body on the silkscreen, with no line on or near a pad."""
    left, top, right, bottom = (
        value + sign * SILK_TO_BODY for value, sign in zip(body, (-1, -1, 1, 1), strict=True)
    )
    space = SILK_TO_PAD + SILK_LINE / 2
    boxes = [
        (box[0] - space, box[1] - space, box[2] + space, box[3] + space)
        for box in (pad.box() for pad in pads)
    ]
    lines = []
    for y in (top, bottom):
        busy = [(box[0], box[2]) for box in boxes if box[1] < y < box[3]]
        lines += [((a, y), (b, y)) for a, b in _free(left, right, busy)]
    for x in (left, right):
        busy = [(box[1], box[3]) for box in boxes if box[0] < x < box[2]]
        lines += [((x, a), (x, b)) for a, b in _free(top, bottom, busy)]
    return [_line(a, b, "F.SilkS", SILK_LINE) for a, b in lines]


def _free(start: float, end: float, busy: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The parts of a line that are not in a busy part. A very short part is not useful."""
    parts = []
    for low, high in sorted(busy):
        if low > start:
            parts.append((start, min(low, end)))
        start = max(start, high)
    if start < end:
        parts.append((start, end))
    return [(a, b) for a, b in parts if b - a >= 0.2]


def _mark(body: Box, courtyard: Box, first: NewPad, pads: list[NewPad]) -> tuple[str, float]:
    """The mark of pad 1, and its top: a triangle that points to the pad, outside the body and with
    a distance to all pads. A small body gets a dot."""
    radius = DOT if min(body[2] - body[0], body[3] - body[1]) < SMALL else ARROW
    box, away = first.box(), SILK_TO_PAD + radius
    edge = SILK_TO_BODY + SILK_LINE + radius
    corner = min(_corners(body), key=lambda point: math.dist(point, (first.x, first.y)))
    outside = [corner[axis] + math.copysign(edge + 0.1, corner[axis]) for axis in (0, 1)]
    places = [
        (box[0] - away, first.y),
        (box[2] + away, first.y),
        (first.x, box[1] - away),
        (first.x, box[3] + away),
        (outside[0], outside[1]),
        (outside[0], corner[1]),
        (corner[0], outside[1]),
    ]

    def is_free(place: tuple[float, float]) -> bool:
        x, y = place
        if body[0] - edge < x < body[2] + edge and body[1] - edge < y < body[3] + edge:
            return False
        dot = NewPad("", x, y, 2 * radius, 2 * radius)
        return all(gap(dot, pad) >= SILK_TO_PAD - 1e-6 for pad in pads)

    free = [place for place in places if is_free(place)]

    def rank(place: tuple[float, float]) -> tuple[bool, float, tuple[float, float]]:
        x, y = place
        inside = courtyard[0] <= x <= courtyard[2] and courtyard[1] <= y <= courtyard[3]
        # Pad 1 is at the end of a row: the best place is at the outer side, near the corner.
        return not inside, round(math.dist(place, corner), 3), place

    x, y = min(free, key=rank) if free else (outside[0], outside[1])
    style = '(stroke (width 0) (type solid)) (fill solid) (layer "F.SilkS")'
    if radius == DOT:
        end = f"(end {number(x + radius)} {number(y)})"
        return f"(fp_circle (center {number(x)} {number(y)}) {end} {style})", y - radius
    # The triangle points to the pad, in steps of 45 degrees.
    angle = round(math.atan2(first.y - y, first.x - x) / (math.pi / 4)) * math.pi / 4
    points = " ".join(
        f"(xy {number(x + radius * math.cos(angle + turn))} "
        f"{number(y + radius * math.sin(angle + turn))})"
        for turn in (0, 2 * math.pi / 3, -2 * math.pi / 3)
    )
    return f"(fp_poly (pts {points}) {style})", y - radius


def _pad(pad: NewPad) -> list[str]:
    """The pad, and a pad with only paste for each of its openings."""
    if not pad.drill:
        kind, layers = (
            "smd",
            ["F.Cu", "F.Mask", *(["F.Paste"] if pad.paste and not pad.openings else [])],
        )
    else:
        kind, layers = "thru_hole" if pad.plated else "np_thru_hole", ["*.Cu", "*.Mask"]
    text = (
        f"(pad {quoted(pad.number)} {kind} {pad.shape} {at(pad.x, pad.y, pad.rotation)} "
        f"(size {number(pad.width)} {number(pad.height)})"
    )
    if pad.drill:
        slot = "oval " if len(pad.drill) == 2 else ""
        text += f" (drill {slot}{' '.join(number(size) for size in pad.drill)})"
    text += f" (layers {' '.join(quoted(layer) for layer in layers)})"
    if pad.shape == "roundrect":
        ratio = min(CORNER, LARGEST_CORNER / min(pad.width, pad.height))
        text += f" (roundrect_rratio {number(ratio)})"
    if not pad.drill and 0 < pad.paste < 1:
        # KiCad makes each side of the paste (1 + 2 * ratio) times as long.
        text += f" (solder_paste_margin_ratio {number((math.sqrt(pad.paste) - 1) / 2)})"
    result = [text + ")"]
    if grid := pad.openings:
        for center in grid.centers():
            place = at(*pad.place(*center), pad.rotation)
            size = f"(size {number(grid.width)} {number(grid.height)})"
            result.append(f'(pad "" smd rect {place} {size} (layers "F.Paste"))')
    return result
