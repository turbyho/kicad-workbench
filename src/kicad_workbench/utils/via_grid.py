"""A grid of vias that connect the zones of one net on more than one layer, for example the ground
planes.

The board is a raster of small squares. Each row of the raster is one integer, with one bit for
each square: thus an operation on a full row is one operation on two numbers. The fill of the zones
comes from KiCad. A via goes to a place where the fill has room for the full via on two layers or
more, with the clearance from the copper of other nets on all layers. KiCad then examines each via
with its DRC.
"""

import math
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM
from .board_picture import Region
from .board_reader import Copper, number, read_copper, read_info
from .documents import Project
from .keepouts import footprint_keepouts
from .net_names import shown_name
from .routing import Applied, Change, Route, Trial, apply_change, try_change
from .session import OpenDocument

STEP = 0.1  # The size of a square in mm.
PAD_GAP = 0.1  # The distance of a via from an SMD pad of its own net, in mm.
LIGHT = 299_792.458  # The speed of light in mm * MHz.
PART_OF_WAVE = 20
ATTEMPTS = 3  # Each attempt is a copy of the board with a DRC.
EPSILON_R = 4.5  # FR4, for a stackup with no value.

Point = tuple[float, float]


class NoNewViaError(Exception):
    """The connections of the board are sufficient, or there is no room for one more via."""


@dataclass(frozen=True)
class ViaGrid:
    """The input of a grid. The sizes are in mm. No region: the full board."""

    net: str
    pitch: float
    diameter: float | None = None
    drill: float | None = None
    region: Region | None = None
    avoid: tuple[Region, ...] = ()


@dataclass(frozen=True)
class Gap:
    """The place in the zones that is the farthest from each connection of the layers."""

    distance: float
    place: Point


@dataclass(frozen=True)
class GridPlan:
    """The places of the new vias, and the distances to a connection before and after. "limit" is
    the largest distance that is good for the pitch."""

    places: tuple[Point, ...]
    layers: tuple[str, ...]
    old: int
    before: Gap | None
    after: Gap | None
    limit: float


def pitch_for(frequency: float, epsilon_r: float) -> float:
    """1/20 of the wavelength in the board, in mm. The frequency is in MHz."""
    return LIGHT / (frequency * math.sqrt(epsilon_r) * PART_OF_WAVE)


def board_epsilon_r(board: Any) -> float:
    """The largest epsilon r of the dielectric layers: it gives the shortest wavelength."""
    values = [
        layer.epsilon_r
        for layer in read_info(board).stackup
        if layer.kind == "dielectric" and layer.epsilon_r
    ]
    return max(values, default=EPSILON_R)


