"""The move of blocks of a sheet: all items in a region go to a new place, with their connections.

KiCad moves only the body of a symbol, a label or a sheet when its position changes: the texts have
their own positions on the sheet. Thus the move changes each position of an item.
"""

import itertools
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .schematic_reader import Netlist, natural_key
from .schematic_texts import FRAME, read_notes
from .sheet_change import change_sheet, check_one_use, items_of, net_names, update_items
from .sheet_items import Point, pins_of, point_of
from .sheet_page import Page, page_of
from .symbol_placement import GRID, NM, Box, shown

# The vectors of an item that are not a position on the sheet.
_NO_PLACE = {"size", "transform_origin_offset"}
SHOWN = 10  # The items that a refusal names.


@dataclass(frozen=True)
class BlockMove:
    """A block to move. The block is a frame, or a region [left, top, width, height] in mm."""

    dx: float
    dy: float
    frame: str = ""
    region: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class MovedBlock:
    """The old and the new place of a block, and the number of its items of each kind."""

    old: Box
    new: Box
    counts: dict[str, int]


@dataclass(frozen=True)
class Part:
    """An item with its name for a message.

    The points tell if the item is in a region. The boxes are the area that it takes: one for each
    line of a frame, thus the inside of a frame is free.
    """

    item: Any
    kind: str
    name: str
    points: tuple[Point, ...]
    boxes: tuple[Box, ...]


def move_blocks(kicad: Any, schematic: Any, sheet: Any, moves: list[BlockMove]) -> list[MovedBlock]:
    """Move blocks of a sheet, as one step of Ctrl+Z.

    Raises:
        InputError: An item goes over the edge of a block, a new place is not free, or the nets would
            change. Nothing changed.
        KicadError: KiCad refuses a request.
    """
    check_one_use(schematic, sheet)
    read = read_notes(kicad, schematic, sheet)
    notes = {note.key: note for note in read}
    parts = _parts(schematic, sheet, read)
    blocks = [(_region(move, notes), _step(move)) for move in moves]
    page = page_of(schematic, sheet)
    taken: dict[int, str] = {}
    moved, result = [], []
    for region, step in blocks:
        inside = _inside(region, parts)
        for part in inside:
            if id(part) in taken:
                raise InputError(f"{part.name} is in two of the blocks. Nothing changed.")
            taken[id(part)] = part.name
        moved.append((inside, step))
        new = _shift_box(region, step)
        _check_page(new, step, page)
        result.append(MovedBlock(region, new, dict(Counter(part.kind for part in inside))))
    _check_new_places(result, [part for part in parts if id(part) not in taken])
    items = []
    for inside, step in moved:
        for part in inside:
            for vector in _positions(part.item.proto):
                vector.x_nm += step[0]
                vector.y_nm += step[1]
            items.append(part.item)

    def check(before: Netlist, after: Netlist) -> str:
        old, now = net_names(before), net_names(after)
        pins = [pin for pin in old.keys() | now.keys() if old.get(pin) != now.get(pin)]
        changed = sorted((f"{reference}.{number}" for reference, number in pins), key=natural_key)
        return f"The move changes the nets of {_some(changed)}." if changed else ""

    change_sheet(schematic, sheet, {"Move blocks": lambda e: update_items(e, items)}, check)
    return result


def parts_of(kicad: Any, schematic: Any, sheet: Any) -> list[Part]:
    """All items of a sheet, with the area that each one takes."""
    return _parts(schematic, sheet, read_notes(kicad, schematic, sheet))


def _parts(schematic: Any, sheet: Any, notes: list[Any]) -> list[Part]:
    text_boxes = {note.id: _in_nm(note.box) for note in notes if note.box}
    return [_part(item, text_boxes) for item in items_of(schematic, sheet)]


