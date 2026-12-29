"""The texts of a board picture: a grid in mm with its coordinates, the pads and the nets.

KiCad gives the lines of each text, thus no font is necessary. A text goes to the first place where
it hides no other pad and no other text.
"""

import math
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .board_reader import Copper, number, read_copper
from .net_names import shown_name
from .ratsnest import Point

# Pixels: the height of the texts, the smallest one that a model can read, the smallest distance of
# two grid lines, the space of the coordinates at the top, and the free space next to a text.
TEXT, SMALLEST, GRID, TOP, SPACE = 16, 10, 55, 30, 12
STEPS = [value * 10**power for power in range(-2, 4) for value in (1, 2, 5)]  # mm
LONGEST_NAME = 20


@dataclass(frozen=True)
class Labels:
    """The texts as SVG in mm, the space that the coordinates need at the left and at the top, and
    the number of the pads with no text and of the pads with only their number."""

    svg: str
    left: float
    top: float
    no_text: int
    only_number: int


@dataclass(frozen=True)
class _Text:
    """The lines of a text with the height 1, around the point 0, 0."""

    path: str
    width: float


@dataclass(frozen=True)
class _Place:
    x: float
    y: float
    angle: int | float
    size: float


def make_labels(board: Any, kicad: Any, layers: list[Any], region: Any, long_side: int) -> Labels:
    """Make the grid and the texts for a part of a board.

    Args:
        board: The board of kicad-python.
        kicad: The KiCad that gives the lines of the texts (kipy.KiCad).
        layers: The layers of the picture (BoardLayer). They select the pads and the tracks.
        region: The part of the board (board_picture.Region).
        long_side: The size of the picture in pixels, with the coordinates.
    """
    right, bottom = region.left + region.width, region.top + region.height
    scale = long_side / max(region.width, region.height, 0.001)
    step = next((s for s in STEPS if s * scale >= GRID), STEPS[-1])
    columns, rows = _lines(region.left, right, step), _lines(region.top, bottom, step)
    longest = max(map(len, map(number, [*columns, *rows])), default=0)
    left_side = longest * TEXT + SPACE
    scale = min(
        (long_side - left_side) / max(region.width, 0.001),
        (long_side - TOP) / max(region.height, 0.001),
    )
    left, top = left_side / scale, TOP / scale

    shown = _copper_names(board, layers)
    copper = [
        item
        for item in read_copper(board)
        if shown & set(item.layers)
        and item.box[0] < right
        and item.box[2] > region.left
        and item.box[1] < bottom
        and item.box[3] > region.top
    ]
    pads = [item for item in copper if item.name not in ("Track", "Via")]
    pads = _with_one_shape([pad for pad in pads if _is_inside(pad.places[0], region)])
    names = _short_names(board)
    words = [_pad_texts(pad, names) for pad in pads]
    tracks = [
        (names.get(net, net), start, end)
        for net, start, end in _longest_tracks(
            [item for item in copper if item.name == "Track"], shown, region
        )
    ]
    texts = _read_texts(
        kicad,
        {number(value) for value in (*columns, *rows)}
        | {text for texts in words for text in texts}
        | {name for name, _, _ in tracks},
    )
    drawn, no_text, only_number = _place_texts(pads, words, tracks, texts, region, scale)
    svg = (
        _grid(region, columns, rows, step, (left, top), texts, scale)
        + f'<svg x="{region.left}" y="{region.top}" width="{region.width}" '
        f'height="{region.height}" viewBox="{region.left} {region.top} {region.width} '
        f'{region.height}">{_draw(drawn)}</svg>'
    )
    return Labels(svg, left, top, no_text, only_number)


def _lines(start: float, end: float, step: float) -> list[float]:
    """The multiples of the step between two coordinates."""
    first, last = math.ceil(start / step - 1e-6), math.floor(end / step + 1e-6)
    return [round(index * step, 3) for index in range(first, last + 1)]


