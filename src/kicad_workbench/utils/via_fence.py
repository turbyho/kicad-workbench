"""The rows of vias on the two sides of a track (a via fence), for example along an RF track.

The line for the vias has the same distance from the track at each place. It uses the raster of the
grid of vias (via_grid): a via goes to a place where the ground has room on two layers or more. The
line is as near to the track as this room permits along most of the track.
"""

import math
from collections import Counter
from typing import Any

from ..errors import InputError
from .board_reader import Copper, read_copper
from .via_grid import STEP, Gap, GridPlan, Point, ViaGrid, read_layers

SAMPLE = 0.2  # The distance of the points of the line, in mm.
OFFSETS = 15  # The number of the distances from the track to examine, in steps of the raster.
COVER = 0.6  # The largest distance from the line to a via, as a part of the pitch.
ARC_PARTS = 16

# The start, the end and the width of a straight part of a track.
Part = tuple[Point, Point, float]


def plan_fence(board: Any, grid: ViaGrid, refused: list[Point], along: str) -> GridPlan:
    """Select the places of the vias along the tracks of a net. The zones must have their fill.

    Args:
        board: The board of kicad-python.
        grid: The net, the pitch and the sizes of the vias.
        refused: The places where the DRC of KiCad refused a via.
        along: The net of the tracks.

    Raises:
        InputError: A net is not correct, it has no tracks, or a size is not possible.
    """
    if along == grid.net:
        raise InputError("The vias and the track have the same net. Nothing changed.")
    layers = read_layers(board, grid)
    parts = track_parts(read_copper(board), along)
    if not parts:
        raise InputError(f"The net {along!r} has no tracks (list_board_nets). Nothing changed.")
    raster, pitch = layers.raster, grid.pitch
    smallest = 2 * layers.radius + layers.clearance
    lines = [
        side_line(parts, layers.radius + layers.clearance + step * STEP) for step in range(OFFSETS)
    ]
    room = [sum(raster.has(layers.valid, place) for place in line) for line in lines]
    # The nearest line that has room along most of the track. Next to a wide pad there is less room,
    # and only the vias there go away from the line.
    chosen = next(i for i, count in enumerate(room) if count >= max(room) / 2)
    chains = chains_of(lines[chosen])
    # A via that has no room at its place moves along the line, but not to the other side.
    limit = min(pitch / 2, 1.5 * (layers.radius + layers.clearance + chosen * STEP))
    near = raster.discs(layers.connections, smallest)
    wrong = raster.discs(refused, pitch / 4)
    free = [a & ~b & ~c for a, b, c in zip(layers.valid, near, wrong, strict=True)]
    used = list(layers.connections)

    def distance(place: Point) -> float:
        return min((math.dist(place, other) for other in used), default=math.inf)

    def add(place: Point) -> None:
        nonlocal free
        used.append(place)
        free = [a & ~b for a, b in zip(free, raster.discs([place], smallest), strict=True)]

    for chain in chains:
        for node in _nodes(chain, pitch):
            if distance(node) < pitch / 2:
                continue
            place = node if raster.has(free, node) else raster.nearest(free, node, limit)
            if place:
                add(place)
        for point in chain:
            if (now := distance(point)) > COVER * pitch:
                place = raster.nearest(free, point, min(limit, now - pitch / 4))
                if place:
                    add(place)
    points = [point for chain in chains for point in chain]
    old = layers.connections
    return GridPlan(
        tuple((round(x, 3), round(y, 3)) for x, y in used[len(old) :]),
        layers.names,
        len(old),
        _largest_gap(points, old),
        _largest_gap(points, used),
        COVER * pitch,
    )


def _largest_gap(points: list[Point], places: list[Point]) -> Gap | None:
    """The point of the line that is the farthest from all places."""
    if not points or not places:
        return None
    return max(
        (Gap(min(math.dist(point, place) for place in places), point) for point in points),
        key=lambda gap: gap.distance,
    )


def track_parts(copper: list[Copper], net: str) -> list[Part]:
    """The straight parts of the tracks of a net. An arc becomes short straight parts."""
    parts = []
    for item in copper:
        if item.name != "Track" or item.net != net:
            continue
        xs = [x for x, _y in item.places]
        width = item.box[2] - item.box[0] - max(xs) + min(xs)
        places = _arc(*item.places) if len(item.places) == 3 else item.places
        parts += [(a, b, width) for a, b in zip(places, places[1:], strict=False)]
    return parts


