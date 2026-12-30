"""The texts of a board: the fields of the footprints and the free texts, their places, new texts,
and the removal of texts.

The API gives the place and the angle of a text of a footprint relative to the footprint. The tools
use the place on the board.
"""

import math
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

from ..errors import InputError
from .board_edit import NM, commit, to_nm
from .board_reader import touches
from .layers import LayerNames
from .session import KicadError

ID_LENGTH = 8  # The first characters of the ID of KiCad.
# The width of the lines of a new text for its height, as in the libraries of KiCad. The default of a
# new board is only 0.1: too thin for many manufacturers when the text is small.
THICKNESS = 0.15


@dataclass(frozen=True)
class BoardText:
    """A text on the board. The box is [left, top, right, bottom] in mm.

    The key of a text that the library of a footprint gives is empty: no tool changes it.
    """

    key: str
    owner: str
    text: str
    layer: str
    x: float
    y: float
    rotation: float
    size: float
    thickness: float
    align: str
    box: tuple[float, float, float, float] | None
    visible: bool
    locked: bool

    def touches(self, region: Any) -> bool:
        return self.box is not None and touches(self.box, region)


@dataclass(frozen=True)
class TextStyle:
    """The new state of a text. None: no change, or for a new text the default of the board."""

    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    size: float | None = None
    thickness: float | None = None
    align: str | None = None
    layer: str | None = None
    text: str | None = None
    visible: bool | None = None


@dataclass(frozen=True)
class TextChange:
    changes: dict[str, TextStyle]
    new: tuple[TextStyle, ...] = ()
    removals: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Item:
    """A text of kicad-python with its key, its footprint and its field."""

    key: str
    text: Any
    footprint: Any = None
    field: Any = None


def _items(board: Any) -> list[_Item]:
    from kipy import board_types as types

    footprints = list(board.get_footprints())
    free = [item for item in board.get_text() if isinstance(item, types.BoardText)]
    names = Counter(footprint.reference_field.text.value for footprint in footprints)
    ids = Counter(item.id.value[:ID_LENGTH] for item in free)
    result = []
    for footprint in footprints:
        reference = footprint.reference_field.text.value
        # A logo or a mounting hole often has the same reference as an other one.
        owner = reference if reference and names[reference] == 1 else footprint.id.value
        for item in footprint.texts_and_fields:
            if isinstance(item, types.Field):
                result.append(_Item(f"{owner}.{item.name}", item.text, footprint, item))
            elif isinstance(item, types.BoardText):
                result.append(_Item("", item, footprint))
    for item in free:
        key = item.id.value
        result.append(_Item(key[:ID_LENGTH] if ids[key[:ID_LENGTH]] == 1 else key, item))
    return result


def read_texts(board: Any) -> list[BoardText]:
    """All texts of a board, also the hidden fields. No text boxes, tables and dimensions."""
    items = _items(board)
    if not items:
        return []
    boxes = board.get_item_bounding_box([item.text for item in items])
    names = {layer: board.get_layer_name(layer) for layer in board.get_enabled_layers()}
    return [_read(item, box, names) for item, box in zip(items, boxes, strict=True)]


def _read(item: _Item, box: Any, names: dict[Any, str]) -> BoardText:
    text, attributes = item.text, item.text.attributes
    x, y, angle = text.position.x, text.position.y, attributes.angle
    if item.footprint:
        x, y = _turn(x, y, item.footprint.orientation.degrees)
        x, y = x + item.footprint.position.x, y + item.footprint.position.y
        angle += item.footprint.orientation.degrees
    if attributes.keep_upright:
        angle = 90 - (90 - angle) % 180  # KiCad draws the text between -90 and 90 degrees.
    corners = None
    if box is not None:
        left, top = box.pos.x / NM, box.pos.y / NM
        corners = left, top, left + box.size.x / NM, top + box.size.y / NM
    return BoardText(
        key=item.key,
        owner=item.footprint.reference_field.text.value if item.footprint else "",
        text=text.value,
        layer=names.get(text.layer, ""),
        x=x / NM,
        y=y / NM,
        rotation=round(angle, 6) % 360 if not attributes.keep_upright else round(angle, 6),
        size=attributes.size.y / NM,
        thickness=attributes.stroke_width / NM,
        align=next(
            (name for name, value in _aligns().items() if value == attributes.horizontal_alignment),
            "",
        ),
        box=corners,
        visible=item.field.visible if item.field else True,
        locked=text.locked,
    )


def _turn(x: float, y: float, degrees: float) -> tuple[float, float]:
    """Turn a point counterclockwise. Y increases downwards."""
    sin, cos = math.sin(math.radians(degrees)), math.cos(math.radians(degrees))
    return x * cos + y * sin, y * cos - x * sin


def _aligns() -> dict[str, Any]:
    from kipy.proto.common.types.enums_pb2 import HorizontalAlignment as Horizontal

    return {
        "left": Horizontal.HA_LEFT,
        "center": Horizontal.HA_CENTER,
        "right": Horizontal.HA_RIGHT,
    }


