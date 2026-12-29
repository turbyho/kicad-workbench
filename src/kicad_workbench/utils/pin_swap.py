"""The swap of the nets of two pins in the schematic.

The things at the two pins change their places: a label with its wires, or a no-connect flag. When
the two pins have a label, only the labels move, thus their wires can go to a bus. The symbol stays
the same. A pin with a wire to an other component is refused, because its swap needs a
new drawing. After the swap, the netlist of KiCad must be the old one with only the two pins
changed.
"""

from dataclasses import dataclass, field
from typing import Any

from ..errors import InputError
from .board_edit import commit
from .component_edit import Placed, placed_symbols
from .schematic_reader import Netlist, natural_key, read_netlist
from .sheet_items import (
    Point,
    SheetItems,
    connected,
    is_on,
    outside_of,
    path_of,
    pins_of,
    point_of,
    touch,
)


@dataclass(frozen=True)
class SwapPin:
    """A pin of a placed symbol: its place, and the direction from the symbol to the outside."""

    reference: str
    number: str
    name: str
    type: str
    sheet: Any
    place: Point
    outside: Point


@dataclass
class Attached:
    """What is at a pin: the wires with their label, or a no-connect flag. Both can be missing.

    The bus has the IDs of its lines. It is empty when no wire goes to a bus.
    """

    pin: SwapPin
    wires: list[Any] = field(default_factory=list)
    label: Any = None
    flag: Any = None
    bus: frozenset[str] = frozenset()

    def text(self) -> str:
        if self.label is not None:
            return self.label.text.value
        return "no-connect flag" if self.flag is not None else "nothing"


@dataclass(frozen=True)
class Swap:
    """The two pins with their nets before and after."""

    pins: tuple[SwapPin, SwapPin]
    nets: tuple[str, str]
    new_nets: tuple[str, str]


def swap_pins(schematic: Any, reference: str, numbers: tuple[str, str]) -> Swap:
    """Swap what is at two pins of a component, as one step of Ctrl+Z.

    Raises:
        InputError: A pin is not there, or the tool cannot swap what is at it. When the swap also
            changes an other pin, a second step brings back the old state first.
        KicadError: KiCad refuses a request.
    """
    placed = placed_symbols(schematic)
    first, second = (_find_pin(placed, reference, number) for number in numbers)
    if path_of(first.sheet) != path_of(second.sheet):
        raise InputError(
            f"{_name(first)} and {_name(second)} are on two sheets (two units of the symbol). The "
            "tool swaps only pins on the same sheet. Nothing changed."
        )
    sheet = Sheet(schematic, first.sheet, placed)
    one, two = sheet.attached(first), sheet.attached(second)
    if one.label is None and two.label is None:
        raise InputError(
            f"{_name(first)} and {_name(second)} have no net to swap: at the first pin is "
            f"{one.text()}, at the second pin is {two.text()}. Nothing changed."
        )
    if one.bus != two.bus or (one.bus and not (one.label and two.label)):
        raise InputError(
            f"The wires of {_name(first)} and {_name(second)} do not go to the same bus, and a label "
            "must stay at its bus. Nothing changed. Tell the user to swap the pins in the schematic "
            "editor."
        )
    before = read_netlist(schematic)
    old_nets = _nets(before)
    pair = (reference, numbers[0]), (reference, numbers[1])
    if missing := [f"{ref}.{number}" for ref, number in pair if (ref, number) not in old_nets]:
        raise InputError(
            f"{', '.join(missing)} is not in the netlist of KiCad, thus the tool cannot check the "
            "swap. The footprint has no pad with this number. Nothing changed."
        )
    for item, pin in zip((one, two), pair, strict=True):
        others = [name for name, net in old_nets.items() if net == old_nets[pin] and name != pin]
        if item.label is None and others:
            raise InputError(
                f"{_name(item.pin)} is on the net {old_nets[pin]} with no label: a hidden power pin "
                "connects by its name. Its net cannot change. Nothing changed."
            )
    if old_nets[pair[0]] == old_nets[pair[1]]:
        raise InputError(f"The two pins are on the net {old_nets[pair[0]]}. Nothing changed.")
    items = [*_items(one), *_items(two)]
    old = [_copy(item) for item in items]
    if one.label is not None and two.label is not None:
        _exchange_labels(one, two)
    else:
        _exchange_places(one, two)
        sheet.check_free(one, two)
    editor = schematic.for_sheet(first.sheet)
    with commit(schematic, f"Swap {_name(first)} and {_name(second)}"):
        editor.update_items(items)
    after = read_netlist(schematic)
    if wrong := _wrong_pins(before, after, pair):
        with commit(schematic, "Bring back the pins"):
            editor.update_items(old)
        raise InputError(
            f"The swap of {_name(first)} and {_name(second)} also changes the connection of "
            f"{', '.join(wrong)}. The tool brought back the old state with a second step. Tell the "
            "user to swap the pins in the schematic editor. When the schematic is open there, "
            "Ctrl+Z two times removes the two steps."
        )
    new_nets = _nets(after)
    return Swap(
        (first, second),
        (old_nets[pair[0]], old_nets[pair[1]]),
        (new_nets[pair[0]], new_nets[pair[1]]),
    )