def _copper_names(board: Any, layers: list[Any]) -> set[str]:
    """The copper layers whose pads and tracks the picture shows. A solder mask shows the pads."""
    from kipy.board_types import BoardLayer as Layer
    from kipy.util.board_layer import is_copper_layer

    masks = {Layer.BL_F_Mask: Layer.BL_F_Cu, Layer.BL_B_Mask: Layer.BL_B_Cu}
    copper = [masks.get(layer, layer) for layer in layers]
    return {board.get_layer_name(layer) for layer in copper if is_copper_layer(layer)}


def _with_one_shape(pads: list[Copper]) -> list[Copper]:
    """The pads with no second shape of the same pad: a pad can have more shapes at one place, for
    example a hole and its copper. The largest shape stays."""
    kept = defaultdict(list)
    for pad in sorted(pads, key=lambda p: (p.box[0] - p.box[2]) * (p.box[3] - p.box[1])):
        x, y = pad.places[0]
        if not any(
            b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in (o.box for o in kept[pad.name])
        ):
            kept[pad.name].append(pad)
    return [pad for same in kept.values() for pad in same]


def _is_inside(point: Point, region: Any) -> bool:
    return (
        region.left <= point[0] <= region.left + region.width
        and region.top <= point[1] <= region.top + region.height
    )


def _short_names(board: Any) -> dict[str, str]:
    """The names of the nets with no path of the sheet. In a name of KiCad, a "/" divides only the
    path: a "/" of the name itself has the form "{slash}"."""
    names = {}
    for net in board.get_nets():
        name = shown_name(net.name.rsplit("/", 1)[-1])
        if len(name) > LONGEST_NAME:
            name = name[: LONGEST_NAME - 2] + ".."
        names[shown_name(net.name)] = name
    return names


def _pad_texts(pad: Copper, names: dict[str, str]) -> list[str]:
    """The text of a pad: its number and its net, and as an alternative only its number. KiCad
    gives a net "unconnected-(...)" to a pad whose pin has no connection: it is no name to show."""
    pad_number = pad.name.rsplit(".", 1)[-1]
    net = "" if pad.net.startswith("unconnected-(") else names.get(pad.net, pad.net)
    full = f"{pad_number} {net}".strip()
    return [text for text in dict.fromkeys((full, pad_number)) if text]


def _longest_tracks(
    tracks: list[Copper], shown: set[str], region: Any
) -> list[tuple[str, Point, Point]]:
    """The longest visible part of a track of each net on each layer."""
    longest = {}
    for track in tracks:
        part = _visible(track.places[0], track.places[-1], region)
        if part and track.net:
            key = track.net, next(name for name in track.layers if name in shown)
            if key not in longest or math.dist(*part) > math.dist(*longest[key]):
                longest[key] = part
    return [(net, *part) for (net, _), part in longest.items()]


def _visible(start: Point, end: Point, region: Any) -> tuple[Point, Point] | None:
    """The part of a line in the region."""
    first, last = 0.0, 1.0
    limits = (
        (region.left, region.left + region.width),
        (region.top, region.top + region.height),
    )
    for a, b, (low, high) in zip(start, end, limits, strict=True):
        if a == b:
            if not low <= a <= high:
                return None
            continue
        near, far = sorted(((low - a) / (b - a), (high - a) / (b - a)))
        first, last = max(first, near), min(last, far)
    if first >= last:
        return None
    ends = [
        (start[0] + part * (end[0] - start[0]), start[1] + part * (end[1] - start[1]))
        for part in (first, last)
    ]
    return ends[0], ends[1]


