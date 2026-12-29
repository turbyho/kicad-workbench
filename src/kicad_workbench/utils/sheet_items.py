"""The items of one sheet of a schematic that connect pins: their places, and what touches what."""

from collections import defaultdict
from typing import Any

from .component_edit import Placed

Point = tuple[int, int]  # In nm, as KiCad has it. Y increases downwards.
Line = tuple[Any, Point, Point]  # A line of kicad-python with its two ends.


class SheetItems:
    """The items of one sheet that can connect pins, with their places."""

    def __init__(self, schematic: Any, sheet: Any, placed: list[Placed]) -> None:
        from kipy.proto.schematic.schematic_types_pb2 import SchematicLineType
        from kipy.schematic_types import DirectiveLabel

        # Each wire and each line of a bus with its two ends.
        self.wires, self.buses = (
            [
                (line, point_of(line.start), point_of(line.end))
                for line in schematic.get_lines(sheet_path=sheet)
                if line.proto.type == kind
            ]
            for kind in (SchematicLineType.SLT_WIRE, SchematicLineType.SLT_BUS)
        )
        labels = schematic.get_labels(sheet_path=sheet)
        self.labels = [
            (item, point_of(item.position))
            for item in labels
            if not isinstance(item, DirectiveLabel)
        ]
        self.flags = {point_of(i.position): i for i in schematic.get_no_connects(sheet_path=sheet)}
        # The other things that a wire can touch, by their place.
        self.others = defaultdict(list)
        for item in labels:
            if isinstance(item, DirectiveLabel):
                self.others[point_of(item.position)].append("a directive label")
        for symbol in schematic.get_sheet_symbols(sheet_path=sheet):
            for pin in symbol.pins:
                self.others[point_of(pin.position)].append(f"the sheet pin {pin.text.value}")
        # The two ends of each bus entry.
        self.entries = []
        for entry in schematic.get_bus_entries(sheet_path=sheet):
            (x, y), size = point_of(entry.position), entry.proto.size
            self.entries.append(((x, y), (x + size.x_nm, y + size.y_nm)))
        for item in placed:
            if path_of(item.sheet) == path_of(sheet):
                for pin in pins_of(item.symbol):
                    place = point_of(item.symbol.pin_position(pin))
                    self.others[place].append(f"{item.symbol.reference}.{pin.number}")


def pins_of(symbol: Any) -> list[Any]:
    """The pins that a placed symbol shows.

    Its definition has the pins of all units and of the two body styles.
    """
    from kipy.schematic_types import SchematicPin

    unit, style = symbol.proto.unit.unit or 1, symbol.proto.body_style.style or 1
    return [
        child.item
        for child in symbol.definition.items
        if isinstance(child.item, SchematicPin)
        and child.proto.unit.unit in (0, unit)
        and child.proto.body_style.style in (0, style)
    ]


def outside_of(symbol: Any, pin: Any) -> Point:
    """The direction from the symbol to the outside at a pin, on the sheet."""
    from kipy.geometry import Vector2
    from kipy.proto.schematic.schematic_types_pb2 import SchematicPinOrientation as Side

    # The orientation of a pin is the direction from its end to the symbol.
    x, y = {
        Side.SPO_RIGHT: (-1, 0),
        Side.SPO_LEFT: (1, 0),
        Side.SPO_UP: (0, 1),
        Side.SPO_DOWN: (0, -1),
    }[pin.proto.orientation]
    return point_of(symbol.transform.apply(Vector2.from_xy(x, y)))


def connected(place: Point, lines: list[Line]) -> list[Line]:
    """The lines that touch a place, with all lines that touch them. A line that only crosses an
    other one does not touch it."""
    found, rest = [], lines
    new = [line for line in rest if is_on(place, *line[1:])]
    while new:
        found += new
        ids = {id(line) for line in new}
        rest = [line for line in rest if id(line) not in ids]
        new = [line for line in rest if any(touch(line[1:], other[1:]) for other in new)]
    return found


def path_of(sheet: Any) -> tuple[str, ...]:
    return tuple(part.value for part in sheet.path.proto.path)


def point_of(vector: Any) -> Point:
    return vector.x, vector.y


def touch(one: tuple[Point, Point], two: tuple[Point, Point]) -> bool:
    return any(is_on(end, *two) for end in one) or any(is_on(end, *one) for end in two)


def is_on(place: Point, start: Point, end: Point) -> bool:
    """True when a place is on a straight wire."""
    (x, y), (x1, y1), (x2, y2) = place, start, end
    return (
        (x2 - x1) * (y - y1) == (y2 - y1) * (x - x1)
        and min(x1, x2) <= x <= max(x1, x2)
        and min(y1, y2) <= y <= max(y1, y2)
    )