class Raster:
    """The size of the raster, and the squares of a shape as a list of rows."""

    def __init__(self, box: tuple[float, float, float, float]):
        self.left, self.top, right, bottom = box
        self.columns = max(1, math.ceil((right - self.left) / STEP))
        self.rows = max(1, math.ceil((bottom - self.top) / STEP))

    def empty(self) -> list[int]:
        return [0] * self.rows

    def place(self, row: int, column: int) -> Point:
        return self.left + (column + 0.5) * STEP, self.top + (row + 0.5) * STEP

    def _bits(self, start: float, end: float) -> int:
        """The squares of a row whose centers are between two places."""
        first = max(0, math.ceil((start - self.left) / STEP - 0.5))
        last = min(self.columns - 1, math.floor((end - self.left) / STEP - 0.5))
        return ((1 << (last - first + 1)) - 1) << first if last >= first else 0

    def _rows(self, top: float, bottom: float) -> Iterator[tuple[int, float]]:
        first = max(0, math.ceil((top - self.top) / STEP - 0.5))
        last = min(self.rows - 1, math.floor((bottom - self.top) / STEP - 0.5))
        for row in range(first, last + 1):
            yield row, self.top + (row + 0.5) * STEP

    def add_box(self, bits: list[int], box: tuple[float, float, float, float]) -> None:
        left, top, right, bottom = box
        inside = self._bits(left, right)
        for row, _y in self._rows(top, bottom):
            bits[row] |= inside

    def add_polygon(self, bits: list[int], points: list[Point]) -> None:
        crossings: dict[int, list[float]] = {}
        for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1], strict=True):
            # One row more on each side: the rounding of _rows can lose the row of a corner for one
            # of its two edges only. The comparison below selects the rows.
            for row, y in self._rows(min(y1, y2) - STEP, max(y1, y2) + STEP):
                if (y1 > y) != (y2 > y):
                    crossings.setdefault(row, []).append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
        for row, found in crossings.items():
            found.sort()
            for start, end in zip(found[::2], found[1::2], strict=True):
                bits[row] |= self._bits(start, end)

    def add_track(self, bits: list[int], start: Point, end: Point, distance: float) -> None:
        """All squares that are nearer to a straight line than the distance."""
        (x1, y1), (x2, y2) = start, end
        length = math.dist(start, end)
        # The rectangle along the line, without its two round ends.
        dx, dy = (
            ((y2 - y1) / length * distance, (x1 - x2) / length * distance) if length else (0, 0)
        )
        sides = [(x1 + dx, y1 + dy), (x2 + dx, y2 + dy), (x2 - dx, y2 - dy), (x1 - dx, y1 - dy)]
        for row, y in self._rows(min(y1, y2) - distance, max(y1, y2) + distance):
            xs = []
            for x0, y0 in (start, end):
                if abs(y - y0) <= distance:
                    half = math.sqrt(distance**2 - (y - y0) ** 2)
                    xs += [x0 - half, x0 + half]
            for (xa, ya), (xb, yb) in zip(sides, sides[1:] + sides[:1], strict=True):
                if (ya > y) != (yb > y):
                    xs.append(xa + (y - ya) * (xb - xa) / (yb - ya))
            if xs:
                bits[row] |= self._bits(min(xs), max(xs))

    def discs(self, places: Iterable[Point], distance: float) -> list[int]:
        bits = self.empty()
        for place in places:
            self.add_track(bits, place, place, distance)
        return bits

    def has(self, bits: list[int], place: Point) -> bool:
        """True when the square of a place is in a shape."""
        column = math.floor((place[0] - self.left) / STEP)
        row = math.floor((place[1] - self.top) / STEP)
        return 0 <= row < self.rows and column >= 0 and bool(bits[row] >> column & 1)

    def nearest(self, bits: list[int], place: Point, limit: float) -> Point | None:
        """The square of a shape that is the nearest to a place, not farther than the limit."""
        column = min(self.columns - 1, max(0, math.floor((place[0] - self.left) / STEP)))
        best, found = limit, None
        for row, _y in self._rows(place[1] - limit, place[1] + limit):
            left, right = bits[row] & ((2 << column) - 1), bits[row] >> column
            columns = [left.bit_length() - 1] if left else []
            if right:
                columns.append(column + (right & -right).bit_length() - 1)
            for other in columns:
                center = self.place(row, other)
                if (distance := math.dist(place, center)) <= best:
                    best, found = distance, center
        return found


@dataclass(frozen=True)
class Layers:
    """The squares where a via can go, the area of the planes, and the connections."""

    raster: Raster
    valid: list[int]
    area: list[int]
    connections: list[Point]
    names: tuple[str, ...]
    radius: float
    clearance: float


def try_grid(
    project: Project,
    opened: OpenDocument,
    grid: ViaGrid,
    plan: Callable[[Any, ViaGrid, list[Point]], GridPlan] | None = None,
) -> tuple[GridPlan, Trial]:
    """Plan a grid, and let KiCad examine it on a copy of the board. A via with an error goes away,
    and the next plan uses other places. "plan" selects the places (default: plan_grid).

    Raises:
        NoNewViaError: The connections of the board are sufficient, or there is no room for a via.
        InputError: The net has no fill on two layers, or a size is not possible.
        KicadError: KiCad refuses a request.
    """
    refused: list[Point] = []
    plans: list[GridPlan] = []

    def apply(board: Any) -> Applied:
        plans.append((plan or plan_grid)(board, grid, refused))
        if not plans[-1].places:
            raise NoNewViaError(_no_place(plans[-1]))
        return apply_change(board, vias_of(board, grid, plans[-1]))

    for _attempt in range(ATTEMPTS):
        trial = try_change(project, opened, apply)
        wrong = {key for violation in trial.errors for key in violation.ids}
        places = [
            (item.position.x / NM, item.position.y / NM)
            for item in trial.applied.items
            if item.id.value in wrong
        ]
        if not places:
            break
        refused += places
    return plans[-1], trial