def apply_texts(board: Any, change: TextChange) -> list[str]:
    """Change, add and remove texts in one commit. Return the IDs of the new texts.

    Raises:
        InputError: A text or a layer is not there, a value is not possible, or a text is locked.
    """
    items = {item.key: item for item in _items(board) if item.key}
    layers = LayerNames(board)
    if both := set(change.changes) & set(change.removals):
        raise InputError(
            f"Change or remove {', '.join(sorted(both))}, not the two together. Nothing changed."
        )
    changed = {}
    for key, style in change.changes.items():
        item = _find(items, key)
        _check(item, style)
        _set(item, style, layers)
        # A commit of KiCad 11 must change an item only one time: one footprint, all its fields.
        parent = item.footprint or item.text
        changed[parent.id.value] = parent
    removed = {}
    for key in change.removals:
        item = _find(items, key)
        if item.field:
            raise InputError(
                f"{key} is a field of a footprint: hide it (visible: false). Nothing changed."
            )
        _check(item, TextStyle())
        removed[item.text.id.value] = item.text
    new = [_new_text(board, style, layers) for style in change.new]
    with commit(board, "Change texts"):
        if changed:
            board.update_items(list(changed.values()))
        if removed:
            board.remove_items(list(removed.values()))
        made = board.create_items(new) if new else []
        if len(made) != len(new):
            raise KicadError("KiCad did not make all texts. Nothing changed.")
    return [item.id.value for item in made]


def _find(items: dict[str, _Item], key: str) -> _Item:
    item = items.get(key) or items.get(f"{key}.Reference")
    if not item:
        raise InputError(
            f"The board has no text {key!r}, or two footprints have this reference: take the keys "
            "of list_board_texts. Nothing changed."
        )
    return item


def _check(item: _Item, style: TextStyle) -> None:
    from kipy.util.board_layer import is_copper_layer

    if is_copper_layer(item.text.layer):
        raise InputError(
            f"The text {item.key} is on copper: the user changes it in KiCad. Nothing changed."
        )
    if item.text.locked:
        raise InputError(f"The text {item.key} is locked. Nothing changed. Ask the user first.")
    if item.field and style.text is not None:
        raise InputError(
            f"{item.key} is a field: its text comes from the schematic. Nothing changed."
        )
    if not item.field and style.visible is not None:
        raise InputError(f"{item.key} is a free text: remove it to hide it. Nothing changed.")


def _set(item: _Item, style: TextStyle, layers: dict[str, Any]) -> None:
    """Write a style into a text of kicad-python."""
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    values = (style.x, style.y, style.rotation, style.size, style.thickness)
    if (
        not all(value is None or math.isfinite(value) for value in values)
        or (style.size is not None and style.size <= 0)
        or (style.thickness is not None and style.thickness < 0)
    ):
        raise InputError("A place or a size of a text is not possible. Nothing changed.")
    text, attributes = item.text, item.text.attributes
    turn, origin = 0.0, (0, 0)
    if item.footprint:
        turn = item.footprint.orientation.degrees
        origin = item.footprint.position.x, item.footprint.position.y
    if style.x is not None or style.y is not None:
        x, y = _turn(text.position.x, text.position.y, turn)
        x = x + origin[0] if style.x is None else to_nm(style.x)
        y = y + origin[1] if style.y is None else to_nm(style.y)
        x, y = _turn(x - origin[0], y - origin[1], -turn)
        text.position = Vector2.from_xy(round(x), round(y))
    if style.rotation is not None:
        attributes.angle = (style.rotation - turn) % 360
    if style.size is not None:
        old = attributes.size.y
        ratio = attributes.stroke_width / old if old else THICKNESS
        attributes.size = Vector2.from_xy(to_nm(style.size), to_nm(style.size))
        attributes.stroke_width = round(style.size * ratio * NM)
    if style.thickness is not None:
        attributes.stroke_width = to_nm(style.thickness)
    if style.align is not None:
        attributes.horizontal_alignment = _aligns()[style.align]
    if style.layer is not None:
        text.layer = _layer(style.layer, layers)
        attributes.mirrored = BoardLayer.Name(text.layer).startswith("BL_B_")
    if style.text is not None:
        if not style.text.strip():
            raise InputError("A text is empty. Nothing changed.")
        text.value = style.text
    if style.visible is not None:
        item.field.visible = style.visible


def _layer(name: str, layers: dict[str, Any]) -> Any:
    from kipy.proto.board.board_types_pb2 import BoardLayer
    from kipy.util.board_layer import is_copper_layer

    usable = [
        other
        for other, layer in layers.items()
        if not is_copper_layer(layer) and layer != BoardLayer.BL_Edge_Cuts
    ]
    if name not in layers or layers[name] not in [layers[other] for other in usable]:
        raise InputError(
            f"{name!r} is not a layer for a text. The layers: {', '.join(usable)}. A text on copper "
            "is not possible with this tool. Nothing changed."
        )
    return layers[name]


def _new_text(board: Any, style: TextStyle, layers: dict[str, Any]) -> Any:
    from kipy.board_types import BoardText as KicadText
    from kipy.proto.board.board_pb2 import BoardLayerClass
    from kipy.proto.board.board_types_pb2 import BoardLayer
    from kipy.proto.common.types.enums_pb2 import VerticalAlignment

    if style.x is None or style.y is None or style.text is None or style.layer is None:
        raise InputError("A new text needs text, layer, x and y. Nothing changed.")
    text = KicadText()
    kinds = {
        BoardLayer.BL_F_SilkS: BoardLayerClass.BLC_SILKSCREEN,
        BoardLayer.BL_B_SilkS: BoardLayerClass.BLC_SILKSCREEN,
        BoardLayer.BL_F_Fab: BoardLayerClass.BLC_FABRICATION,
        BoardLayer.BL_B_Fab: BoardLayerClass.BLC_FABRICATION,
    }
    kind = kinds.get(_layer(style.layer, layers), BoardLayerClass.BLC_OTHER)
    text.attributes = board.get_graphics_defaults()[kind].text
    text.attributes.vertical_alignment = VerticalAlignment.VA_CENTER
    text.attributes.stroke_width = round(text.attributes.size.y * THICKNESS)
    _set(_Item("", text), replace(style, align=style.align or "center"), layers)
    return text
