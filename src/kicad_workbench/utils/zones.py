"""The copper zones of a board: their data, new zones, and the removal of zones."""

import math
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM, commit, to_nm
from .contour import area_of, crosses_itself
from .documents import Project
from .net_names import shown_name
from .routing import distance, fill_zones
from .session import KicadError, OpenDocument, copy_of

ID_LENGTH = 8  # The first characters of the ID of KiCad.
SMALLEST_AREA = 0.0001  # mm²: a smaller outline is a line.
SAME_PLACE = 0.001  # mm: a smaller difference of two fills is only a rounding.

Point = tuple[float, float]


@dataclass(frozen=True)
class NewZone:
    """A zone in mm. No outline: the full board. The defaults are the ones of the board editor."""

    net: str
    layers: tuple[str, ...]
    outline: tuple[tuple[float, float], ...] = ()
    name: str = ""
    priority: int = 0
    clearance: float = 0.5
    min_width: float = 0.25
    connection: str = "thermal"
    thermal_gap: float = 0.5
    spoke_width: float = 0.5


@dataclass(frozen=True)
class ZoneChange:
    zones: tuple[NewZone, ...] = ()
    removals: tuple[str, ...] = ()


@dataclass(frozen=True)
class ZoneFill:
    """The fill of a zone on one layer: its area in mm² and the number of its separate parts."""

    layer: str
    area: float
    parts: int


@dataclass(frozen=True)
class CopperZone:
    key: str
    name: str
    net: str
    priority: int
    clearance: float
    box: tuple[float, float, float, float]
    fills: tuple[ZoneFill, ...]
    locked: bool


@dataclass(frozen=True)
class ZonesDone:
    added: int
    removed: int
    items: tuple[Any, ...] = ()  # No track and no via for a picture of the errors.


def read_zones(board: Any) -> list[CopperZone]:
    """The copper zones, with the fill that they have now. No rule areas and no zones of a
    footprint."""
    zones, result = copper_zones(board), []
    for key, zone in zip(short_keys(zones), zones, strict=True):
        filled = zone.filled_polygons
        result.append(
            CopperZone(
                key=key,
                name=zone.name,
                net=shown_name(zone.net.name),
                priority=zone.priority,
                clearance=(zone.clearance or 0) / NM,
                box=box_of(zone),
                fills=tuple(
                    ZoneFill(
                        board.get_layer_name(layer),
                        sum(_area(polygon) for polygon in filled.get(layer, [])),
                        len(filled.get(layer, [])),
                    )
                    for layer in zone.layers
                ),
                locked=zone.locked,
            )
        )
    return result


def short_keys(zones: list[Any]) -> list[str]:
    """The first characters of the ID of each zone. The IDs of an old board can start with the same
    zeros: then the full ID is necessary."""
    keys = [zone.id.value for zone in zones]
    short = Counter(key[:ID_LENGTH] for key in keys)
    return [key[:ID_LENGTH] if short[key[:ID_LENGTH]] == 1 else key for key in keys]


def box_of(zone: Any) -> tuple[float, float, float, float]:
    """The box of the outline [left, top, right, bottom] in mm."""
    places = [node.point for node in zone.outline.outline.nodes]
    xs, ys = [p.x / NM for p in places], [p.y / NM for p in places]
    return min(xs), min(ys), max(xs), max(ys)


def apply_zones(board: Any, change: ZoneChange) -> ZonesDone:
    """Remove and add zones in one commit, then fill all zones (a step of its own in the undo
    list)."""
    old = zones_to_remove(copper_zones(board), change.removals, "zone")
    new = _new_zones(board, change.zones)
    with commit(board, "Change zones"):
        if old:
            board.remove_items(old)
        if new and len(board.create_items(new)) != len(new):
            raise KicadError("KiCad did not make all zones. Nothing changed.")
    fill_zones(board)
    return ZonesDone(len(new), len(old))


def copper_zones(board: Any) -> list[Any]:
    from kipy.proto.board.board_types_pb2 import ZoneType

    return [zone for zone in board.get_zones() if zone.type == ZoneType.ZT_COPPER]


def new_fill(board: Any) -> tuple[int, int]:
    """Fill all zones. Return the number of the copper zones whose copper changed, and the number of
    all copper zones.

    KiCad gives the same copper for the same board. Thus a zone that changed had an old fill.
    """
    old = _fills(board)
    if not old:
        return 0, 0
    fill_zones(board)
    new = _fills(board)
    return sum(not _same_fill(fill, new.get(key, {})) for key, fill in old.items()), len(old)


def old_fills(project: Project, opened: OpenDocument) -> tuple[int, int]:
    """As new_fill, on a copy of the board: the board does not change."""
    if not copper_zones(opened.api):
        return 0, 0
    with copy_of(project, opened) as board:
        return new_fill(board)


def _fills(board: Any) -> dict[str, dict[int, list[list[Point]]]]:
    """The outlines and the holes of the copper of each zone on each layer, in mm."""
    return {
        zone.id.value: {
            layer: [_points(line) for part in found for line in (part.outline, *part.holes)]
            for layer, found in zone.filled_polygons.items()
        }
        for zone in copper_zones(board)
    }


def _same_fill(old: dict[int, list[list[Point]]], new: dict[int, list[list[Point]]]) -> bool:
    """True when no corner of one fill is away from the lines of the other fill.

    The polygons are not always equal: with new tracks in the same session, KiCad can give one more
    corner in the middle of a line than for the board from its file.
    """
    return old.keys() == new.keys() and all(
        _is_on(old[layer], new[layer]) and _is_on(new[layer], old[layer]) for layer in old
    )


