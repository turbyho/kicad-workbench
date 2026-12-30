"""Closed outlines from lines and arcs, and their form as a list of corners with radii. In mm.

A part is a line (its two ends) or an arc (start, middle, end). A corner is [x, y] or [x, y, radius].
A rounded corner is an arc that continues the direction of the two parts next to it.
"""

import itertools
import math
from dataclasses import dataclass
from typing import Any

from ..errors import InputError

Point = tuple[float, float]
Part = tuple[Point, ...]
Corner = tuple[float, float, float]

NM = 1_000_000

CLOSE = 0.01  # Two points of one outline. KiCad joins the ends of lines with this distance.
SMALL = 0.001  # A shorter line between two rounded corners is no line.
TURN = math.radians(1)  # A smaller change of the direction is no corner.
STEP = math.radians(5)  # The angle of a line that stands for a piece of an arc.
HALF = math.radians(175)  # A larger arc is the end of a slot, not one very sharp corner.
LIMIT = 2000  # The largest coordinate.


@dataclass(frozen=True)
class Arc:
    """The circle of an arc. The sweep is the signed angle from the start to the end."""

    center: Point
    radius: float
    start: float
    sweep: float

    def at(self, part: float) -> Point:
        """The point at a part (0 to 1) of the way."""
        angle = self.start + part * self.sweep
        x, y = self.center
        return x + self.radius * math.cos(angle), y + self.radius * math.sin(angle)

    def direction(self, part: float) -> float:
        """The angle of the way at a part of it."""
        return self.start + part * self.sweep + math.copysign(math.pi / 2, self.sweep)


def arc_of(part: Part) -> Arc | None:
    """The circle of an arc. None: its three points are on a line."""
    (x1, y1), (x2, y2), (x3, y3) = part
    ax, ay, bx, by = x2 - x1, y2 - y1, x3 - x1, y3 - y1
    cross = 2 * (ax * by - ay * bx)
    if abs(cross) < 1e-9:
        return None
    a, b = ax * ax + ay * ay, bx * bx + by * by
    x, y = x1 + (by * a - ay * b) / cross, y1 + (ax * b - bx * a) / cross
    start, end = math.atan2(y1 - y, x1 - x), math.atan2(y3 - y, x3 - x)
    sweep = (end - start) % math.tau
    if cross < 0:
        sweep -= math.tau
    return Arc((x, y), math.dist((x, y), part[0]), start, sweep)


def join(parts: list[Part]) -> list[Part] | None:
    """The parts in their sequence around, each one in the direction of the way. None: they are not
    one closed line."""
    way, rest = [parts[0]], list(parts[1:])
    while rest:
        end = way[-1][-1]
        found = [part for part in rest if min(_ends(part, end)) <= CLOSE]
        if len(found) != 1:
            return None
        rest.remove(found[0])
        first, last = _ends(found[0], end)
        way.append(found[0] if first <= last else found[0][::-1])
    return way if math.dist(way[-1][-1], way[0][0]) <= CLOSE else None


def _ends(part: Part, place: Point) -> tuple[float, float]:
    return math.dist(part[0], place), math.dist(part[-1], place)


def corners_of(way: list[Part]) -> list[Corner] | None:
    """The corners of a closed line. None: an arc is not a rounded corner."""
    pieces: list[tuple[Part, Arc | None]] = []
    for part in way:
        arc = arc_of(part) if len(part) == 3 else None
        if arc and abs(arc.sweep) > HALF:  # The end of a slot has two corners.
            half = arc.at(0.5)
            for piece in ((part[0], arc.at(0.25), half), (half, arc.at(0.75), part[-1])):
                pieces.append((piece, arc_of(piece)))
        elif math.dist(part[0], part[-1]) > SMALL:
            pieces.append((part, arc))
    corners = []
    for (last, last_arc), (part, arc) in zip([pieces[-1], *pieces], pieces, strict=False):
        turn = abs(math.remainder(_way_in(part, arc) - _way_out(last, last_arc), math.tau))
        if (arc or last_arc) and turn > TURN:
            return None
        if arc:
            (x, y), (mx, my) = arc.center, arc.at(0.5)
            far = 1 / math.cos(arc.sweep / 2)
            corners.append((x + (mx - x) * far, y + (my - y) * far, arc.radius))
        elif not last_arc and turn > TURN:
            corners.append((*part[0], 0.0))
    return [(round(x, 4), round(y, 4), round(radius, 4)) for x, y, radius in corners]


def _way_in(part: Part, arc: Arc | None) -> float:
    return arc.direction(0) if arc else _angle(part[0], part[-1])


def _way_out(part: Part, arc: Arc | None) -> float:
    return arc.direction(1) if arc else _angle(part[0], part[-1])


def _angle(start: Point, end: Point) -> float:
    return math.atan2(end[1] - start[1], end[0] - start[0])


