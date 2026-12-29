"""The routing: new tracks and vias from the paths of the agent, and the test of a path.

KiCad examines a path before the board gets it. The DRC of KiCad does not see the changes of an open
commit. Thus a copy of the board gets the path first, with a new fill of the zones and a DRC.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_comparison import new_violations
from .board_edit import NM, commit, to_nm
from .board_picture import (
    Marks,
    Region,
    default_layers,
    draw_board,
    read_labels,
    region_around,
)
from .board_reader import BACK, FRONT
from .documents import Project
from .drc import check_board
from .net_names import shown_name
from .ratsnest import Point, Ratsnest, read_ratsnest
from .session import KicadError, OpenDocument, copy_of
from .violations import CheckResult, Violation

FILL_SECONDS = 600


@dataclass(frozen=True)
class Route:
    """A path of one net. Each point is a pad ("U1.3"), a place (x, y), or a place with the layer
    from there on (x, y, layer): there, the path gets a via. None: the value of the net class."""

    net: str
    layer: str
    points: tuple[str | tuple, ...]
    width: float | None = None
    via_diameter: float | None = None
    via_drill: float | None = None


@dataclass(frozen=True)
class Removal:
    """The tracks and the vias of a net, or only a part of them.

    region: the ones that are fully in it. at: the one track or via at this place, in mm. When
    there are more, it is the one with its middle there.
    layer: only the tracks on this layer.
    """

    net: str
    region: Region | None = None
    at: Point | None = None
    layer: str = ""


@dataclass(frozen=True)
class Change:
    routes: tuple[Route, ...] = ()
    removals: tuple[Removal, ...] = ()


@dataclass(frozen=True)
class Applied:
    """What a change did: the numbers of its items, and the length of the new tracks in mm."""

    tracks: int
    vias: int
    length: float
    removed: int
    locked: int
    items: tuple[Any, ...] = ()


@dataclass(frozen=True)
class ErrorPicture:
    """A picture of the copy of the board, with the new copper and some of the errors."""

    png: bytes
    region: Region
    layer: str
    errors: int


@dataclass(frozen=True)
class Trial:
    """The result of a change on a copy of the board."""

    applied: Any
    before: CheckResult
    after: CheckResult
    old_ratsnest: Ratsnest
    new_ratsnest: Ratsnest
    made: list[Violation]
    picture: ErrorPicture | None = None

    @property
    def errors(self) -> list[Violation]:
        return _errors(self.made)


def try_change(project: Project, opened: OpenDocument, apply: Callable[[Any], Any]) -> Trial:
    """Make a change on a copy of the board, and compare the DRC before and after it.

    "apply" makes the change on a board and fills the zones. Its result has "items": the new tracks
    and vias for the picture of the errors.

    The zones get a new fill also before the change. Thus an old fill gives no difference.

    Raises:
        InputError: A net, a pad, a layer or a point of the change is not correct.
        KicadError: KiCad refuses a request.
    """
    with copy_of(project, opened) as board:
        fill_zones(board)
        before = check_board(board)
        old_ratsnest = read_ratsnest(board, before)
        applied = apply(board)
        after = check_board(board)
        made = new_violations(before, after, zones=True)
        errors = _errors(made)
        picture = _draw_errors(board, opened.kicad, applied.items, errors) if errors else None
        new_ratsnest = read_ratsnest(board, after)
        return Trial(applied, before, after, old_ratsnest, new_ratsnest, made, picture)


def _errors(violations: list[Violation]) -> list[Violation]:
    return [violation for violation in violations if violation.severity == "error"]


def _draw_errors(
    board: Any, kicad: Any, items: tuple[Any, ...], errors: list[Violation]
) -> ErrorPicture:
    """Draw the new copper and the errors near the first error, on the layer of the track that is
    the nearest to it, with the grid and the names. "kicad" gives the lines of the texts."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    region, shown = region_around([violation.position for violation in errors])
    tracks = [
        (item.layer, (_mm(item.start), _mm(item.end), item.width / NM))
        for item in items
        if hasattr(item, "start")
    ]
    layer = min(tracks, key=lambda t: distance(shown[0], *t[1][:2]))[0] if tracks else None
    if layer is None or layer in (BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu):
        layers = default_layers(board, BACK if layer == BoardLayer.BL_B_Cu else FRONT)
    else:
        layers = [board.get_layer_name(layer), board.get_layer_name(BoardLayer.BL_Edge_Cuts)]
    marks = Marks(
        tracks=[line for other, line in tracks if other == layer],
        vias=[(_mm(i.position), i.diameter / NM) for i in items if not hasattr(i, "start")],
        errors=shown,
    )
    labels = read_labels(board, kicad, layers, region)
    png = draw_board(board, layers, region, marks=marks, labels=labels)
    return ErrorPicture(png, region, layers[0], len(shown))


def _mm(place: Any) -> Point:
    return place.x / NM, place.y / NM


