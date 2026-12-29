"""The change of the outline of a board that has footprints, tracks and zones.

The tool changes only a rectangle, with rounded corners or not. KiCad keeps it as one rectangle, or
as lines on its sides and arcs in its corners. A rectangle would remove an outline
of a different form (board_shape.py changes it). All other closed lines on Edge.Cuts are holes in the
board: they stay.
"""

import math
from dataclasses import dataclass, replace
from typing import Any

from ..errors import InputError
from .board_edit import NM, commit
from .contour import CLOSE, Point
from .new_board import Outline, check_outline, outline_item
from .routing import fill_zones
from .zones import copper_zones, zone_outline


@dataclass(frozen=True)
class OutlineChange:
    """The new values in mm. None: the value stays."""

    left: float | None = None
    top: float | None = None
    width: float | None = None
    height: float | None = None
    radius: float | None = None


@dataclass(frozen=True)
class OutlineDone:
    old: Outline
    new: Outline
    zones: int  # The zones that had the old outline and have the new one.
    others: int  # The other copper zones.
    items: tuple[Any, ...] = ()  # No track and no via for a picture of the errors.


def _point(place: Any) -> Point:
    return place.x / NM, place.y / NM


def edges(board: Any) -> list[Any]:
    from kipy.proto.board.board_types_pb2 import BoardLayer

    return [shape for shape in board.get_shapes() if shape.layer == BoardLayer.BL_Edge_Cuts]


def places_of(shape: Any) -> list[Point]:
    """Points of a shape that give its box: the ends of a line, and also the middle of an arc."""
    from kipy.board_types import BoardArc, BoardCircle, BoardPolygon, BoardRectangle, BoardSegment

    if isinstance(shape, BoardRectangle):
        return [_point(shape.top_left), _point(shape.bottom_right)]
    if isinstance(shape, BoardSegment):
        return [_point(shape.start), _point(shape.end)]
    if isinstance(shape, BoardArc):
        return [_point(shape.start), _point(shape.mid), _point(shape.end)]
    if isinstance(shape, BoardCircle):
        (x, y), radius = _point(shape.center), shape.radius() / NM
        return [(x - radius, y - radius), (x + radius, y + radius)]
    if isinstance(shape, BoardPolygon):
        return [_point(node.point) for part in shape.polygons for node in part.outline.nodes]
    raise InputError("The outline has a curve that the tool cannot change. Nothing changed.")


def box_of(points: list[Point]) -> tuple[float, float, float, float]:
    xs, ys = [x for x, _ in points], [y for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= CLOSE


def read_outline(board: Any) -> tuple[Outline, list[Any], list[Any]]:
    """The rectangle around the board, its shapes, and the other shapes on Edge.Cuts.

    Raises:
        InputError: The board has no outline, or its outline is not a rectangle.
    """
    from kipy.board_types import BoardArc, BoardRectangle, BoardSegment

    shapes = edges(board)
    if not shapes:
        raise InputError("The board has no outline on Edge.Cuts. Nothing changed.")
    left, top, right, bottom = box_of([place for shape in shapes for place in places_of(shape)])
    box = Outline(left, top, right - left, bottom - top)

    def sides(place: Point) -> set[str]:
        x, y = place
        near = {"left": (x, left), "right": (x, right), "top": (y, top), "bottom": (y, bottom)}
        return {side for side, (a, b) in near.items() if _near(a, b)}

    for shape in shapes:
        if isinstance(shape, BoardRectangle) and box_of(places_of(shape)) == (
            left,
            top,
            right,
            bottom,
        ):
            radius = shape.proto.shape.rectangle.corner_radius.value_nm / NM
            others = [other for other in shapes if other is not shape]
            return replace(box, radius=radius), [shape], others
    lines, corners, others = [], [], []
    for shape in shapes:
        ends = [sides(place) for place in (places_of(shape)[0], places_of(shape)[-1])]
        if isinstance(shape, BoardSegment) and ends[0] & ends[1]:
            lines.append(shape)
        elif isinstance(shape, BoardArc) and all(ends):
            corners.append(shape)
        else:
            others.append(shape)
    radii = [abs(a - b) for arc in corners for a, b in zip(*_ends(arc), strict=True)]
    radius = radii[0] if radii else 0.0
    length = sum(math.dist(*_ends(line)) for line in lines)
    if (
        len(corners) not in (0, 4)
        or not all(_near(value, radius) for value in radii)
        or abs(length - 2 * (box.width + box.height) + 8 * radius) > 8 * CLOSE
    ):
        raise InputError(
            "The outline of the board is not a rectangle, and the tool would remove its form. "
            "Nothing changed. change_board_shape changes an outline of any form."
        )
    return replace(box, radius=radius), [*lines, *corners], others


def _ends(shape: Any) -> tuple[Point, Point]:
    return _point(shape.start), _point(shape.end)


def apply_outline(board: Any, change: OutlineChange) -> OutlineDone:
    """Change the outline and the zones that have the same outline, in one commit. Then fill all
    zones (a step of its own in the undo list).

    Raises:
        InputError: The outline is not a rectangle, it is locked, a value is not possible, or a hole
            of the board does not stay in the new outline.
    """
    from kipy.board_types import BoardRectangle

    old, shapes, others = read_outline(board)
    values = {name: value for name, value in vars(change).items() if value is not None}
    new = replace(old, **values)
    check_outline(new)
    if new == old:
        raise InputError("The board has this outline already. Nothing changed.")
    if any(shape.locked for shape in shapes):
        raise InputError("The outline is locked. Nothing changed. Ask the user first.")
    right, bottom = new.left + new.width, new.top + new.height
    for x, y in (place for shape in others for place in places_of(shape)):
        if not (new.left < x < right and new.top < y < bottom):
            raise InputError(
                f"A hole of the board (on Edge.Cuts, at {x:g}, {y:g}) does not stay in the new "
                "outline. Nothing changed."
            )
    zones = copper_zones(board)
    follow = [zone for zone in zones if has_outline(zone, old)]
    if any(zone.locked for zone in follow):
        raise InputError("A zone with the old outline is locked. Nothing changed. Ask the user.")
    for zone in follow:
        zone.outline = zone_outline(rectangle_of(new))
    with commit(board, "Change the board outline"):
        if isinstance(shapes[0], BoardRectangle):
            item = outline_item(new, shapes[0])
            board.update_items([item, *follow])
        else:
            item = outline_item(new)
            item.attributes.stroke.width = shapes[0].attributes.stroke.width
            board.remove_items(shapes)
            board.create_items([item])
            if follow:
                board.update_items(follow)
    fill_zones(board)
    return OutlineDone(old, new, len(follow), len(zones) - len(follow))


def rectangle_of(outline: Outline) -> tuple[Point, ...]:
    left, top = outline.left, outline.top
    right, bottom = left + outline.width, top + outline.height
    return (left, top), (right, top), (right, bottom), (left, bottom)


def has_outline(zone: Any, outline: Outline) -> bool:
    points = [_point(node.point) for node in zone.outline.outline.nodes]
    corners = rectangle_of(outline)
    return len(points) == 4 and all(
        any(math.dist(point, corner) <= 0.1 for point in points) for corner in corners
    )


def outside(board: Any, outline: Outline) -> set[str]:
    """The footprints with their position outside of a rectangle."""
    right, bottom = outline.left + outline.width, outline.top + outline.height
    return {
        footprint.reference_field.text.value or footprint.id.value[:8]
        for footprint in board.get_footprints()
        for x, y in [_point(footprint.position)]
        if not (outline.left <= x <= right and outline.top <= y <= bottom)
    }
