"""New wires, labels and no-connect flags on a sheet.

The places are pins ("U1.14") or coordinates. A wire connects only what the caller names: when it
would touch an other pin, label or wire on its way, the tool refuses it before the change. After the
change, the netlist of KiCad must have the connections of the wires, and all old connections.
"""

from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .component_edit import Placed, check_one_component, placed_symbols
from .library_reader import pad_numbers
from .schematic_reader import Net, Netlist
from .sheet_change import (
    PinKey,
    change_sheet,
    check_one_use,
    joined_nets,
    lost_connections,
    net_names,
    on_sheet,
)
from .sheet_items import (
    Point,
    SheetItems,
    connected,
    is_on,
    outside_of,
    pins_of,
    point_of,
    touch,
)
from .sheet_page import page_of
from .symbol_placement import GRID, NM, shown, side_of

Place = str | list[float]  # "U1.14", or [x, y] in mm.
Ends = tuple[Point, Point]


@dataclass(frozen=True)
class NewLabel:
    """A label to draw. No side: away from the pin or from the wire."""

    text: str
    at: Place
    kind: str = "global"
    shape: str = "passive"
    side: str = ""


@dataclass(frozen=True)
class SheetPin:
    """A pin of a symbol on the sheet."""

    keys: tuple[PinKey, ...]  # The pins of the netlist. A pin for more than one pad has more.
    place: Point
    side: str
    power: str  # The name of the net that a power symbol gives, or an empty text.


@dataclass(frozen=True)
class Drawn:
    """What the tool drew, and the nets of the pins that it connected."""

    wires: int
    junctions: int
    labels: int
    flags: int
    nets: list[Net]


def draw_connections(
    schematic: Any,
    sheet: Any,
    wires: list[list[Place]],
    labels: list[NewLabel],
    no_connects: list[str],
) -> Drawn:
    """Draw wires, labels and no-connect flags, as one step of Ctrl+Z.

    Raises:
        InputError: A place is not there, an item would touch an other item on its way, or the
            nets of KiCad are not as the wires make them. The schematic has its old state.
        KicadError: KiCad refuses a request.
    """
    check_one_use(schematic, sheet)
    placed = placed_symbols(schematic)
    drawing = _Drawing(schematic, sheet, placed)
    for wire in wires:
        drawing.add_wire(wire)
    for label in labels:
        drawing.add_label(label)
    for name in no_connects:
        drawing.add_flag(name)
    drawing.check_names()
    junctions = drawing.junctions()

    def check(before: Netlist, after: Netlist) -> str:
        if lost := lost_connections(before, after):
            return f"The change breaks connections of {', '.join(lost[:10])}."
        if joined := joined_nets(before, after):
            nets = "; ".join(" and ".join(names) for names in joined)
            return f"The change connects nets that have different names: {nets}."
        nets = net_names(after)
        for names, keys in drawing.expected:
            if len({nets[key] for key in keys if key in nets}) > 1:
                return f"KiCad does not connect all pins of the wire {names}."
        return ""

    _, after = change_sheet(
        schematic,
        sheet,
        {"Connect pins": lambda editor: editor.create_items([*drawing.new, *junctions])},
        check,
    )
    names = net_names(after)
    changed = {names[key] for key in drawing.touched if key in names}
    texts = {label.text for label in labels}
    return Drawn(
        wires=len(wires),
        junctions=len(junctions),
        labels=len(labels),
        flags=len(no_connects),
        nets=[n for n in after.nets if n.name in changed or n.name.rsplit("/", 1)[-1] in texts],
    )