def distance(point: Point, start: Point, end: Point) -> float:
    """The distance of a point from a straight line between two points."""
    (x, y), (x1, y1), (x2, y2) = point, start, end
    square = (x2 - x1) ** 2 + (y2 - y1) ** 2
    part = ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / square if square else 0
    part = min(1, max(0, part))
    return math.hypot(x - x1 - part * (x2 - x1), y - y1 - part * (y2 - y1))


def apply_change(board: Any, change: Change) -> Applied:
    """Remove and add the copper in one commit, then fill the zones (KiCad makes this a step of
    its own in the undo list)."""
    found = _items_to_remove(board, change.removals)
    removed = [item for item in found if not item.locked]
    new = _new_items(board, change.routes)
    if not removed and not new:
        raise InputError("There is no copper to remove, or all of it is locked. Nothing changed.")
    with commit(board, "Route tracks"):
        if removed:
            board.remove_items(removed)
        made = board.create_items(new) if new else []
        if len(made) != len(new):
            raise KicadError("KiCad did not make all tracks. Nothing changed.")
    fill_zones(board)
    tracks = [item for item in new if hasattr(item, "start")]
    return Applied(
        tracks=len(tracks),
        vias=len(new) - len(tracks),
        length=sum(track.length() for track in tracks) / NM,
        removed=len(removed),
        locked=len(found) - len(removed),
        items=tuple(made),
    )


def fill_zones(board: Any) -> None:
    """Fill all zones, as the key B of the board editor."""
    from kipy.proto.board.board_types_pb2 import ZoneType

    if any(zone.type == ZoneType.ZT_COPPER for zone in board.get_zones()):
        board.refill_zones(max_poll_seconds=FILL_SECONDS, poll_interval_seconds=0.1)


def _items_to_remove(board: Any, removals: tuple[Removal, ...]) -> list[Any]:
    if not removals:
        return []
    nets, layers = _nets(board), _copper_layers(board)
    copper = [*board.get_tracks(), *board.get_vias()]
    items = {}
    for removal in removals:
        name = _net(nets, removal.net).name
        if removal.layer and removal.layer not in layers:
            raise InputError(
                f"The board has no copper layer {removal.layer!r}. It has {', '.join(layers)}. "
                "Nothing changed."
            )
        found = []
        for item in copper:
            is_track = hasattr(item, "start")
            ends = (item.start, item.end) if is_track else (item.position,)
            if (
                item.net.name == name
                and all(_inside(removal.region, end) for end in ends)
                and (not removal.layer or (is_track and item.layer == layers[removal.layer]))
                and (removal.at is None or _is_at(board, item, removal.at))
            ):
                found.append(item)
        if removal.at is not None:
            found = _nearest(found, removal.at)
            if len(found) != 1:
                raise InputError(_not_one(board, removal, found))
        items.update({item.id.value: item for item in found})
    return list(items.values())


def _is_at(board: Any, item: Any, point: Point) -> bool:
    from kipy.geometry import Vector2

    if hasattr(item, "mid"):  # An arc.
        return board.hit_test(item, Vector2.from_xy(to_nm(point[0]), to_nm(point[1])))
    if hasattr(item, "start"):
        return distance(point, _mm(item.start), _mm(item.end)) <= item.width / 2 / NM
    return math.dist(point, _mm(item.position)) <= item.diameter / 2 / NM


def _nearest(found: list[Any], point: Point) -> list[Any]:
    """The item with its middle at the point, else all items. Tracks end in the middle of a via."""
    if len(found) < 2:
        return found
    middle = [item for item in found if math.dist(_middle(item), point) < 0.002]
    return middle if len(middle) == 1 else found


def _middle(item: Any) -> Point:
    if hasattr(item, "mid"):
        return _mm(item.mid)
    if hasattr(item, "start"):
        (x1, y1), (x2, y2) = _mm(item.start), _mm(item.end)
        return (x1 + x2) / 2, (y1 + y2) / 2
    return _mm(item.position)


def _not_one(board: Any, removal: Removal, found: list[Any]) -> str:
    place = f"[{removal.at[0]:g}, {removal.at[1]:g}]"
    if not found:
        return (
            f"{removal.net} has no track and no via at {place}"
            f"{' on ' + removal.layer if removal.layer else ''} (list_copper). Nothing changed."
        )
    names = []
    for item in found:
        if hasattr(item, "start"):
            (x1, y1), (x2, y2) = _mm(item.start), _mm(item.end)
            layer = board.get_layer_name(item.layer)
            names.append(f"a track on {layer} from {x1:g}, {y1:g} to {x2:g}, {y2:g}")
        else:
            names.append("a via")
    return (
        f"More than one item of {removal.net} is at {place}: {'; '.join(names)}. Give a point that "
        "only one of them has, its middle, or the layer. Nothing changed."
    )


def _copper_layers(board: Any) -> dict[str, Any]:
    from kipy.util.board_layer import is_copper_layer

    return {
        board.get_layer_name(layer): layer
        for layer in board.get_enabled_layers()
        if is_copper_layer(layer)
    }