def _region(move: BlockMove, notes: dict[str, Any]) -> Box:
    if bool(move.frame) == (move.region is not None):
        raise InputError("A block is a frame or a region: give one of the two. Nothing changed.")
    if move.region is not None:
        left, top, width, height = move.region
        if width <= 0 or height <= 0:
            raise InputError("The width and the height of a region are positive. Nothing changed.")
        return _in_nm((left, top, left + width, top + height))
    note = notes.get(move.frame)
    if note is None or note.kind != FRAME:
        raise InputError(
            f"The sheet has no frame {move.frame!r} (list_schematic_texts). Nothing changed."
        )
    return _in_nm(note.box)


def _step(move: BlockMove) -> Point:
    step = round(move.dx * NM), round(move.dy * NM)
    if step == (0, 0):
        raise InputError("A move has a dx or a dy. Nothing changed.")
    if step[0] % GRID or step[1] % GRID:
        raise InputError(
            f"The move {move.dx}, {move.dy} is not on the grid of 1.27 mm: the pins would leave "
            "the grid. Nothing changed."
        )
    return step


def _check_page(new: Box, step: Point, page: Page) -> None:
    """Refuse a move over an edge of the page. A block that is outside can come back."""
    left, top, right, bottom = new
    over = {
        "left": left < 0 and step[0] < 0,
        "top": top < 0 and step[1] < 0,
        "right": right > page.width * NM and step[0] > 0,
        "bottom": bottom > page.height * NM and step[1] > 0,
    }
    if edges := [edge for edge, is_over in over.items() if is_over]:
        raise InputError(
            f"The new place {_text(new)} is over the {' and the '.join(edges)} edge of the page "
            f"({page.name}, {page.width:g} x {page.height:g} mm). Nothing changed."
        )


def _in_nm(box: tuple[float, float, float, float]) -> Box:
    left, top, right, bottom = (round(value * NM) for value in box)
    return left, top, right, bottom


def _shift_box(box: Box, step: Point) -> Box:
    return box[0] + step[0], box[1] + step[1], box[2] + step[0], box[3] + step[1]


def _inside(region: Box, parts: list[Part]) -> list[Part]:
    """The items in a region.

    Raises:
        InputError: An item goes over the edge of the region, the user locked one, or there is none.
    """
    left, top, right, bottom = region
    inside, over = [], []
    for part in parts:
        count = sum(left <= x <= right and top <= y <= bottom for x, y in part.points)
        if count == len(part.points):
            inside.append(part)
        elif count:
            over.append(part.name)
    if over:
        raise InputError(
            f"These items go over the edge of the block {_text(region)}: {_some(over)}. Give a "
            "larger region, or put labels between the blocks in place of the wires. Nothing changed."
        )
    if locked := [part.name for part in inside if getattr(part.item, "locked", False)]:
        raise InputError(f"The user locked {_some(locked)}. Nothing changed.")
    if not inside:
        raise InputError(f"The block {_text(region)} has no items. Nothing changed.")
    return inside


def _check_new_places(blocks: list[MovedBlock], others: list[Part]) -> None:
    """Refuse a new place that is not free.

    Raises:
        InputError: An item that stays, or an other block, is at the new place.
    """
    for number, block in enumerate(blocks):
        for other in blocks[:number]:
            if _overlap(block.new, other.new):
                raise InputError(
                    f"Two blocks would be over each other: {_text(other.new)} and "
                    f"{_text(block.new)}. Nothing changed."
                )
        # An item that is in the old place too (a wire that goes through) is not a new problem.
        found = [
            part.name
            for part in others
            if any(_overlap(block.new, box) and not _overlap(block.old, box) for box in part.boxes)
        ]
        if found:
            raise InputError(
                f"The new place {_text(block.new)} is not free: {_some(found)}. Move these items in "
                "the same call, or select an other place. Nothing changed."
            )


def _overlap(area: Box, box: Box) -> bool:
    """True when a box, a line or a point is in an area. The edge of the area does not count."""
    return area[0] < box[2] and box[0] < area[2] and area[1] < box[3] and box[1] < area[3]