class _Drawing:
    """The new items, with the items of the sheet that they can touch."""

    def __init__(self, schematic: Any, sheet: Any, placed: list[Placed]) -> None:
        self.items = SheetItems(schematic, sheet, placed)
        self.symbols = on_sheet(placed, sheet)
        self.page = page_of(schematic, sheet)
        self.pins = sheet_pins(self.symbols)
        self.dots = {point_of(i.position) for i in schematic.get_junctions(sheet_path=sheet)}
        self.names = [(place, item.text.value) for item, place in self.items.labels]
        self.names += [(pin.place, pin.power) for pin in self.pins.values() if pin.power]
        self.new: list[Any] = []
        self.corners: set[Point] = set()  # The ends and the corners of the new wires.
        self.starts: list[Point] = []  # One place of each new wire and label.
        self.touched: set[PinKey] = set()
        self.expected: list[tuple[str, set[PinKey]]] = []

    def add_wire(self, places: list[Place]) -> None:
        """Add a wire through the places, with straight parts."""
        if len(places) < 2:
            raise InputError("A wire needs two or more places. Nothing changed.")
        name = " to ".join(_text(place) for place in places)
        pins = [self.pin(place) if isinstance(place, str) else None for place in places]
        points = [
            pin.place if pin else self.point(place) for pin, place in zip(pins, places, strict=True)
        ]
        ends = {points[0], points[-1]}
        named = {pin.place for pin in pins if pin}
        lines = list(zip(points, points[1:], strict=False))
        for place, line in zip(places[1:], lines, strict=True):
            (x1, y1), (x2, y2) = line
            if line[0] == line[1] or (x1 != x2 and y1 != y2):
                raise InputError(
                    f"The wire {name} is not horizontal or vertical before {_text(place)}: from "
                    f"{shown(line[0])} to {shown(line[1])}. Add a corner. Nothing changed."
                )
            self.check_line(name, line, ends, named)
        for place in points[1:-1]:
            if place not in named and any(is_on(place, *i[1:]) for i in self.items.wires):
                raise InputError(
                    f"The wire {name} has its corner {shown(place)} on an other wire: this "
                    "connects them. Go around, or end the wire there. Nothing changed."
                )
        for line in lines:
            item = line_between(*line)
            self.new.append(item)
            self.items.wires.append((item, *line))
        self.corners |= set(points)
        self.starts.append(points[0])
        keys = {key for pin in pins if pin for key in pin.keys}
        self.touched |= keys | self.pins_at(points[0]) | self.pins_at(points[-1])
        self.expected.append((name, keys))

    def check_line(self, name: str, line: Ends, ends: set[Point], named: set[Point]) -> None:
        """Refuse a straight part of a wire that connects a thing that the caller did not name."""

        def refuse(what: str, place: Point, advice: str) -> None:
            raise InputError(
                f"The wire {name} would touch {what} at {shown(place)}. {advice} Nothing changed."
            )

        for place, names in self.items.others.items():
            if is_on(place, *line) and place not in named:
                if place in ends and not self.pins_at(place):
                    continue  # A sheet pin or a directive label has only a place.
                refuse(names[0], place, "Give the name of the pin as a place, or go around.")
        for place in self.items.flags:
            if is_on(place, *line):
                refuse("a no-connect flag", place, "Remove the flag first, or go around.")
        for label, place in self.items.labels:
            if is_on(place, *line) and place not in ends | named:
                refuse(f"the label {label.text.value}", place, "End the wire there, or go around.")
        for _, *other in self.items.wires:
            if overlap(line, other):
                refuse("an other wire along a part of its way", line[0], "Start or end at it.")
            for place in other:
                if is_on(place, *line) and place not in ends | named:
                    refuse("the end of an other wire", place, "End the wire there, or go around.")

    def add_label(self, label: NewLabel) -> None:
        """Add a label at a pin or on a wire."""
        pin = self.pin(label.at) if isinstance(label.at, str) else None
        place = pin.place if pin else self.point(label.at)
        wires = [ends for _, *ends in self.items.wires if is_on(place, *ends)]
        if not label.text.strip():
            raise InputError("A label needs a text. Nothing changed.")
        if not pin and self.pins_at(place):
            raise InputError(
                f"At {shown(place)} is a pin. Give the name of the pin as the place of the label "
                f"{label.text}. Nothing changed."
            )
        # A sheet pin has only a place.
        if not pin and not wires and place not in self.items.others:
            raise InputError(
                f"At {shown(place)} is no wire and no pin for the label {label.text}. Nothing "
                "changed."
            )
        if place in self.items.flags or any(at == place for _, at in self.items.labels):
            raise InputError(
                f"At {shown(place)} is a label or a no-connect flag already. Nothing changed."
            )
        side = label.side or (pin.side if pin and not wires else _free_side(place, wires))
        item = _label(label, place, side)
        self.new.append(item)
        self.items.labels.append((item, place))
        self.names.append((place, label.text))
        self.starts.append(place)
        self.touched |= set(pin.keys) if pin else set()

    def add_flag(self, name: str) -> None:
        """Add a no-connect flag at a pin that nothing touches."""
        from kipy.geometry import Vector2
        from kipy.schematic_types import NoConnectMarker

        pin = self.pin(name)
        if (
            pin.place in self.items.flags
            or any(is_on(pin.place, *ends) for _, *ends in self.items.wires)
            or any(place == pin.place for _, place in self.items.labels)
        ):
            raise InputError(
                f"{name} has a wire, a label or a no-connect flag. A flag tells that nothing "
                "connects to the pin. Nothing changed."
            )
        item = NoConnectMarker()
        item.position = Vector2.from_xy(*pin.place)
        self.new.append(item)
        self.items.flags[pin.place] = item

    def check_names(self) -> None:
        """Refuse new items that connect a power net to a net with an other name."""
        power = {pin.power for pin in self.pins.values() if pin.power}
        for start in self.starts:
            lines = [ends for _, *ends in connected(start, self.items.wires)]
            names = {
                name
                for place, name in self.names
                if place == start or any(is_on(place, *ends) for ends in lines)
            }
            if len(names) > 1 and names & power:
                raise InputError(
                    f"The drawing would connect {' and '.join(sorted(names))} at {shown(start)}. "
                    "One of them is a power net. Nothing changed."
                )

    def junctions(self) -> list[Any]:
        """The dots where three or more lines or pins meet at a place of a new wire."""
        from kipy.geometry import Vector2
        from kipy.schematic_types import Junction

        result = []
        for place in sorted(self.corners - self.dots):
            if meeting(place, self.items) > 2:
                item = Junction()
                item.position = Vector2.from_xy(*place)
                result.append(item)
        return result

    def pin(self, name: str) -> SheetPin:
        if name not in self.pins:
            reference = name.rpartition(".")[0]
            pins = [key for key in self.pins if key.rpartition(".")[0] == reference]
            raise InputError(
                f"The sheet has no pin {name!r}. "
                + (f"The pins of {reference}: {', '.join(pins)}. " if pins else "")
                + "A pin is the reference and the number, for example U1.14. Nothing changed."
            )
        reference = name.rpartition(".")[0]
        check_one_component(reference, [i for i in self.symbols if i.reference == reference])
        return self.pins[name]

    def point(self, place: list[float]) -> Point:
        if len(place) != 2:
            raise InputError(f"{place} is not a place: give [x, y] in mm. Nothing changed.")
        point = round(place[0] * NM), round(place[1] * NM)
        if point[0] % GRID or point[1] % GRID:
            raise InputError(
                f"{shown(point)} is not on the grid of 1.27 mm, thus a pin cannot connect there. "
                "Nothing changed."
            )
        if not (0 <= place[0] <= self.page.width and 0 <= place[1] <= self.page.height):
            raise InputError(
                f"{shown(point)} is outside of the page. {self.page.text()}. Nothing changed."
            )
        return point

    def pins_at(self, place: Point) -> set[PinKey]:
        return {key for pin in self.pins.values() if pin.place == place for key in pin.keys}