class Sheet(SheetItems):
    """The items of a sheet, for the swap of the things at two pins."""

    def attached(self, pin: SwapPin) -> Attached:
        """What is at a pin.

        Raises:
            InputError: The wires also go to an other thing, or they have no label or more than one.
        """
        wires = connected(pin.place, self.wires)

        def is_here(place: Point) -> bool:
            return place == pin.place or any(is_on(place, *ends) for _, *ends in wires)

        labels = [item for item, place in self.labels if is_here(place)]
        others = [name for place, names in self.others.items() if is_here(place) for name in names]
        others.remove(_name(pin))
        flags = [item for place, item in self.flags.items() if is_here(place)]
        found = Attached(
            pin=pin,
            wires=[wire for wire, *_ in wires],
            label=labels[0] if labels else None,
            flag=flags[0] if flags else None,
            bus=frozenset(
                line.id.value
                for ends in self.entries
                if any(map(is_here, ends))
                for end in ends
                for line, *_ in connected(end, self.buses)
            ),
        )
        problem = ""
        if others:
            problem = f"is connected to {', '.join(sorted(others, key=natural_key))}"
        elif len(labels) > 1:
            problem = f"has more than one label ({', '.join(i.text.value for i in labels)})"
        elif wires and not labels:
            problem = "has a wire with no label"
        elif labels and flags:
            problem = "has a label and a no-connect flag"
        elif any(item.locked for item in _items(found)):
            problem = "has a locked item"
        if problem:
            raise InputError(
                f"{_name(pin)} {problem}. The tool swaps only pins with one label (also at the end "
                "of a wire), a no-connect flag, or nothing. Nothing changed. Tell the user to swap "
                "the pins in the schematic editor, or to give each pin its own label."
            )
        return found

    def check_free(self, one: Attached, two: Attached) -> None:
        """Refuse new places of the things at two pins where they touch an other thing.

        KiCad then makes one wire of two wires, and a second step cannot make two of them again.
        """
        first, second = (
            [(point_of(wire.start), point_of(wire.end)) for wire in item.wires]
            for item in (one, two)
        )
        own = {id(item) for item in (*_items(one), *_items(two))}
        wires = [ends for wire, *ends in self.wires if id(wire) not in own]
        places = [place for item, place in self.labels if id(item) not in own]
        places += [place for place, item in self.flags.items() if id(item) not in own]
        places += [end for ends in self.entries for end in ends]
        for item, target, lines, other in ((one, two, first, second), (two, one, second, first)):
            things = [*places, *(place for place in self.others if place != target.pin.place)]
            for line in lines:
                if any(touch(line, wire) for wire in (*wires, *other)) or any(
                    is_on(place, *line) for place in things
                ):
                    raise InputError(
                        f"At {_name(target.pin)} is no free place for the wire and the label "
                        f"{item.text()}: they would touch an other item. Nothing changed. Tell "
                        "the user to swap the pins in the schematic editor, or to put the label "
                        f"nearer to {_name(item.pin)}."
                    )


def _find_pin(placed: list[Placed], reference: str, number: str) -> SwapPin:
    from kipy.proto.common.types.base_types_pb2 import ElectricalPinType

    units = [item for item in placed if item.symbol.reference == reference]
    if not units:
        raise InputError(f"The schematic has no component {reference!r}. Nothing changed.")
    pins = [(unit, pin) for unit in units for pin in pins_of(unit.symbol) if pin.number == number]
    if len(pins) != 1:
        count = "no pin" if not pins else "more than one pin"
        raise InputError(f"{reference} has {count} with the number {number!r}. Nothing changed.")
    [(unit, pin)] = pins
    symbol_id = unit.symbol.id.value
    shared = {
        item.symbol.reference
        for item in placed
        if item.symbol.reference != reference and item.symbol.id.value == symbol_id
    }
    if shared:
        raise InputError(
            f"{reference} and {', '.join(sorted(shared, key=natural_key))} are one symbol: the "
            "design uses its sheet file more than one time. The swap would change all of them. "
            "Nothing changed. Tell the user to swap the pins in the schematic editor."
        )
    kind = ElectricalPinType.Name(pin.proto.electrical_type).removeprefix("EPT_").lower()
    if kind == "no_connect":
        raise InputError(
            f"{reference}.{number} has the type 'no connect' in its symbol: KiCad connects no net "
            "to it. Nothing changed."
        )
    return SwapPin(
        reference=reference,
        number=number,
        name=pin.name,
        type=kind.replace("_", " "),
        sheet=unit.sheet,
        place=point_of(unit.symbol.pin_position(pin)),
        outside=outside_of(unit.symbol, pin),
    )