def _is_on(lines: list[list[Point]], others: list[list[Point]]) -> bool:
    """True when each corner of the lines is on one of the other lines."""
    known = {point for line in others for point in line}
    return all(
        any(
            distance(point, *edge) <= SAME_PLACE
            for line in others
            for edge in zip(line, line[1:] + line[:1], strict=True)
        )
        for line in lines
        for point in line
        if point not in known
    )


def _points(line: Any) -> list[Point]:
    return [(node.point.x / NM, node.point.y / NM) for node in line.nodes]


def _area(polygon: Any) -> float:
    def of(line: Any) -> float:
        points = _points(line)
        pairs = zip(points, points[1:] + points[:1], strict=True)
        return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in pairs)) / 2

    return of(polygon.outline) - sum(of(hole) for hole in polygon.holes)


def zones_to_remove(zones: list[Any], keys: tuple[str, ...], noun: str) -> list[Any]:
    """The zones with these IDs. The noun is for the messages.

    Raises:
        InputError: An ID is not there, or a zone is locked.
    """
    by_key = {zone.id.value: zone for zone in zones}
    by_key |= dict(zip(short_keys(zones), zones, strict=True))
    result = {}
    for key in keys:
        found = by_key.get(key)
        if found is None:
            raise InputError(f"The board has no {noun} {key!r} (list_zones). Nothing changed.")
        if found.locked:
            raise InputError(f"The {noun} {key} is locked. Nothing changed. Ask the user first.")
        result[found.id.value] = found
    return list(result.values())


def _new_zones(board: Any, zones: tuple[NewZone, ...]) -> list[Any]:
    from kipy.util.board_layer import is_copper_layer

    if not zones:
        return []
    nets = {shown_name(net.name): net for net in board.get_nets() if net.name}
    layers = {
        board.get_layer_name(layer): layer
        for layer in board.get_enabled_layers()
        if is_copper_layer(layer)
    }
    return [_new_zone(board, zone, nets, layers) for zone in zones]


def _new_zone(board: Any, new: NewZone, nets: dict[str, Any], layers: dict[str, Any]) -> Any:
    from kipy.board_types import Zone
    from kipy.proto.board.board_types_pb2 import ZoneConnectionStyle

    styles = {
        "thermal": ZoneConnectionStyle.ZCS_THERMAL,
        "solid": ZoneConnectionStyle.ZCS_FULL,
        "none": ZoneConnectionStyle.ZCS_NONE,
    }
    # KiCad makes a net that is not there, thus a wrong name gives a zone with no connection.
    if new.net not in nets:
        raise InputError(f"The board has no net {new.net!r} (list_board_nets). Nothing changed.")
    if not new.layers or (missing := [name for name in new.layers if name not in layers]):
        wrong = f"has no copper layer {', '.join(missing)}" if new.layers else "needs a layer"
        raise InputError(
            f"The zone of {new.net} {wrong}. The copper layers of the board: "
            f"{', '.join(layers)}. Nothing changed."
        )
    if new.connection not in styles:
        raise InputError(
            f"{new.connection!r} is not a connection: thermal, solid or none. Nothing changed."
        )
    if new.min_width <= 0 or min(new.clearance, new.thermal_gap, new.priority) < 0:
        raise InputError(f"A size of the zone of {new.net} is not possible. Nothing changed.")
    if new.connection == "thermal" and new.spoke_width < new.min_width:
        raise InputError(
            f"The spokes of the zone of {new.net} are narrower than its min_width: KiCad does not "
            "draw them. Nothing changed."
        )
    zone = Zone()
    zone.name, zone.priority = new.name, new.priority
    zone.net = nets[new.net]
    zone.layers = [layers[name] for name in new.layers]
    zone.clearance = to_nm(new.clearance)
    zone.min_thickness = to_nm(new.min_width)
    zone.connection.zone_connection = styles[new.connection]
    # The API has 0 for these sizes when they are not there: a pad with no gap and no spokes.
    zone.connection.thermal_spokes.gap = to_nm(new.thermal_gap)
    zone.connection.thermal_spokes.width = to_nm(new.spoke_width)
    zone.outline = zone_outline(new.outline or _board_corners(board))
    return zone


def _board_corners(board: Any) -> tuple[tuple[float, float], ...]:
    """The box around the outline of the board. KiCad cuts the fill at the outline itself."""
    from kipy.proto.board.board_commands_pb2 import BoardBoundingBoxMode

    box = board.get_board_bounding_box(BoardBoundingBoxMode.BBBM_BOARD_EDGES_ONLY)
    if not box.size.x or not box.size.y:
        raise InputError("The board has no outline: give the outline of the zone. Nothing changed.")
    left, top = box.pos.x / NM, box.pos.y / NM
    right, bottom = left + box.size.x / NM, top + box.size.y / NM
    return (left, top), (right, top), (right, bottom), (left, bottom)


def zone_outline(points: tuple[tuple[float, float], ...]) -> Any:
    from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode

    if len(points) < 3 or not all(
        len(point) == 2 and all(math.isfinite(value) for value in point) for point in points
    ):
        raise InputError("An outline has three or more points [x, y] in mm. Nothing changed.")
    corners = list(points[:-1] if points[0] == points[-1] else points)
    if area_of(corners) < SMALLEST_AREA:
        x, y = corners[0]
        raise InputError(f"The outline at ({x:g}, {y:g}) has no area. Nothing changed.")
    if place := crosses_itself(corners):
        raise InputError(
            f"The outline crosses or touches itself near ({place[0]:g}, {place[1]:g}). Give the "
            "corners in their sequence around. Nothing changed."
        )
    line = PolyLine()
    for x, y in corners:
        line.append(PolyLineNode.from_xy(to_nm(x), to_nm(y)))
    polygon = PolygonWithHoles()
    polygon.outline = line
    return polygon