def sheet_pins(symbols: list[Any]) -> dict[str, SheetPin]:
    """The pins of the symbols of a sheet by their name, for example "U1.14"."""
    from kipy.proto.common.types.base_types_pb2 import ElectricalPinType
    from kipy.proto.schematic.schematic_types_pb2 import SchematicSymbolType as Type

    pins = {}
    for symbol in symbols:
        is_power = symbol.definition.proto.type in (Type.SST_GLOBAL_POWER, Type.SST_LOCAL_POWER)
        for pin in pins_of(symbol):
            numbers = pad_numbers(pin.number)
            # A flag for the ERC (PWR_FLAG) has an output and gives no name.
            names = is_power and pin.proto.electrical_type == ElectricalPinType.EPT_POWER_INPUT
            found = SheetPin(
                keys=tuple((symbol.reference, number) for number in numbers),
                place=point_of(symbol.pin_position(pin)),
                side=side_of(outside_of(symbol, pin)),
                power=symbol.value if names else "",
            )
            pins |= {f"{symbol.reference}.{number}": found for number in {*numbers, pin.number}}
    return pins


def meeting(place: Point, items: SheetItems) -> int:
    """The number of the lines and the pins that meet at a place. A wire that goes through it
    counts as two lines."""
    count = len(items.others.get(place, []))
    for _, *ends in items.wires:
        if place in ends:
            count += 1
        elif is_on(place, *ends):
            count += 2
    return count