def _read_texts(kicad: Any, words: set[str]) -> dict[str, _Text]:
    from kipy.common_types import Text
    from kipy.geometry import Vector2

    texts = []
    for word in sorted(words):
        text = Text()
        text.value = word
        text.attributes.size = Vector2.from_xy_mm(1, 1)
        texts.append(text)
    found = {}
    shapes = kicad.get_text_as_shapes(texts) if texts else []
    for word, compound in zip(sorted(words), shapes, strict=True):
        lines = [
            [value / 1e6 for value in (line.start.x, line.start.y, line.end.x, line.end.y)]
            for line in compound.shapes
            if hasattr(line, "start")
        ]
        path = "".join("M{:.3f} {:.3f}L{:.3f} {:.3f}".format(*line) for line in lines)
        half = max((max(abs(line[0]), abs(line[2])) for line in lines), default=0)
        found[word] = _Text(path, 2 * half)
    return found


class _Room:
    """The parts of the picture that are in use, as small squares."""

    def __init__(self, square: float, region: Any):
        self.square = square
        self.region = region
        self.pads: dict[tuple[int, int], set[int]] = defaultdict(set)
        self.texts: set[tuple[int, int]] = set()

    def add_pad(self, index: int, box: tuple[float, float, float, float]) -> None:
        left, top, right, bottom = (math.floor(value / self.square) for value in box)
        for x in range(left, right + 1):
            for y in range(top, bottom + 1):
                self.pads[x, y].add(index)

    def _squares(self, place: _Place, width: float) -> Iterator[tuple[int, int]]:
        """The squares below a text."""
        angle = math.radians(place.angle)
        cos, sin = math.cos(angle), math.sin(angle)
        half, height = width * place.size / 2, place.size / 2
        for i in range(count := math.ceil(2 * half / self.square) + 1):
            along = -half + 2 * half * i / max(count - 1, 1)
            for across in (-height, 0, height):
                x = place.x + along * cos - across * sin
                y = place.y + along * sin + across * cos
                yield math.floor(x / self.square), math.floor(y / self.square)

    def is_free(self, place: _Place, width: float, own: int | None = None) -> bool:
        half = width * place.size / 2
        angle = math.radians(place.angle)
        ends = [
            (place.x + side * math.cos(angle), place.y + side * math.sin(angle))
            for side in (-half, half)
        ]
        return all(_is_inside(end, self.region) for end in ends) and not any(
            square in self.texts or self.pads.get(square, set()) - {own}
            for square in self._squares(place, width)
        )

    def use(self, place: _Place, width: float) -> None:
        self.texts.update(self._squares(place, width))


def _place_texts(
    pads: list[Copper],
    words: list[list[str]],
    tracks: list[tuple[str, Point, Point]],
    texts: dict[str, _Text],
    region: Any,
    scale: float,
) -> tuple[list[tuple[_Text, _Place]], int, int]:
    """Find a place for each text. Return the texts with their places, the number of the pads with
    no text and of the pads with only their number."""
    room = _Room(SMALLEST / 3 / scale, region)
    for index, pad in enumerate(pads):
        room.add_pad(index, pad.box)
    drawn, no_text, only_number = [], 0, 0
    for index, (pad, options) in enumerate(zip(pads, words, strict=True)):
        if not options:
            continue
        left, top, right, bottom = pad.box
        size = min(TEXT / scale, 0.75 * min(right - left, bottom - top))
        if size * scale < SMALLEST:
            no_text += 1
            continue
        for word in options:
            text = texts[word]
            places = _pad_places(pad.box, text.width * size, size)
            place = next((p for p in places if room.is_free(p, text.width, index)), None)
            if place:
                only_number += word != options[0]
                break
        else:
            # Only the number, and not larger than the pad.
            text = texts[options[-1]]
            size = min(size, (right - left) / max(text.width, 1))
            if options[-1] != pad.name.rsplit(".", 1)[-1] or size * scale < SMALLEST:
                no_text += 1
                continue
            place = _Place((left + right) / 2, (top + bottom) / 2, 0, size)
            only_number += len(options) > 1
        room.use(place, text.width)
        drawn.append((text, place))
    for name, start, end in tracks:
        text, size = texts[name], TEXT / scale
        if math.dist(start, end) < (text.width + 1) * size:
            continue
        angle = math.degrees(math.atan2(end[1] - start[1], end[0] - start[0]))
        angle = angle - 180 if angle > 89 else angle + 180 if angle < -91 else angle
        for part in (0.5, 0.35, 0.65):
            x, y = (a + part * (b - a) for a, b in zip(start, end, strict=True))
            place = _Place(x, y, angle, size)
            if room.is_free(place, text.width):
                room.use(place, text.width)
                drawn.append((text, place))
                break
    return drawn, no_text, only_number