def parts_with(corners: list[Corner]) -> list[Part]:
    """The lines and the arcs of an outline with these corners.

    Raises:
        InputError: The corners give no closed area, or a radius is too large.
    """
    if len(corners) < 3:
        raise InputError("An outline has three or more corners. Nothing changed.")
    if not all(math.isfinite(value) and 0 <= value < LIMIT for c in corners for value in c):
        raise InputError("A corner of an outline is not possible (mm). Nothing changed.")
    count = len(corners)
    ends, room = [], []
    for index, (x, y, radius) in enumerate(corners):
        before, after = corners[index - 1][:2], corners[(index + 1) % count][:2]
        if math.dist((x, y), after) <= CLOSE:
            raise InputError(f"Two corners are at ({x:g}, {y:g}). Nothing changed.")
        back, on = _angle((x, y), before), _angle((x, y), after)
        inside = abs(math.remainder(on - back, math.tau))
        if inside < TURN:
            raise InputError(
                f"The outline goes back on its way at ({x:g}, {y:g}). Nothing changed."
            )
        length = radius / math.tan(inside / 2) if inside < math.pi - 1e-6 else 0.0
        room.append(length)
        start, end = (_along((x, y), angle, length) for angle in (back, on))
        if length:
            half = back + math.remainder(on - back, math.tau) / 2
            middle = _along((x, y), half, radius / math.sin(inside / 2) - radius)
            ends.append([start, middle, end])
        else:
            ends.append([start, end])
    parts = []
    for index, part in enumerate(ends):
        following = (index + 1) % count
        x, y, _ = corners[index]
        length = math.dist((x, y), corners[following][:2])
        if room[index] + room[following] > length + SMALL:
            raise InputError(
                f"The side from ({x:g}, {y:g}) is {length:.3f} mm long, but the radii of its two "
                f"corners need {room[index] + room[following]:.3f} mm. Nothing changed."
            )
        if len(part) == 3:
            parts.append(part)
        if math.dist(part[-1], ends[following][0]) > SMALL:
            parts.append([part[-1], ends[following][0]])
        else:
            ends[following][0] = part[-1]
    return [tuple(part) for part in parts]


def _along(place: Point, angle: float, length: float) -> Point:
    x, y = place
    return round(x + length * math.cos(angle), 6), round(y + length * math.sin(angle), 6)


def polygon_of(way: list[Part]) -> list[Point]:
    """The points of a closed line, with short lines in place of its arcs."""
    points = []
    for part in way:
        arc = arc_of(part) if len(part) == 3 else None
        points.append(part[0])
        if arc:
            count = math.ceil(abs(arc.sweep) / STEP)
            points += [arc.at(index / count) for index in range(1, count)]
    return points


def points_of(line: Any) -> list[Point]:
    """The points of a line of kicad-python (PolyLine), with short lines in place of its arcs.

    A node is a point or an arc. The point of an arc node is (0, 0), with no error.
    """
    points = []
    for node in line.nodes:
        if node.has_arc:
            places = node.arc.start, node.arc.mid, node.arc.end
            part = tuple((place.x / NM, place.y / NM) for place in places)
            points += [*polygon_of([part]), part[-1]]
        else:
            points.append((node.point.x / NM, node.point.y / NM))
    return points


def circle_polygon(center: Point, radius: float) -> list[Point]:
    arc = Arc(center, radius, 0, math.tau)
    return [arc.at(index / 72) for index in range(72)]


def turned(x: float, y: float, degrees: float) -> tuple[float, float]:
    """Turn a point counterclockwise. Y increases downwards."""
    sin, cos = math.sin(math.radians(degrees)), math.cos(math.radians(degrees))
    return x * cos + y * sin, y * cos - x * sin


def area_of(polygon: list[Point]) -> float:
    pairs = zip(polygon, polygon[1:] + polygon[:1], strict=True)
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in pairs)) / 2


def is_inside(place: Point, polygon: list[Point]) -> bool:
    x, y = place
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def crosses_itself(polygon: list[Point]) -> Point | None:
    """A place where a closed line touches or crosses itself, or None."""
    lines = _lines(polygon)
    last = len(lines) - 1
    for (i, one), (j, two) in itertools.combinations(enumerate(lines), 2):
        if j - i > 1 and (i, j) != (0, last) and _cross(one, two):
            return two[0]
    return None


def cross(one: list[Point], two: list[Point]) -> bool:
    """True when two closed lines touch or cross."""
    return any(_cross(a, b) for a, b in itertools.product(_lines(one), _lines(two)))


def _lines(polygon: list[Point]) -> list[tuple[Point, Point]]:
    return list(zip(polygon, polygon[1:] + polygon[:1], strict=True))


def _cross(one: tuple[Point, Point], two: tuple[Point, Point]) -> bool:
    (a, b), (c, d) = one, two
    if (
        max(a[0], b[0]) < min(c[0], d[0])
        or max(c[0], d[0]) < min(a[0], b[0])
        or max(a[1], b[1]) < min(c[1], d[1])
        or max(c[1], d[1]) < min(a[1], b[1])
    ):
        return False

    def side(p: Point, q: Point, r: Point) -> float:
        value = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0.0 if abs(value) < 1e-9 else value

    return side(a, b, c) * side(a, b, d) <= 0 and side(c, d, a) * side(c, d, b) <= 0