def _inside(region: Region | None, place: Any) -> bool:
    if region is None:
        return True
    x, y = place.x / NM - region.left, place.y / NM - region.top
    return 0 <= x <= region.width and 0 <= y <= region.height


def _nets(board: Any) -> dict[str, Any]:
    return {shown_name(net.name): net for net in board.get_nets() if net.name}


def _net(nets: dict[str, Any], name: str) -> Any:
    if name not in nets:
        raise InputError(f"The board has no net {name!r} (list_board_nets). Nothing changed.")
    return nets[name]


def _new_items(board: Any, routes: tuple[Route, ...]) -> list[Any]:
    """The tracks and the vias of the routes, as items of kicad-python."""
    if not routes:
        return []
    nets, layers = _nets(board), _copper_layers(board)
    pads: dict[str, list[Any]] = {}
    references = {f.id.value: f.reference_field.text.value for f in board.get_footprints()}
    for pad in board.get_pads():
        parent = references.get(pad.parent.value, "") if pad.parent else ""
        pads.setdefault(f"{parent}.{pad.number}", []).append(pad)
    used = {route.net: _net(nets, route.net) for route in routes}
    classes = board.get_netclass_for_nets(list(used.values()))
    items = []
    for route in routes:
        net = used[route.net]
        items += _path(route, net, classes[net.name], layers, pads)
    return items


def _path(
    route: Route, net: Any, net_class: Any, layers: dict[str, Any], pads: dict[str, list[Any]]
) -> list[Any]:
    from kipy.board_types import Track, Via

    def size(value: float | None, default: int | None, name: str) -> int:
        if value is None and not default:
            raise InputError(f"The net class of {route.net} has no {name}: give the {name}.")
        if value is not None and value <= 0:
            raise InputError(f"The {name} of {route.net} must be more than 0. Nothing changed.")
        return default if value is None else to_nm(value)

    def layer_of(name: str) -> Any:
        if name not in layers:
            raise InputError(
                f"The board has no copper layer {name!r}. Its copper layers: {', '.join(layers)}. "
                "Nothing changed."
            )
        return layers[name]

    items: list[Any] = []
    layer_name, last = route.layer, None
    layer_of(layer_name)
    for point in route.points:
        if isinstance(point, str):
            place = _pad_place(point, route.net, layer_name, layers[layer_name], pads)
        else:
            place = _place(point)
        if last is not None and place != last:
            track = Track()
            track.net, track.layer = net, layers[layer_name]
            track.width = size(route.width, net_class.track_width, "width")
            track.start, track.end = last, place
            items.append(track)
        last = place
        if not isinstance(point, str) and len(point) == 3:
            layer_of(point[2])
            if point[2] == layer_name:
                raise InputError(
                    f"The path of {route.net} is on {layer_name} already: a point with a layer "
                    "makes a via to a different layer. Nothing changed."
                )
            layer_name = point[2]
            via = Via()
            via.net, via.position = net, place
            via.diameter = size(route.via_diameter, net_class.via_diameter, "via_diameter")
            via.drill_diameter = size(route.via_drill, net_class.via_drill, "via_drill")
            if via.drill_diameter >= via.diameter:
                raise InputError(f"A via of {route.net} has no copper. Nothing changed.")
            items.append(via)
    if not items:
        raise InputError(f"The path of {route.net} has no length. Nothing changed.")
    if not any(isinstance(item, Track) for item in items):
        for via in items:
            via.is_free = True  # Else KiCad can give the net of its neighbors to a single via.
    return items


def _place(point: tuple) -> Any:
    from kipy.geometry import Vector2

    numbers = point[:2]
    if (
        len(point) not in (2, 3)
        or not all(isinstance(value, int | float) and math.isfinite(value) for value in numbers)
        or (len(point) == 3 and not isinstance(point[2], str))
    ):
        raise InputError(
            f'{list(point)} is not a point: give a pad ("U1.3"), [x, y], or [x, y, layer] for a '
            "via. Nothing changed."
        )
    return Vector2.from_xy(*(to_nm(value) for value in numbers))


def _pad_place(name: str, net: str, layer_name: str, layer: Any, pads: dict[str, list[Any]]) -> Any:
    found = pads.get(name, [])
    if not found:
        raise InputError(f"The board has no pad {name}. Nothing changed.")
    if len(found) > 1:
        places = ", ".join(f"[{p.position.x / NM:g}, {p.position.y / NM:g}]" for p in found)
        raise InputError(
            f"{len(found)} pads have the name {name}: give the place of one of them, {places}. "
            "Nothing changed."
        )
    pad = found[0]
    if (own := shown_name(pad.net.name)) != net:
        raise InputError(f"The pad {name} has the net {own or 'none'}, not {net}. Nothing changed.")
    if layer not in pad.padstack.layers:
        raise InputError(f"The pad {name} has no copper on {layer_name}. Nothing changed.")
    return pad.position
