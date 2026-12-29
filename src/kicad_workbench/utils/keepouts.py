"""The rule areas of a board that forbid items (keepout areas): their data, new areas, and the
removal of areas."""

from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import commit
from .board_reader import number
from .routing import fill_zones
from .session import KicadError
from .zones import ZonesDone, box_of, short_keys, zone_outline, zones_to_remove

# The names of the items for the user, and the fields of the API.
ITEMS = {
    "tracks": "keepout_tracks",
    "vias": "keepout_vias",
    "pads": "keepout_pads",
    "zones": "keepout_copper",
    "footprints": "keepout_footprints",
}


@dataclass(frozen=True)
class NewKeepout:
    """An area in mm. No layers: all copper layers. The defaults are the ones of the editor."""

    outline: tuple[tuple[float, float], ...]
    layers: tuple[str, ...] = ()
    forbid: tuple[str, ...] = ("tracks", "vias", "zones")
    name: str = ""


@dataclass(frozen=True)
class KeepoutChange:
    areas: tuple[NewKeepout, ...] = ()
    removals: tuple[str, ...] = ()


@dataclass(frozen=True)
class Keepout:
    key: str
    name: str
    forbid: tuple[str, ...]
    layers: tuple[str, ...]
    box: tuple[float, float, float, float]
    places: bool  # The area places the footprints of a sheet or of a group.
    locked: bool


def rule_areas(board: Any) -> list[Any]:
    from kipy.proto.board.board_types_pb2 import ZoneType

    return [zone for zone in board.get_zones() if zone.type == ZoneType.ZT_RULE_AREA]


def read_keepouts(board: Any) -> list[Keepout]:
    """The rule areas of the board. No areas of a footprint."""
    areas = rule_areas(board)
    return [
        Keepout(
            key=key,
            name=area.name,
            forbid=tuple(name for name, field in ITEMS.items() if getattr(_settings(area), field)),
            layers=tuple(board.get_layer_name(layer) for layer in area.layers),
            box=box_of(area),
            places=_settings(area).placement_enabled,
            locked=area.locked,
        )
        for key, area in zip(short_keys(areas), areas, strict=True)
    ]


def apply_keepouts(board: Any, change: KeepoutChange) -> ZonesDone:
    """Remove and add areas in one commit, then fill all zones (a step of its own in the undo
    list)."""
    old = zones_to_remove(rule_areas(board), change.removals, "keepout area")
    new = [_new_area(board, area) for area in change.areas]
    with commit(board, "Change keepout areas"):
        if old:
            board.remove_items(old)
        if new and len(board.create_items(new)) != len(new):
            raise KicadError("KiCad did not make all keepout areas. Nothing changed.")
    fill_zones(board)
    return ZonesDone(len(new), len(old))


def _settings(area: Any) -> Any:
    return area.proto.rule_area_settings


def _new_area(board: Any, new: NewKeepout) -> Any:
    from kipy.board_types import Zone
    from kipy.proto.board.board_types_pb2 import ZoneType
    from kipy.util.board_layer import is_copper_layer

    layers = {
        board.get_layer_name(layer): layer
        for layer in board.get_enabled_layers()
        if is_copper_layer(layer)
    }
    if missing := [name for name in new.layers if name not in layers]:
        raise InputError(
            f"The board has no copper layer {', '.join(missing)}. Its copper layers: "
            f"{', '.join(layers)}. Nothing changed."
        )
    if not new.forbid or any(name not in ITEMS for name in new.forbid):
        raise InputError(
            f'"forbid" of a keepout area has one or more of: {", ".join(ITEMS)}. Nothing changed.'
        )
    area = Zone()
    area.type = ZoneType.ZT_RULE_AREA
    area.name = new.name
    area.layers = [layers[name] for name in new.layers or layers]
    area.outline = zone_outline(new.outline)
    left, top, right, bottom = box_of(area)
    if left == right or top == bottom:
        raise InputError(
            f"The outline of the keepout area at {number(left)}, {number(top)} has no area. "
            "Nothing changed."
        )
    for name in new.forbid:
        setattr(_settings(area), ITEMS[name], True)
    return area