def _no_place(plan: GridPlan) -> str:
    if not plan.before:
        return "❌ The zones have no room for a via. Nothing changed."
    distance, (x, y) = plan.before.distance, plan.before.place
    if distance <= plan.limit + STEP:
        return (
            f"✅ No new via is necessary: no place of the zones is farther than {distance:.1f} mm from "
            "a connection of the layers. Nothing changed."
        )
    return (
        f"⚠️ There is no room for one more via. The place {number(x)}, {number(y)} is {distance:.1f} mm "
        "from a connection of the layers. Nothing changed."
    )


def vias_of(board: Any, grid: ViaGrid, plan: GridPlan) -> Change:
    """The vias of a plan, as paths with one point."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    front, back = (board.get_layer_name(x) for x in (BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu))
    return Change(
        tuple(
            Route(grid.net, front, ((*place, back),), None, grid.diameter, grid.drill)
            for place in plan.places
        )
    )


def plan_grid(board: Any, grid: ViaGrid, refused: list[Point]) -> GridPlan:
    """Select the places of the vias. The zones must have their fill.

    Args:
        board: The board of kicad-python.
        grid: The input.
        refused: The places where the DRC of KiCad refused a via.

    Raises:
        InputError: The net has no fill on two layers, or a size is not possible.
    """
    layers = read_layers(board, grid)
    before = _largest_gap(layers, layers.connections)
    places = _select(layers, grid.pitch, refused)
    after = _largest_gap(layers, [*layers.connections, *places])
    limit = grid.pitch / math.sqrt(2)
    return GridPlan(tuple(places), layers.names, len(layers.connections), before, after, limit)


def fills_of(board: Any, net: str) -> dict[Any, list[list[Point]]]:
    """The polygons of the fill of a net, by layer. A hole is a part of the line of its polygon."""
    from kipy.proto.board.board_types_pb2 import ZoneType

    fills: dict[Any, list[list[Point]]] = {}
    for zone in board.get_zones():
        if zone.type != ZoneType.ZT_COPPER or shown_name(zone.net.name) != net:
            continue
        for layer, polygons in zone.filled_polygons.items():
            for polygon in polygons:
                for line in (polygon.outline, *polygon.holes):
                    points = [(node.point.x / NM, node.point.y / NM) for node in line.nodes]
                    fills.setdefault(layer, []).append(points)
    return {layer: lines for layer, lines in fills.items() if lines}


def _keepouts(board: Any) -> list[list[Point]]:
    """The outlines of the rule areas that permit no vias, also in the footprints."""
    from kipy.proto.board.board_types_pb2 import ZoneType

    inside = [line for area, line in footprint_keepouts(board) if "vias" in area.forbid]
    return inside + [
        [(node.point.x / NM, node.point.y / NM) for node in zone.outline.outline.nodes]
        for zone in board.get_zones()
        if zone.type == ZoneType.ZT_RULE_AREA and zone.proto.rule_area_settings.keepout_vias
    ]


@dataclass(frozen=True)
class ViaSizes:
    """The sizes of a via in mm, and its distances from the copper: of an item with no net of its
    own, and of each net."""

    diameter: float
    drill: float
    clearance: float
    clearances: dict[str, float]

    @property
    def radius(self) -> float:
        return self.diameter / 2


def read_sizes(board: Any, name: str, diameter: float | None, drill: float | None) -> ViaSizes:
    """The sizes of a via of a net. Default: the net class."""
    nets = {shown_name(net.name): net for net in board.get_nets() if net.name}
    if name not in nets:
        raise InputError(f"The board has no net {name!r} (list_board_nets). Nothing changed.")
    classes = board.get_netclass_for_nets(list(nets.values()))
    clearances = {
        other: (classes[net.name].clearance or 0) / NM
        for other, net in nets.items()
        if net.name in classes
    }
    net_class = classes[nets[name].name]
    diameter = diameter or (net_class.via_diameter or 0) / NM
    drill = drill or (net_class.via_drill or 0) / NM
    if not 0 < drill < diameter:
        raise InputError(
            f"A via of {diameter:g} mm with a drill of {drill:g} mm is not possible: give the "
            "via_diameter and the via_drill. Nothing changed."
        )
    minimums = read_info(board).minimums
    # The hole of the via needs its own distance from the copper.
    smallest = max(minimums["clearance"], minimums["copper to hole"] - (diameter - drill) / 2)
    clearance = max(clearances[name], smallest)
    clearances = {other: max(value, clearance) for other, value in clearances.items()}
    return ViaSizes(diameter, drill, clearance, clearances)


def read_layers(board: Any, grid: ViaGrid) -> Layers:
    sizes = read_sizes(board, grid.net, grid.diameter, grid.drill)
    fills = fills_of(board, grid.net)
    if len(fills) < 2:
        raise InputError(
            f"{grid.net} needs a filled zone on two copper layers or more (change_zones). "
            "Nothing changed."
        )
    diameter, radius, clearance = sizes.diameter, sizes.radius, sizes.clearance
    if grid.pitch < diameter + max(clearance, STEP):
        raise InputError(
            f"A pitch of {grid.pitch:.2f} mm has no room for vias of {diameter:g} mm. "
            "Nothing changed."
        )
    xs, ys = zip(*(p for lines in fills.values() for line in lines for p in line), strict=True)
    raster = Raster((min(xs), min(ys), max(xs), max(ys)))
    copper_layers = [raster.empty() for _ in fills]
    room = [raster.empty() for _ in fills]
    for index, lines in enumerate(fills.values()):
        near_edge = raster.empty()
        for line in lines:
            raster.add_polygon(copper_layers[index], line)
            for start, end in _edges(line):
                raster.add_track(near_edge, start, end, radius)
        room[index] = [a & ~b for a, b in zip(copper_layers[index], near_edge, strict=True)]
    area, valid = _on_two(copper_layers), _on_two(room)
    copper = read_copper(board)
    blocked = blocked_squares(board, raster, copper, grid.net, sizes)
    allowed = raster.empty()
    if grid.region:
        raster.add_box(allowed, _box(grid.region))
    else:
        allowed = [(1 << raster.columns) - 1] * raster.rows
    outside = raster.empty()
    for region in grid.avoid:
        raster.add_box(outside, _box(region))
    allowed = [a & ~b for a, b in zip(allowed, outside, strict=True)]
    names = tuple(board.get_layer_name(layer) for layer in fills)
    gap = max(clearance, STEP)
    connections, short = [], []
    for item in copper:
        if item.net == grid.net and (
            item.name == "Via" or (", drill" in item.size and item.layers)
        ):
            # A blind or buried via does not connect all planes, but its hole needs its room.
            (connections if set(names) <= set(item.layers) else short).append(item.places[0])
    near = raster.discs(short, 2 * radius + gap)
    blocked = [a | b for a, b in zip(blocked, near, strict=True)]
    return Layers(
        raster,
        [a & b & ~c for a, b, c in zip(valid, allowed, blocked, strict=True)],
        [a & b for a, b in zip(area, allowed, strict=True)],
        connections,
        names,
        radius,
        gap,
    )


def _box(region: Region) -> tuple[float, float, float, float]:
    return region.left, region.top, region.left + region.width, region.top + region.height


def _edges(line: list[Point]) -> list[tuple[Point, Point]]:
    """The edges of a fill, without the two equal lines that connect a hole to the outline."""
    edges = list(zip(line, line[1:] + line[:1], strict=True))
    counts = Counter(edges)
    return [(a, b) for a, b in edges if (b, a) not in counts]


def _on_two(layers: list[list[int]]) -> list[int]:
    """The squares that are in two layers or more."""
    result = []
    for rows in zip(*layers, strict=True):
        one = two = 0
        for bits in rows:
            two |= one & bits
            one |= bits
        result.append(two)
    return result


def blocked_squares(
    board: Any, raster: Raster, copper: list[Copper], net: str, sizes: ViaSizes
) -> list[int]:
    """The squares that copper or a rule area keeps free of a via of the net, on any layer."""
    bits = _near_copper(raster, copper, net, sizes.radius, sizes.clearances)
    for line in _keepouts(board):
        raster.add_polygon(bits, line)
        for start, end in _edges(line):
            raster.add_track(bits, start, end, sizes.radius)
    return bits


def _near_copper(
    raster: Raster, copper: list[Copper], net: str, radius: float, clearances: dict[str, float]
) -> list[int]:
    """The squares that are too near to copper: of an other net on any layer, or of a pad.

    Args:
        raster: The raster of the board.
        copper: The pads, the tracks and the vias.
        net: The net of the new vias.
        radius: The radius of the new vias.
        clearances: The distance between the new vias and each net. An item with no net has the
            distance of the net of the vias.
    """
    bits = raster.empty()
    for item in copper:
        clearance = clearances.get(item.net, clearances[net])
        if item.name in ("Track", "Via"):
            if item.net == net:
                continue
            left, _top, right, _bottom = item.box
            xs = [x for x, _y in item.places]
            distance = (right - left - max(xs) + min(xs)) / 2 + radius + clearance
            if len(item.places) == 3:  # An arc goes a little outside of its two lines.
                start, middle, end = item.places
                chord = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
                distance += 0.3 * math.dist(middle, chord)
            for start, end in zip(item.places, item.places[1:] or item.places, strict=False):
                raster.add_track(bits, start, end, distance)
        else:
            distance = radius + (PAD_GAP if item.net == net else clearance)
            left, top, right, bottom = item.box
            for corner in ((left, top, right, top), (left, bottom, right, bottom)):
                raster.add_track(bits, corner[:2], corner[2:], distance)
            for box in (
                (left - distance, top, right + distance, bottom),
                (left, top - distance, right, bottom + distance),
            ):
                raster.add_box(bits, box)
    return bits


def _select(layers: Layers, pitch: float, refused: list[Point]) -> list[Point]:
    """The places of the vias: first a regular grid, then the parts that it did not reach."""
    raster = layers.raster
    limit = pitch / math.sqrt(2)  # From a via to the middle of four vias.
    smallest = 2 * layers.radius + layers.clearance
    taken = raster.discs(layers.connections, smallest)
    wrong = raster.discs(refused, pitch / 4)
    free = [a & ~b & ~c for a, b, c in zip(layers.valid, taken, wrong, strict=True)]
    apart = raster.discs(layers.connections, pitch / 2)
    covered = raster.discs(layers.connections, limit)
    used = list(layers.connections)

    def add(place: Point) -> None:
        nonlocal free
        used.append(place)
        raster.add_track(covered, place, place, limit)
        raster.add_track(apart, place, place, pitch / 2)
        free = [a & ~b for a, b in zip(free, raster.discs([place], smallest), strict=True)]

    for node in _nodes(raster, layers.valid, pitch):
        if all(math.dist(node, other) >= pitch / 2 for other in used):
            grid = [a & ~b for a, b in zip(free, apart, strict=True)]
            if place := raster.nearest(grid, node, pitch / 2):
                add(place)
    for row in range(raster.rows):
        while left := layers.area[row] & ~covered[row]:
            column = (left & -left).bit_length() - 1
            covered[row] |= 1 << column  # Also when there is no room for a via.
            point = raster.place(row, column)
            # A via must bring the place clearly nearer to a connection. Else many vias come to the
            # edge of an area that has no room, each for a small strip.
            now = min((math.dist(point, other) for other in used), default=math.inf)
            if place := raster.nearest(free, point, min(limit, now - pitch / 4)):
                add(place)
    return [(round(x, 3), round(y, 3)) for x, y in used[len(layers.connections) :]]


def _nodes(raster: Raster, valid: list[int], pitch: float) -> list[Point]:
    """The nodes of a regular grid over the part of the board where a via can go."""
    rows = [row for row, bits in enumerate(valid) if bits]
    if not rows:
        return []
    together = 0
    for bits in valid:
        together |= bits
    left, top = raster.place(rows[0], (together & -together).bit_length() - 1)
    right, bottom = raster.place(rows[-1], together.bit_length() - 1)

    def line(start: float, end: float) -> list[float]:
        count = math.ceil((end - start) / pitch - 1e-6)
        return [start + (end - start) * i / count for i in range(count + 1)] if count else [start]

    return [(x, y) for y in line(top, bottom) for x in line(left, right)]


def _largest_gap(layers: Layers, places: list[Point]) -> Gap | None:
    """The place of the planes that is the farthest from all places. None: there is no place."""
    raster = layers.raster
    if not places or not any(layers.area):
        return None
    low, high = 0.0, math.hypot(raster.columns, raster.rows) * STEP
    farthest = places[0]
    while high - low > STEP / 2:
        middle = (low + high) / 2
        covered = raster.discs(places, middle)
        left = [a & ~b for a, b in zip(layers.area, covered, strict=True)]
        row = next((row for row, bits in enumerate(left) if bits), None)
        if row is None:
            high = middle
        else:
            low = middle
            farthest = raster.place(row, left[row].bit_length() - 1)
    return Gap(high, farthest)