def _arc(start: Point, middle: Point, end: Point) -> list[Point]:
    """Points on the arc through three places."""
    (ax, ay), (bx, by), (cx, cy) = start, middle, end
    double = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(double) < 1e-9:
        return [start, end]
    a, b, c = ax**2 + ay**2, bx**2 + by**2, cx**2 + cy**2
    x = (a * (by - cy) + b * (cy - ay) + c * (ay - by)) / double
    y = (a * (cx - bx) + b * (ax - cx) + c * (bx - ax)) / double
    first, turn = math.atan2(ay - y, ax - x), math.tau
    to_middle = (math.atan2(by - y, bx - x) - first) % turn
    to_end = (math.atan2(cy - y, cx - x) - first) % turn
    if to_middle > to_end:
        to_end -= turn
    radius = math.dist(start, (x, y))
    angles = [first + to_end * i / ARC_PARTS for i in range(ARC_PARTS + 1)]
    return [(x + radius * math.cos(angle), y + radius * math.sin(angle)) for angle in angles]


def side_line(parts: list[Part], margin: float) -> list[Point]:
    """Points on the two sides of a track, with the same distance from its edge. There are no points
    around a free end: a pad is there."""
    points: dict[tuple[int, int], Point] = {}

    def add(point: Point) -> None:
        if all(_distance(point, a, b) >= width / 2 + margin - 0.01 for a, b, width in parts):
            points.setdefault((round(point[0] / 0.05), round(point[1] / 0.05)), point)

    ends = Counter()
    widths: dict[Point, float] = {}
    for start, end, width in parts:
        length = math.dist(start, end)
        for x, y in (start, end):
            corner = round(x, 3), round(y, 3)
            ends[corner] += 1
            widths[corner] = max(width, widths.get(corner, 0))
        if not length:
            continue
        away = width / 2 + margin
        dx, dy = (end[1] - start[1]) / length * away, (start[0] - end[0]) / length * away
        count = math.ceil(length / SAMPLE)
        for index in range(count + 1):
            x = start[0] + (end[0] - start[0]) * index / count
            y = start[1] + (end[1] - start[1]) * index / count
            add((x + dx, y + dy))
            add((x - dx, y - dy))
    for (x, y), number in ends.items():
        if number > 1:
            away = widths[x, y] / 2 + margin
            count = math.ceil(math.tau * away / SAMPLE)
            for index in range(count):
                angle = math.tau * index / count
                add((x + away * math.cos(angle), y + away * math.sin(angle)))
    return list(points.values())


def _distance(point: Point, start: Point, end: Point) -> float:
    (x, y), (x1, y1), (x2, y2) = point, start, end
    square = (x2 - x1) ** 2 + (y2 - y1) ** 2
    part = ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / square if square else 0
    part = min(1, max(0, part))
    return math.hypot(x - x1 - part * (x2 - x1), y - y1 - part * (y2 - y1))


def chains_of(points: list[Point]) -> list[list[Point]]:
    """The points in the sequence along each side of the track."""
    size = 2.5 * SAMPLE

    def cell(point: Point) -> tuple[int, int]:
        return math.floor(point[0] / size), math.floor(point[1] / size)

    def walk(start: Point, left: set[Point]) -> list[Point]:
        cells: dict[tuple[int, int], list[Point]] = {}
        for point in left:
            cells.setdefault(cell(point), []).append(point)
        chain, seen = [start], {start}
        while True:
            column, row = cell(chain[-1])
            near = [
                point
                for i in (-1, 0, 1)
                for j in (-1, 0, 1)
                for point in cells.get((column + i, row + j), ())
                if point not in seen and math.dist(point, chain[-1]) <= size
            ]
            if not near:
                return chain
            chain.append(min(near, key=lambda point: math.dist(point, chain[-1])))
            seen.add(chain[-1])

    left, chains = set(points), []
    for point in points:
        if point in left:
            # The first walk goes from a place in the middle to an end, the second one to the other.
            chain = walk(walk(point, left)[-1], left)
            left -= set(chain)
            chains.append(chain)
    return chains


def _nodes(chain: list[Point], pitch: float) -> list[Point]:
    """Places on a chain with equal distances, not larger than the pitch."""
    lengths = [0.0]
    for a, b in zip(chain, chain[1:], strict=False):
        lengths.append(lengths[-1] + math.dist(a, b))
    count = math.ceil(lengths[-1] / pitch - 1e-6)
    if not count:
        return [chain[len(chain) // 2]]
    nodes, index = [], 0
    for number in range(count + 1):
        while lengths[index] < lengths[-1] * number / count - 1e-6:
            index += 1
        nodes.append(chain[index])
    return nodes