def _positions(message: Any) -> Iterator[Any]:
    """All positions on the sheet in the message of an item, also the ones of its texts."""
    for field, value in message.ListFields():
        if field.message_type is None or field.name in _NO_PLACE:
            continue
        # The definition of a symbol has positions relative to the symbol.
        if field.name == "definition":
            continue
        for part in [value] if hasattr(value, "ListFields") else value:
            if field.message_type.name == "Vector2":
                yield part
            else:
                yield from _positions(part)


def _part(item: Any, text_boxes: dict[str, Box]) -> Part:
    from kipy import schematic_types as types
    from kipy.proto.schematic.schematic_types_pb2 import SchematicLineType

    if isinstance(item, types.SchematicSymbolInstance):
        pins = [point_of(item.pin_position(pin)) for pin in pins_of(item)]
        return _made(item, "symbol", item.reference, [point_of(item.position), *pins])
    if isinstance(item, types.SchematicLine):
        ends = [point_of(item.start), point_of(item.end)]
        kind = {SchematicLineType.SLT_WIRE: "wire", SchematicLineType.SLT_BUS: "bus line"}
        name = kind.get(item.proto.type, "graphic line")
        return _made(item, name, f"{name} {shown(ends[0])} to {shown(ends[1])}", ends)
    if isinstance(item, types.BusEntry):
        (x, y), size = point_of(item.position), item.proto.size
        ends = [(x, y), (x + size.x_nm, y + size.y_nm)]
        return _made(item, "bus entry", f"bus entry {shown(ends[0])}", ends)
    if isinstance(item, types.SheetSymbol):
        (x, y), size = point_of(item.position), item.proto.size
        corners = [(x, y), (x + size.x_nm, y + size.y_nm)]
        return _made(item, "sheet", f"sheet {item.name_field.text.value}", corners)
    if isinstance(item, types.SchematicText):
        place = point_of(item.position)
        box = text_boxes.get(item.id.value, (*place, *place))
        return Part(item, "text", f"text {item.value[:30]!r}", (place,), (box,))
    if isinstance(item, types.BaseLabel):
        return _made(item, "label", f"label {item.text.value}", [point_of(item.position)])
    kinds = {
        types.Junction: "dot",
        types.NoConnectMarker: "no-connect flag",
        types.SchematicImage: "image",
        types.SchematicTextBox: "text box",
        types.SchematicTable: "table",
    }
    for kind, name in kinds.items():
        if isinstance(item, kind):
            places = [(place.x_nm, place.y_nm) for place in _positions(item.proto)]
            return _made(item, name, f"{name} {shown(places[0])}", places)
    return _shape(item)


def _made(item: Any, kind: str, name: str, points: list[Point]) -> Part:
    """An item that takes the box of its points."""
    xs, ys = zip(*points, strict=True)
    return Part(item, kind, name, tuple(points), ((min(xs), min(ys), max(xs), max(ys)),))


def _shape(item: Any) -> Part:
    """A graphic shape or a rule area. A frame and a polygon take only their lines."""
    shape = item.proto.shape
    kind = shape.WhichOneof("geometry")
    places = [(place.x_nm, place.y_nm) for place in _positions(shape)]
    if kind == "circle":
        (x, y), (x1, y1) = places
        radius = round(math.hypot(x1 - x, y1 - y))
        corners = [(x - radius, y - radius), (x + radius, y + radius)]
        return _made(item, "circle", f"circle {shown((x, y))}", corners)
    if kind == "rectangle":
        (x1, y1), (x2, y2) = places
        places = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
    if kind not in ("rectangle", "polygon"):
        return _made(item, kind, f"{kind} {shown(places[0])}", places)
    name = FRAME if kind == "rectangle" else kind
    lines = tuple(
        (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
        for (x1, y1), (x2, y2) in itertools.pairwise(places)
    )
    return Part(item, name, f"{name} {shown(places[0])}", tuple(places), lines)


def _some(names: list[str]) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(names[:SHOWN]) + more


def _text(box: Box) -> str:
    left, top, right, bottom = box
    return f"[{shown((left, top))} to {shown((right, bottom))}]"