def _exchange_labels(one: Attached, two: Attached) -> None:
    """Change the places of two labels. The wires stay."""
    places = [(point_of(i.label.position), i.label.proto.spin_style) for i in (one, two)]
    for item, (place, spin) in zip((one, two), reversed(places), strict=True):
        _move_label(item.label, place, spin)


def _exchange_places(one: Attached, two: Attached) -> None:
    """Move all things at each of two pins to the other pin."""
    turns = 0
    while _turned(one.pin.outside, turns) != two.pin.outside:
        turns += 1
    _carry(one, two.pin.place, turns)
    _carry(two, one.pin.place, -turns % 4)


def _carry(item: Attached, target: Point, turns: int) -> None:
    """Move the things at a pin to an other pin, and turn them around it."""

    def moved(place: Point) -> Point:
        x, y = item.pin.place
        dx, dy = _turned((place[0] - x, place[1] - y), turns)
        return target[0] + dx, target[1] + dy

    for wire in item.wires:
        _set(wire.proto.start, moved(point_of(wire.start)))
        _set(wire.proto.end, moved(point_of(wire.end)))
    if item.flag is not None:
        _set(item.flag.proto.position, moved(point_of(item.flag.position)))
    if item.label is not None:
        spin = (item.label.proto.spin_style - 1 - turns) % 4 + 1
        _move_label(item.label, moved(point_of(item.label.position)), spin)


def _move_label(label: Any, place: Point, spin: int) -> None:
    """Move a label with its fields. The fields have their own places on the sheet."""
    proto = label.proto
    dx, dy = place[0] - proto.position.x_nm, place[1] - proto.position.y_nm
    texts = [proto.text, *(item.text for item in proto.fields)]
    if "intersheet_refs_field" in proto.DESCRIPTOR.fields_by_name:
        texts.append(proto.intersheet_refs_field.text)
    for text in texts:
        text.position.x_nm += dx
        text.position.y_nm += dy
    _set(proto.position, place)
    proto.spin_style = spin


def _turned(place: Point, turns: int) -> Point:
    """Turn a place around (0, 0), counterclockwise on the screen, by quarter turns."""
    x, y = place
    for _ in range(turns):
        x, y = y, -x
    return x, y


def _wrong_pins(before: Netlist, after: Netlist, pair: tuple) -> list[str]:
    """The pins whose connection is not as the swap must make it.

    The names of the nets do not count: KiCad makes a name for a net with no label from its pins.
    """
    exchange = {pair[0]: pair[1], pair[1]: pair[0]}

    def groups(netlist: Netlist, swapped: bool) -> dict[tuple[str, str], frozenset]:
        result = {}
        for net in netlist.nets:
            pins = [(pin.reference, pin.number) for pin in net.pins]
            group = frozenset(exchange.get(pin, pin) if swapped else pin for pin in pins)
            result |= dict.fromkeys(group, group)
        return result

    expected, found = groups(before, True), groups(after, False)
    wrong = {pin for pin in expected.keys() | found.keys() if expected.get(pin) != found.get(pin)}
    return sorted((f"{ref}.{number}" for ref, number in wrong), key=natural_key)


def _nets(netlist: Netlist) -> dict[tuple[str, str], str]:
    return {(pin.reference, pin.number): net.name for net in netlist.nets for pin in net.pins}


def _items(item: Attached) -> list[Any]:
    return [*item.wires, *(i for i in (item.label, item.flag) if i is not None)]


def _copy(item: Any) -> Any:
    return type(item)(proto=item.proto)


def _name(pin: SwapPin) -> str:
    return f"{pin.reference}.{pin.number}"


def _set(vector: Any, place: Point) -> None:
    vector.x_nm, vector.y_nm = place