def overlap(one: Ends, two: Ends) -> bool:
    """True when two straight wires have more than one place in common."""
    if not touch(one, two):
        return False
    common = {end for end in one if is_on(end, *two)} | {end for end in two if is_on(end, *one)}
    return len(common) > 1


def _free_side(place: Point, wires: list[Ends]) -> str:
    """The side of a label at a wire: away from its end, or to the right on its way."""
    for start, end in wires:
        if place in (start, end):
            x, y = start if place == end else end
            if x == place[0]:
                return "bottom" if y < place[1] else "top"
            return "right" if x < place[0] else "left"
    return "right"


def line_between(start: Point, end: Point) -> Any:
    from kipy.geometry import Vector2
    from kipy.proto.schematic.schematic_types_pb2 import SchematicLineType
    from kipy.schematic_types import SchematicLine

    line = SchematicLine()
    line.type = SchematicLineType.SLT_WIRE
    line.start, line.end = Vector2.from_xy(*start), Vector2.from_xy(*end)
    return line


def label_shape(name: str) -> Any:
    """The shape of a global label, a hierarchical label or a sheet pin."""
    from kipy.proto.schematic.schematic_types_pb2 import SchematicLabelShape as Shape

    return {
        "input": Shape.SLSH_INPUT,
        "output": Shape.SLSH_OUTPUT,
        "bidirectional": Shape.SLSH_BIDI,
        "tri-state": Shape.SLSH_TRISTATE,
        "passive": Shape.SLSH_PASSIVE,
    }[name]


def _label(label: NewLabel, place: Point, side: str) -> Any:
    from kipy.geometry import Vector2
    from kipy.proto.schematic.schematic_types_pb2 import SchematicLabelSpinStyle as Spin
    from kipy.schematic_types import GlobalLabel, HierarchicalLabel, LocalLabel

    kinds = {"global": GlobalLabel, "local": LocalLabel, "hierarchical": HierarchicalLabel}
    item = kinds[label.kind]()
    item.position = Vector2.from_xy(*place)
    item.text.value = label.text
    item.spin_style = {
        "left": Spin.SLSS_LEFT,
        "right": Spin.SLSS_RIGHT,
        "top": Spin.SLSS_UP,
        "bottom": Spin.SLSS_BOTTOM,
    }[side]
    if label.kind != "local":
        item.shape = label_shape(label.shape)
    if label.kind == "global":
        # The editor gives each global label this field: the list of the sheets with the label.
        field = item.intersheet_refs_field
        field.name = "Intersheet References"
        field.text.value = "${INTERSHEET_REFS}"
        field.text.position = Vector2.from_xy(*place)
        field.visible = False
    return item


def _text(place: Place) -> str:
    return place if isinstance(place, str) else f"({', '.join(f'{value:g}' for value in place)})"
