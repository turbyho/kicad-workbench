"""The places near a pad or a point where a via has room on all copper layers.

The raster of the grid of vias (via_grid.py) gives the places, and KiCad examines each one with its
DRC on a copy of the board. The answer has the nearest place in each of eight directions: the
nearest places alone would all be in one gap.
"""

import math
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM
from .board_picture import Region
from .board_reader import Copper, read_copper, read_info
from .board_shape import read_shape
from .documents import Project
from .routing import apply_change, try_change
from .session import OpenDocument
from .via_grid import (
    ATTEMPTS,
    STEP,
    GridPlan,
    Point,
    Raster,
    ViaGrid,
    ViaSizes,
    blocked_squares,
    fills_of,
    read_sizes,
    vias_of,
)

DIRECTIONS = ("right", "down right", "down", "down left", "left", "up left", "up", "up right")


@dataclass(frozen=True)
class ViaSearch:
    """near: a pad ("U3.4") or a point. No net: the net of the pad. The sizes are in mm, the default
    comes from the net class."""

    near: str | Point
    distance: float
    net: str = ""
    diameter: float | None = None
    drill: float | None = None


@dataclass(frozen=True)
class FreePlace:
    place: Point
    distance: float
    direction: str
    zones: tuple[str, ...]  # The layers where the via is in the fill of a zone of its net.


@dataclass(frozen=True)
class Found:
    """old: the vias of the net that are there. smallest: the smallest via that the board permits."""

    net: str
    center: Point
    sizes: ViaSizes
    places: list[FreePlace]
    old: list[FreePlace]
    smallest: tuple[float, float]


class _NothingFreeError(Exception):
    """There is no place for KiCad to examine."""


def search_places(project: Project, opened: OpenDocument, search: ViaSearch) -> Found:
    """The free places for a via, with no change of the board.

    Raises:
        InputError: The net, the pad or a size is not correct, or the board has no closed outline.
        KicadError: KiCad refuses a request.
    """
    refused: list[Point] = []
    results: list[Found] = []

    def apply(board: Any) -> Any:
        results.append(read_places(board, search, refused))
        found = results[-1]
        if not found.places:
            raise _NothingFreeError
        grid = ViaGrid(found.net, 0, found.sizes.diameter, found.sizes.drill)
        plan = GridPlan(tuple(p.place for p in found.places), (), 0, None, None, 0)
        return apply_change(board, vias_of(board, grid, plan))

    for _attempt in range(ATTEMPTS):
        try:
            trial = try_change(project, opened, apply)
        except _NothingFreeError:
            break
        wrong = {key for violation in trial.errors for key in violation.ids}
        places = [
            (item.position.x / NM, item.position.y / NM)
            for item in trial.applied.items
            if item.id.value in wrong
        ]
        if not places:
            break
        refused += places
        good = [p for p in results[-1].places if all(math.dist(p.place, x) > STEP for x in places)]
        results[-1].places[:] = good
    return results[-1]


def read_places(board: Any, search: ViaSearch, refused: list[Point]) -> Found:
    """The places on a board whose zones have their fill, without the places that KiCad refused."""
    copper = read_copper(board)
    center, net = _start(copper, search)
    sizes = read_sizes(board, net, search.diameter, search.drill)
    shape, limits = read_shape(board), read_info(board).minimums
    x, y = center
    if not shape.has(center):
        raise InputError(f"The point {x:g}, {y:g} is not on the board.")
    limit = search.distance
    raster = Raster((x - limit, y - limit, x + limit, y + limit))
    free = raster.empty()
    for contour in (shape.outline, *shape.cutouts):
        inside = raster.empty()
        raster.add_polygon(inside, contour.polygon)
        free = [a ^ b for a, b in zip(free, inside, strict=True)]
    room = 2 * limit + sizes.diameter  # Items that are farther away change nothing.
    region = Region(x - room, y - room, 2 * room, 2 * room)
    near = [item for item in copper if item.touches(region)]
    blocked = blocked_squares(board, raster, near, net, sizes)
    edge = sizes.radius + limits["copper to edge"]
    for contour in (shape.outline, *shape.cutouts):
        line = contour.polygon
        for start, end in zip(line, line[1:] + line[:1], strict=True):
            raster.add_track(blocked, start, end, edge)
    # Two holes need their own distance, also in one net.
    apart = max(sizes.diameter + max(sizes.clearance, STEP), sizes.drill + limits["hole to hole"])
    own = [item for item in near if item.name == "Via" and item.net == net]
    taken = raster.discs((item.places[0] for item in own), apart)
    wrong = raster.discs(refused, 2 * STEP)
    circle = raster.discs([center], limit)
    rows = zip(free, circle, blocked, taken, wrong, strict=True)
    free = [a & b & ~c & ~d & ~e for a, b, c, d, e in rows]
    planes = {}
    for layer, lines in fills_of(board, net).items():
        planes[board.get_layer_name(layer)] = bits = raster.empty()
        for line in lines:
            raster.add_polygon(bits, line)

    def described(place: Point) -> FreePlace:
        place = round(place[0], 3), round(place[1], 3)
        zones = tuple(name for name, bits in planes.items() if raster.has(bits, place))
        return FreePlace(place, math.dist(center, place), direction_of(center, place), zones)

    old = [described(item.places[0]) for item in own]
    return Found(
        net,
        center,
        sizes,
        [described(place) for place in _select(raster, free, center, apart)],
        sorted((p for p in old if p.distance <= limit), key=lambda p: p.distance),
        (limits["via diameter"], limits["through hole"]),
    )


def _start(copper: list[Copper], search: ViaSearch) -> tuple[Point, str]:
    """The place where the search starts, and the net of the via."""
    if not isinstance(search.near, str):
        if not search.net:
            raise InputError("Give the net of the via: only a pad has a net of its own.")
        return search.near, search.net
    pads = [item for item in copper if item.name == search.near]
    if not pads or search.near in ("Track", "Via"):
        raise InputError(f"The board has no pad {search.near} (list_copper).")
    if len(pads) > 1:
        places = ", ".join(f"[{x:g}, {y:g}]" for x, y in (pad.places[0] for pad in pads))
        raise InputError(
            f"{len(pads)} pads have the name {search.near}: give one of these places, {places}, and "
            f"the net ({pads[0].net or 'none'})."
        )
    if not (net := search.net or pads[0].net):
        raise InputError(f"The pad {search.near} has no net: give the net of the via.")
    return pads[0].places[0], net


def direction_of(center: Point, place: Point) -> str:
    """The direction on the screen: Y goes down."""
    angle = math.atan2(place[1] - center[1], place[0] - center[0])
    return DIRECTIONS[round(angle / (math.pi / 4)) % 8]


def _select(raster: Raster, free: list[int], center: Point, apart: float) -> list[Point]:
    """The nearest free place in each direction, with room for all of them at the same time."""
    places = []
    for row, bits in enumerate(free):
        while bits:
            lowest = bits & -bits
            places.append(raster.place(row, lowest.bit_length() - 1))
            bits ^= lowest
    found: dict[str, Point] = {}
    for place in sorted(places, key=lambda place: math.dist(place, center)):
        direction = direction_of(center, place)
        if direction not in found and all(math.dist(place, x) >= apart for x in found.values()):
            found[direction] = place
    return list(found.values())