def _pad_places(box: tuple[float, float, float, float], width: float, size: float) -> list[_Place]:
    """The places for the text of a pad: in its center, or from one of its ends to the outside.
    The long side of the pad comes first."""
    left, top, right, bottom = box
    x, y = (left + right) / 2, (top + bottom) / 2
    edge = (width + size / 2) / 2
    lying = [_Place(at, y, 0, size) for at in (x, left + edge, right - edge)]
    upright = [_Place(x, at, -90, size) for at in (y, top + edge, bottom - edge)]
    return [*lying, *upright] if right - left >= bottom - top else [*upright, *lying]


def _draw(texts: list[tuple[_Text, _Place]]) -> str:
    """White texts with a dark edge, thus they are easy to read on each layer."""
    paths = "".join(
        f'<path transform="translate({place.x:.4f} {place.y:.4f}) rotate({place.angle:.2f}) '
        f'scale({place.size:.4f})" d="{text.path}"/>'
        for text, place in texts
        if text.path
    )
    return (
        '<g fill="none" stroke-linecap="round" stroke-linejoin="round">'
        f'<g stroke="#000000" stroke-width="0.45" stroke-opacity="0.75">{paths}</g>'
        f'<g stroke="#ffffff" stroke-width="0.14">{paths}</g></g>'
    )


def _grid(
    region: Any,
    columns: list[float],
    rows: list[float],
    step: float,
    space: tuple[float, float],
    texts: dict[str, _Text],
    scale: float,
) -> str:
    """The lines of the grid, and their coordinates at the left and at the top."""
    size, gap = TEXT / scale, SPACE / scale
    (left, top), right, bottom = (
        (region.left - space[0], region.top - space[1]),
        region.left + region.width,
        region.top + region.height,
    )
    widest = max((texts[number(x)].width for x in columns), default=0) * size + gap
    # A coordinate at each line, or at each second, fifth or tenth line. The same lines on each
    # axis are brighter.
    each = next((n for n in (1, 2, 5, 10) if n * step >= widest), 10)
    named_x, named_y = (
        {v for v in values if _is_multiple(v, each * step)} for values in (columns, rows)
    )
    lines = [(f"M{x} {region.top}V{bottom}", x in named_x) for x in columns] + [
        (f"M{region.left} {y}H{right}", y in named_y) for y in rows
    ]
    thin, bright = (
        "".join(path for path, named in lines if named == kind) for kind in (False, True)
    )
    names = [
        (texts[number(x)], _Place(x, region.top - space[1] / 2, 0, size))
        for x in sorted(named_x)
        if x + texts[number(x)].width * size / 2 < right
    ]
    for y in sorted(named_y):
        text = texts[number(y)]
        if y + size / 2 > bottom:
            continue
        names.append((text, _Place(region.left - gap / 2 - text.width * size / 2, y, 0, size)))
    return (
        f'<path fill="#000000" d="M{left} {top}H{right}V{region.top}H{region.left}V{bottom}H{left}Z"/>'
        f'<g fill="none" stroke="#ffffff" stroke-width="{1 / scale:.4f}">'
        f'<path stroke-opacity="0.18" d="{thin}"/><path stroke-opacity="0.4" d="{bright}"/></g>'
        f"{_draw(names)}"
    )


def _is_multiple(value: float, step: float) -> bool:
    return abs(value / step - round(value / step)) < 1e-6
