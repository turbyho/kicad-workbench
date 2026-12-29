"""The form of a board: its outline of any form, and the cutouts in it, on Edge.Cuts."""

import math
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM, commit
from .board_outline import edges, has_outline, places_of, rectangle_of
from .board_reader import number
from .contour import (
    CLOSE,
    LIMIT,
    Corner,
    Part,
    Point,
    area_of,
    circle_polygon,
    corners_of,
    cross,
    crosses_itself,
    is_inside,
    join,
    parts_with,
    polygon_of,
)
from .new_board import OUTLINE_WIDTH, Outline
from .routing import fill_zones
from .session import KicadError
from .zones import copper_zones, short_keys, zone_outline


@dataclass(frozen=True)
class Form:
    """A closed form: corners [x, y, radius], or a circle [x, y, diameter]."""

    corners: tuple[Corner, ...] = ()
    circle: Corner | None = None


@dataclass(frozen=True)
class Contour:
    """A closed line on Edge.Cuts. No form: an arc of it is not a rounded corner."""

    polygon: list[Point]
    form: Form | None
    items: tuple[Any, ...] = ()
    key: str = ""

    def box(self) -> Outline:
        xs, ys = zip(*self.polygon, strict=True)
        return Outline(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def text(self) -> str:
        """The box, and the form as the tool gets it."""
        box = self.box()
        right, bottom = box.left + box.width, box.top + box.height
        text = (
            f"{number(box.width)} x {number(box.height)} mm, from ({number(box.left)}, "
            f"{number(box.top)}) to ({number(right)}, {number(bottom)})"
        )
        if self.form is None:
            return f"{text}, {len(self.items)} lines and arcs that are no list of corners"
        if self.form.circle:
            x, y, diameter = map(number, self.form.circle)
            return f"{text}, a circle: x {x}, y {y}, diameter {diameter}"
        corners = (map(number, c if c[2] else c[:2]) for c in self.form.corners)
        return f"{text}, corners: {', '.join(f'[{", ".join(corner)}]' for corner in corners)}"


@dataclass(frozen=True)
class BoardShape:
    outline: Contour
    cutouts: list[Contour]

    def text(self) -> str:
        lines = [f"- Outline: {self.outline.text()}"]
        lines += [f"- Cutout {item.key or '(new)'}: {item.text()}" for item in self.cutouts]
        return "\n".join(lines)

    def has(self, place: Point) -> bool:
        """True when a place is on the board, and not in a cutout."""
        return is_inside(place, self.outline.polygon) and not any(
            is_inside(place, cutout.polygon) for cutout in self.cutouts
        )


@dataclass(frozen=True)
class ShapeChange:
    """No outline: it stays. The removals are the keys of cutouts."""

    outline: Form | None = None
    cutouts: tuple[Form, ...] = ()
    removals: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShapeDone:
    old: BoardShape
    new: BoardShape
    zones: int  # The zones that had the box of the old outline and have the new one.
    others: int  # The other copper zones.
    items: tuple[Any, ...] = ()  # No track and no via for a picture of the errors.


def read_shape(board: Any) -> BoardShape:
    """The outline and the cutouts of a board.

    Raises:
        InputError: The board has no outline, the lines are not closed, or there is more than one
            board.
    """
    shapes = edges(board)
    if not shapes:
        raise InputError("The board has no outline on Edge.Cuts.")
    groups = _groups(shapes)
    contours = [
        Contour(*_form(group), tuple(group), key)
        for group, key in zip(groups, short_keys([group[0] for group in groups]), strict=True)
    ]
    outline = max(contours, key=lambda contour: area_of(contour.polygon))
    cutouts = [contour for contour in contours if contour is not outline]
    for cutout in cutouts:
        if not is_inside(cutout.polygon[0], outline.polygon):
            x, y = cutout.polygon[0]
            raise InputError(
                f"Edge.Cuts has more than one board: ({x:g}, {y:g}) is outside of the largest one."
            )
    return BoardShape(outline, cutouts)


def shape_text(board: Any) -> str:
    """The outline and the cutouts for a user, or the reason why the tool cannot read them."""
    try:
        return read_shape(board).text()
    except InputError as error:
        return f"- ⚠️ No outline to change: {error}"


def _groups(shapes: list[Any]) -> list[list[Any]]:
    """The shapes that touch with their ends. A rectangle, a circle and a polygon are closed."""
    from kipy.board_types import BoardArc, BoardSegment

    groups, rest = [], list(shapes)
    while rest:
        group = [rest.pop(0)]
        if isinstance(group[0], BoardArc | BoardSegment):
            for item in group:  # The list gets the neighbors of its items.
                ends = _part(item)[0], _part(item)[-1]
                near = [
                    other
                    for other in rest
                    if isinstance(other, BoardArc | BoardSegment)
                    and any(
                        math.dist(end, place) <= CLOSE
                        for end in ends
                        for place in (_part(other)[0], _part(other)[-1])
                    )
                ]
                group += near
                rest = [other for other in rest if not any(other is item for item in near)]
        groups.append(group)
    return groups


def _part(shape: Any) -> Part:
    return tuple(places_of(shape))


def _form(group: list[Any]) -> tuple[list[Point], Form | None]:
    from kipy.board_types import BoardCircle, BoardPolygon, BoardRectangle

    first = group[0]
    if isinstance(first, BoardCircle):
        center, radius = (first.center.x / NM, first.center.y / NM), first.radius() / NM
        return circle_polygon(center, radius), Form(circle=(*center, 2 * radius))
    if isinstance(first, BoardRectangle):
        (x1, y1), (x2, y2) = places_of(first)
        left, right, top, bottom = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
        radius = first.proto.shape.rectangle.corner_radius.value_nm / NM
        corners = [(left, top), (right, top), (right, bottom), (left, bottom)]
        form = Form(tuple((x, y, radius) for x, y in corners))
        return polygon_of(parts_with(list(form.corners))), form
    if isinstance(first, BoardPolygon):
        points = places_of(first)
        return points, Form(tuple((x, y, 0.0) for x, y in points))
    way = join([_part(shape) for shape in group])
    if way is None:
        (x, y), *_ = _part(first)
        raise InputError(
            f"The lines on Edge.Cuts at ({x:g}, {y:g}) are not one closed line. A part of the "
            "outline can be in a footprint."
        )
    corners = corners_of(way)
    return polygon_of(way), Form(tuple(corners)) if corners else None


def new_contour(form: Form) -> tuple[Contour, list[Part]]:
    """The contour of a form, and its lines and arcs (none for a circle).

    Raises:
        InputError: The form is not possible.
    """
    if form.circle:
        x, y, diameter = form.circle
        radius = diameter / 2
        if not all(map(math.isfinite, form.circle)) or not (
            0 < diameter and radius <= min(x, y) and max(x, y) + radius < LIMIT
        ):
            raise InputError(
                f"The circle at ({x:g}, {y:g}) with the diameter {diameter:g} is not possible. "
                "Nothing changed."
            )
        return Contour(circle_polygon((x, y), radius), form), []
    parts = parts_with(list(form.corners))
    contour = Contour(polygon_of(parts), form)
    if place := crosses_itself(contour.polygon):
        raise InputError(
            f"The outline crosses or touches itself near ({place[0]:g}, {place[1]:g}). Give the "
            "corners in their sequence around. Nothing changed."
        )
    return contour, parts


def apply_shape(board: Any, change: ShapeChange) -> ShapeDone:
    """Change the outline and the cutouts, and the zones with the box of the old outline, in one
    commit. Then fill all zones (a step of its own in the undo list).

    Raises:
        InputError: A form is not possible, a cutout is not fully in the outline, or an item is
            locked. Nothing changed.
        KicadError: KiCad refuses a request.
    """
    try:
        old = read_shape(board)
    except InputError as error:
        raise InputError(f"{error} Nothing changed.") from None
    keys = {cutout.key for cutout in old.cutouts}
    if missing := [key for key in change.removals if key not in keys]:
        raise InputError(
            f"The board has no cutout {', '.join(missing)}. Its cutouts: "
            f"{', '.join(sorted(keys)) or 'none'}. Nothing changed."
        )
    removed = [cutout for cutout in old.cutouts if cutout.key in change.removals]
    kept = [cutout for cutout in old.cutouts if cutout.key not in change.removals]
    drawn = [new_contour(form) for form in change.cutouts]
    outline = old.outline
    if change.outline:
        outline, parts = new_contour(change.outline)
        drawn.insert(0, (outline, parts))
        removed.insert(0, old.outline)
    cutouts = [*kept, *(contour for contour, _ in drawn[bool(change.outline) :])]
    _check_cutouts(outline, cutouts)
    if any(item.locked for contour in removed for item in contour.items):
        raise InputError("A line of the outline is locked. Nothing changed. Ask the user first.")
    zones = copper_zones(board)
    follow = [zone for zone in zones if change.outline and has_outline(zone, old.outline.box())]
    if any(zone.locked for zone in follow):
        raise InputError("A zone with the old outline is locked. Nothing changed. Ask the user.")
    for zone in follow:
        zone.outline = zone_outline(rectangle_of(outline.box()))
    width = old.outline.items[0].attributes.stroke.width or round(OUTLINE_WIDTH * NM)
    new = [item for contour, parts in drawn for item in _items(contour, parts, width)]
    with commit(board, "Change the board shape"):
        if gone := [item for contour in removed for item in contour.items]:
            board.remove_items(gone)
        if new and len(board.create_items(new)) != len(new):
            raise KicadError("KiCad did not make all lines of the outline. Nothing changed.")
        if follow:
            board.update_items(follow)
    fill_zones(board)
    return ShapeDone(old, BoardShape(outline, cutouts), len(follow), len(zones) - len(follow))


def _check_cutouts(outline: Contour, cutouts: list[Contour]) -> None:
    for index, cutout in enumerate(cutouts):
        x, y = cutout.polygon[0]
        name = f"The cutout {cutout.key or f'near ({x:g}, {y:g})'}"
        if not is_inside((x, y), outline.polygon) or cross(cutout.polygon, outline.polygon):
            raise InputError(
                f"{name} is not fully inside of the outline. A notch at the edge is a part of the "
                "outline: give it as corners of the outline. Nothing changed."
            )
        for other in cutouts[:index]:
            if (
                cross(cutout.polygon, other.polygon)
                or is_inside((x, y), other.polygon)
                or is_inside(other.polygon[0], cutout.polygon)
            ):
                raise InputError(f"{name} is over an other cutout. Nothing changed.")


def _items(contour: Contour, parts: list[Part], width: int) -> list[Any]:
    from kipy.board_types import BoardArc, BoardCircle, BoardSegment
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    def vector(place: Point) -> Any:
        return Vector2.from_xy(*(round(value * NM) for value in place))

    items: list[Any] = []
    if contour.form and contour.form.circle:
        x, y, diameter = contour.form.circle
        circle = BoardCircle()
        circle.center, circle.radius_point = vector((x, y)), vector((x + diameter / 2, y))
        items.append(circle)
    for part in parts:
        item = BoardArc() if len(part) == 3 else BoardSegment()
        item.start, item.end = vector(part[0]), vector(part[-1])
        if len(part) == 3:
            item.mid = vector(part[1])
        items.append(item)
    for item in items:
        item.layer = BoardLayer.BL_Edge_Cuts
        item.attributes.stroke.width = width
    return items


def off_board(board: Any, shape: BoardShape) -> set[str]:
    """The footprints with their position outside of the outline or in a cutout."""
    return {
        footprint.reference_field.text.value or footprint.id.value[:8]
        for footprint in board.get_footprints()
        if not shape.has((footprint.position.x / NM, footprint.position.y / NM))
    }
