"""The update of placed symbols after a change of their library symbol.

A sheet file has one copy of each library symbol. While one placed symbol has the old copy, KiCad makes
a second copy ("R_1") for each symbol with a changed definition. Thus all symbols go in a first step, and
come back with the new definition in a second step: with their UUID, thus the board keeps their footprints.

The definitions of all symbols must be equal, else KiCad makes copies too. The API leaves out one value
of the pins of the own unit (number_display). The module takes it from the library.
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from ..errors import InputError
from .board_edit import commit
from .component_edit import Placed, placed_symbols, without_descriptions
from .documents import Project
from .library_reader import open_libraries, pad_numbers, project_file, read_item
from .schematic_reader import Netlist, natural_key, read_netlist
from .session import KicadError
from .sheet_change import PinKey, check_one_use, groups, net_names
from .sheet_items import path_of
from .symbol_origin import library_ids
from .symbol_placement import NewSymbol, Point, dropped_step, from_libraries, is_from, part_of

_UUID = re.compile(rb"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
OWN_VALUES = ("Reference", "Value")  # The library has only a default for them.


@dataclass(frozen=True)
class Updated:
    """The result.

    symbols: the references of the changed components, by their library symbol.
    same: the library symbols that did not change.
    lost: the pins that had a connection, and have no pin at their place now.
    new: the pins at a new place, with their net or an empty text.
    no_pad: the pins that had a net, and are not in the netlist now: the footprint has no such pad.
    numbers: the pins that have a new number at the same place.
    fields: the name of a field, its text in the library, and the components with an other text.
    copies: the components with an own copy of a symbol of that name ("R_1") that is not equal to
        the library, and that a window did not save yet. Only the file tells the library of a copy,
        thus they stay.
    inexact: the library symbols of the changed components that are not fully equal to the library.
    """

    symbols: dict[str, list[str]] = field(default_factory=dict)
    same: list[str] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    new: list[tuple[str, str]] = field(default_factory=list)
    no_pad: list[str] = field(default_factory=list)
    numbers: list[tuple[str, str]] = field(default_factory=list)
    fields: list[tuple[str, str, list[str]]] = field(default_factory=list)
    copies: list[str] = field(default_factory=list)
    inexact: list[str] = field(default_factory=list)


def library_items(project: Project, lib_ids: list[str]) -> dict[str, Any]:
    """The library symbols, from the files of the libraries.

    Raises:
        InputError: A library does not have the symbol.
    """
    with open_libraries(project_file(project), "symbol") as kicad:
        return {lib_id: read_item(kicad, "symbol", lib_id) for lib_id in lib_ids}


def update_from_library(project: Project, schematic: Any, library: dict[str, Any]) -> Updated:
    """Give all placed symbols of some library symbols their definition of the library.

    Args:
        project: The project.
        schematic: The schematic of kicad-python.
        library: The library symbols by their library ID (library_items).

    Raises:
        InputError: A symbol is not in the schematic or cannot change, or the connections of other
            pins would change.
        KicadError: KiCad refuses a request.
    """
    placed = defaultdict(list)
    symbols = placed_symbols(schematic)
    origins = library_ids(project, schematic, symbols)
    numbers = {item.symbol.unit for item in symbols}
    for item in symbols:
        placed[origins[item.symbol.id.value]].append(item)
    if missing := [lib_id for lib_id in library if lib_id not in placed]:
        raise InputError(f"The schematic has no symbol {', '.join(missing)}. Nothing changed.")
    result = Updated()
    copies: set[str] = set()
    changed: list[tuple[Placed, Any]] = []
    wanted: dict[str, tuple[str, list[bytes]]] = {}
    for lib_id, item in library.items():
        units = placed[lib_id]
        with dropped_step(schematic):
            source = from_libraries(schematic.for_sheet(units[0].sheet), [NewSymbol(lib_id, 0, 0)])[
                0
            ]
        definition = _with_all_pins(source, item)
        shown = {number: _content(_as_unit(definition, number)) for number in numbers}
        copies |= {
            copy.symbol.reference
            for name, items in placed.items()
            if name.startswith(":") and is_from(name[1:], lib_id)
            for copy in items
            if _content(_renamed(copy.symbol.proto.definition, definition), item)
            != shown[copy.symbol.unit]
        }
        result.fields.extend(_other_fields(source, units))
        if all(_content(u.symbol.proto.definition, item) == shown[u.symbol.unit] for u in units):
            result.same.append(lib_id)
            continue
        if wrong := {u.symbol.reference for u in units if u.symbol.unit > (item.unit_count or 1)}:
            raise InputError(
                f"{lib_id} has no unit for {', '.join(sorted(wrong, key=natural_key))} now. "
                "Nothing changed."
            )
        _complete_units(units)
        for unit in units:  # When a copy must come back, KiCad needs its library.
            unit.symbol.proto.definition.id.CopyFrom(definition.id)
            unit.symbol.proto.ClearField("lib_id")
        changed += [(unit, _new_symbol(unit.symbol, definition)) for unit in units]
        wanted |= {unit.symbol.id.value: (lib_id, shown[unit.symbol.unit]) for unit in units}
        names = {unit.symbol.reference for unit in units}
        result.symbols[lib_id] = sorted(names, key=natural_key)
    result.copies.extend(sorted(copies, key=natural_key))
    if changed:
        _change(schematic, changed, result)
        inexact = {
            lib_id
            for symbol in (unit.symbol for unit in placed_symbols(schematic))
            for lib_id, content in [wanted.get(symbol.id.value, ("", []))]
            if lib_id and _content(symbol.proto.definition, library[lib_id]) != content
        }
        result.inexact.extend(sorted(inexact))
    return result


def _key(child: Any) -> tuple[int, int, str] | None:
    """The unit, the body style and the number of a pin, or None for an other item."""
    return next((key for _, _, key in _pins_of([child])), None)


def _pins(definition: Any) -> Iterator[tuple[Any, Any, tuple[int, int, str]]]:
    """The pins of a definition: the child, the pin, and its unit, body style and number."""
    return _pins_of(definition.items)


def _pins_of(children: Iterable[Any]) -> Iterator[tuple[Any, Any, tuple[int, int, str]]]:
    from kipy.proto.schematic.schematic_types_pb2 import SchematicPin

    for child in children:
        pin = SchematicPin()
        if child.item.Unpack(pin):
            yield child, pin, (child.unit.unit, child.body_style.style, pin.number)


def _complete(definition: Any, item: Any) -> Any:
    """A definition with the values of the library that the API leaves out."""
    shown = {key: pin.number_display for _, pin, key in _pins(item)}
    result = type(definition)()
    result.CopyFrom(definition)
    for child, pin, key in _pins(result):
        if key in shown:
            pin.number_display = shown[key]
            child.item.Pack(pin)
    return result


def _shared_pins(definition: Any, unit: int) -> set[tuple[int, int, str]]:
    """The pins of other units whose number is also in this unit (the supply of a dual driver). The
    API leaves them out of the definition of a placed unit."""
    keys = [key for _, _, key in _pins(definition)]
    own = {number for one, _, number in keys if one in (0, unit)}
    return {key for key in keys if key[0] not in (0, unit) and key[2] in own}


def _with_all_pins(symbol: Any, item: Any) -> Any:
    """The complete definition of a new symbol: KiCad gives all units of a component this one."""
    result = _complete(symbol.proto.definition, item)
    shared = _shared_pins(item, symbol.unit or 1)
    result.items.extend(child for child, _, key in _pins(item) if key in shared)
    return result


def _as_unit(definition: Any, unit: int) -> Any:
    """A complete definition as the API gives it for a placed unit."""
    shared = _shared_pins(definition, unit)
    result = type(definition)()
    result.CopyFrom(definition)
    del result.items[:]
    result.items.extend(child for child in definition.items if _key(child) not in shared)
    return result


def _complete_units(units: list[Placed]) -> None:
    """Give the old definitions the values that the API leaves out for the own unit: an other unit
    of the same library symbol has them. Then the definitions are equal, when they must come back."""
    from kipy.proto.schematic.schematic_types_pb2 import SchematicPinNumberDisplay

    found = {
        (unit.symbol.definition.id.name, key): pin.number_display
        for unit in units
        for _, pin, key in _pins(unit.symbol.proto.definition)
        if pin.number_display != SchematicPinNumberDisplay.SPND_UNKNOWN
    }
    for unit in units:
        for child, pin, key in _pins(unit.symbol.proto.definition):
            if (name := (unit.symbol.definition.id.name, key)) in found:
                pin.number_display = found[name]
                child.item.Pack(pin)


def _content(definition: Any, item: Any = None) -> list[bytes]:
    """The definition with no UUIDs and no sequence, to compare it. item: complete it first."""
    copy = type(definition)()
    copy.CopyFrom(definition if item is None else _complete(definition, item))
    for child, pin, _ in _pins(copy):
        pin.ClearField("active_alternate")
        child.item.Pack(pin)
    parts = sorted(
        _UUID.sub(b"", child.SerializeToString(deterministic=True)) for child in copy.items
    )
    copy.ClearField("items")
    return [copy.SerializeToString(deterministic=True), *parts]


def _renamed(definition: Any, other: Any) -> Any:
    """A definition with the name of an other one: a copy in the schematic has an own name."""
    result = type(definition)()
    result.CopyFrom(definition)
    result.id.CopyFrom(other.id)
    return result


def _new_symbol(old: Any, definition: Any) -> Any:
    """A placed symbol with the new definition, and its selected functions of the pins."""
    message = type(old.proto)()
    message.CopyFrom(old.proto)
    chosen = {
        key: pin.active_alternate
        for _, pin, key in _pins(old.proto.definition)
        if pin.HasField("active_alternate")
    }
    message.definition.CopyFrom(definition)
    message.ClearField("lib_id")  # The definition has it. KiCad would write it one more time.
    for child, pin, key in _pins(message.definition):
        if chosen.get(key) in {alternate.name for alternate in pin.alternates}:
            pin.active_alternate = chosen[key]
            child.item.Pack(pin)
    return _with_own_pins(type(old)(proto_ref=message))


def _with_own_pins(symbol: Any) -> Any:
    """A symbol to create. Two symbols must not have a pin with one UUID: KiCad then gives no answer,
    and it makes no netlist. The units of a component have such pins when they come from the API."""
    message = type(symbol.proto)()
    message.CopyFrom(symbol.proto)
    for child, pin, _ in _pins(message.definition):
        pin.id.value = str(uuid.uuid4())
        child.item.Pack(pin)
    without_descriptions(message)
    return type(symbol)(proto_ref=message)


def _change(schematic: Any, changed: list[tuple[Placed, Any]], result: Updated) -> None:
    sheets: dict[Any, tuple[Any, list[tuple[Any, Any]]]] = {}
    for unit, symbol in changed:
        sheets.setdefault(path_of(unit.sheet), (unit.sheet, []))[1].append((unit.symbol, symbol))
    for sheet, _ in sheets.values():
        check_one_use(schematic, sheet)
    drawings = [Drawing(schematic, sheet) for sheet, _ in sheets.values()]
    old = [[_with_own_pins(one) for one, _ in pairs] for _, pairs in sheets.values()]
    new = [[two for _, two in pairs] for _, pairs in sheets.values()]
    before = read_netlist(schematic)
    try:
        _put(schematic, drawings, new, "Update symbols from the library")
        after = read_netlist(schematic)
        _compare(before, after, [pair for _, pairs in sheets.values() for pair in pairs], result)
    except Exception:
        _put(schematic, drawings, old, "Bring back the old symbols")
        raise


class Drawing:
    """The wires, the dots and the groups of a sheet. KiCad joins wires and removes dots when a symbol
    goes, and it takes the symbol out of its group."""

    def __init__(self, schematic: Any, sheet: Any) -> None:
        self.sheet = sheet
        self._schematic = schematic
        self._items = self._read()

    def _read(self) -> dict[str, Any]:
        readers = (
            self._schematic.get_lines,
            self._schematic.get_junctions,
            self._schematic.get_groups,
        )
        return {item.id.value: item for read in readers for item in read(sheet_path=self.sheet)}

    def bring_back(self, editor: Any) -> None:
        """Give the sheet its old wires, dots and groups, when its symbols are there again."""
        now = self._read()
        if gone := [item for key, item in self._items.items() if key not in now]:
            editor.create_items(gone)
        if changed := [
            item for key, item in self._items.items() if key in now and item.proto != now[key].proto
        ]:
            editor.update_items(changed)


def _put(schematic: Any, drawings: list[Drawing], symbols: list[list[Any]], title: str) -> None:
    """Put symbols in the place of the symbols with the same UUIDs, in two steps of Ctrl+Z.

    Args:
        schematic: The schematic of kicad-python.
        drawings: The sheets with their old wires.
        symbols: The symbols of each sheet.
        title: The name of the steps.
    """
    with commit(schematic, f"{title} (1 of 2)"):
        for drawing, new in zip(drawings, symbols, strict=True):
            ids = {symbol.id.value for symbol in new}
            there = schematic.get_symbols(sheet_path=drawing.sheet)
            if now := [symbol for symbol in there if symbol.id.value in ids]:
                schematic.for_sheet(drawing.sheet).remove_items(now)
    with commit(schematic, f"{title} (2 of 2)"):
        for drawing, new in zip(drawings, symbols, strict=True):
            editor = schematic.for_sheet(drawing.sheet)
            made = editor.create_items(new)
            if {item.id.value for item in made} != {symbol.id.value for symbol in new}:
                raise KicadError("KiCad did not bring back each symbol.")
            drawing.bring_back(editor)


def _compare(
    before: Netlist, after: Netlist, pairs: list[tuple[Any, Any]], result: Updated
) -> None:
    """Each pin that is at its old place must have its old connections. Report the other pins."""
    numbers, new = pin_changes([(old.reference, _places(old), _places(new)) for old, new in pairs])
    if problem := wrong_groups(groups(before), groups(after), numbers, new):
        raise InputError(
            f"The pins of the new symbols change other connections ({problem}). The tool brought "
            "back the old state. Tell the user to update the symbols in the schematic editor."
        )
    connected = {pin for group in groups(before) if len(group) > 1 for pin in group}
    names = net_names(after)
    text = ".".join
    gone = {now for pin, now in numbers.items() if now and pin in net_names(before)} - set(names)
    result.no_pad.extend(sorted(map(text, gone), key=natural_key))
    result.lost.extend(
        sorted((text(p) for p in connected if numbers.get(p, p) is None), key=natural_key)
    )
    result.new.extend(
        sorted(((text(p), names.get(p, "")) for p in new), key=lambda row: natural_key(row[0]))
    )
    result.numbers.extend(
        sorted(
            ((text(old), now[1]) for old, now in numbers.items() if now and now != old),
            key=lambda row: natural_key(row[0]),
        )
    )


def _places(symbol: Any) -> dict[Point, list[str]]:
    """The numbers of the pins at each place."""
    places = defaultdict(list)
    for pin in part_of(symbol).pins:
        places[pin.place] += pad_numbers(pin.number)
    return places


def pin_changes(
    units: list[tuple[str, dict[Point, list[str]], dict[Point, list[str]]]],
) -> tuple[dict[PinKey, PinKey | None], set[PinKey]]:
    """The change of the pins of units (the reference, the old pins and the new pins by place).

    Returns:
        The new pin for each old pin, or None when no pin is at its place. And the pins at a place
        that had no pin.
    """
    numbers: dict[PinKey, PinKey | None] = {}
    new: set[PinKey] = set()
    for reference, old_pins, new_pins in units:
        for place, old in old_pins.items():
            now = new_pins.get(place, [])
            same = [number for number in old if number in now]
            pairs = [(number, number) for number in same]
            pairs += zip(
                [number for number in old if number not in same],
                [number for number in now if number not in same],
                strict=False,
            )
            for number in old:
                numbers.setdefault((reference, number), None)
            for one, two in pairs:
                numbers[reference, one] = (reference, two)
        for now in new_pins.values():
            new |= {(reference, number) for number in now}
    return numbers, new - set(filter(None, numbers.values()))


def wrong_groups(
    before: set[frozenset[PinKey]],
    after: set[frozenset[PinKey]],
    numbers: dict[PinKey, PinKey | None],
    new: set[PinKey],
) -> str:
    """The first pins with an other connection than before, or an empty text.

    The netlist of KiCad does not have a pin with no pad in the footprint of its component. Thus a
    pin that is in only one of the two netlists is not a wrong connection.
    """
    there = {now for pin in frozenset().union(*before) if (now := numbers.get(pin, pin))}
    there &= frozenset().union(*after) - new
    old = {frozenset(numbers.get(pin, pin) for pin in group) & there for group in before}
    now = {group & there for group in after}
    if other := now - old:
        pins = sorted((".".join(pin) for pin in min(other, key=sorted)), key=natural_key)
        return ", ".join(pins[:5])
    return ""


def _other_fields(source: Any, units: list[Placed]) -> list[tuple[str, str, list[str]]]:
    """The fields whose text in the library is not the one of a placed symbol."""
    found = defaultdict(set)
    texts = _fields(source)
    for unit in units:
        own = _fields(unit.symbol)
        for name, text in texts.items():
            if text and name not in OWN_VALUES and own.get(name, "") != text:
                found[name].add(unit.symbol.reference)
    return [(name, texts[name], sorted(refs, key=natural_key)) for name, refs in found.items()]


def _fields(symbol: Any) -> dict[str, str]:
    message = symbol.proto
    fields = [
        message.footprint_field,
        message.datasheet_field,
        message.description_field,
        *message.user_fields,
    ]
    return {item.name: item.text.text for item in fields if item.name}
