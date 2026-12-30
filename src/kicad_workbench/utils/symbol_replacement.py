"""An other library symbol for a component: the component keeps its identity, and its new pins get the
nets of its old pins.

KiCad changes the library symbol of a placed symbol in one update. The module finds the pins that
belong together, and a place for the new symbol where most pins are at the ends of the old wires.
Short wires connect the others. The netlist of KiCad tells if all connections are the same.
"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .component_edit import check_one_component, placed_symbols, update_symbols
from .connection_drawing import line_between, overlap
from .library_reader import pad_numbers
from .schematic_reader import Netlist, natural_key
from .sheet_change import change_sheet, check_one_use, groups, net_names, on_sheet
from .sheet_items import Point, SheetItems, is_on, touch
from .symbol_placement import (
    GRID,
    Box,
    NewSymbol,
    PlacedPin,
    arrange_texts,
    body_of,
    dropped_step,
    from_libraries,
    part_of,
    pin_line,
)

ATTEMPTS = 3000  # The best places to examine. A place that is worse than these is not useful.
# A pin is at the column or the row of its old place, or a few grid steps next to it.
SHIFTS = range(-4 * GRID, 5 * GRID, GRID)
Ends = tuple[Point, Point]


@dataclass(frozen=True)
class Shape:
    """The new symbol in one orientation, at the origin of the sheet."""

    symbol: Any
    pins: dict[str, PlacedPin]
    box: Box


@dataclass(frozen=True)
class Surroundings:
    """What the new symbol and its wires can touch on the sheet, with no pin of the old symbol."""

    wires: list[Ends]
    places: set[Point]  # The pins of other symbols, the labels and the flags.
    boxes: list[Box]


@dataclass(frozen=True)
class Fit:
    """A place for the new symbol: the new wires, and the wires that become shorter (the index of
    the wire and its new ends)."""

    shape: Shape
    position: Point
    new: list[Ends]
    shorter: dict[int, Ends]


@dataclass(frozen=True)
class Replaced:
    """What the replacement did."""

    old_symbol: str
    pins: list[tuple[PlacedPin, PlacedPin, str]]  # The old pin, the new pin and the net.
    open_pins: list[PlacedPin]
    fields: list[tuple[str, str, str]]
    kept: dict[str, str]
    variants: list[str]
    no_pad: list[str]
    wires: int


def replace_symbol(
    schematic: Any,
    reference: str,
    lib_id: str,
    value: str = "",
    footprint: str = "",
    pins: dict[str, str] | None = None,
) -> Replaced:
    """Give a component an other library symbol, as one step of Ctrl+Z.

    Args:
        schematic: The schematic of kicad-python, with the loaded libraries.
        reference: The component.
        lib_id: The new symbol, library:name.
        value: Empty: the value stays. When it was the value of the old library symbol, it is the
            value of the new one.
        footprint: Empty: the footprint of the new library symbol, or the old one.
        pins: The number of the new pin for the number of an old pin, where the names differ.

    Raises:
        InputError: A pin has no partner, there is no place for the new symbol, or the connections
            would change. The schematic has its old state.
        KicadError: KiCad refuses a request.
    """
    placed = placed_symbols(schematic)
    units = [item for item in placed if item.symbol.reference == reference]
    if not units:
        raise InputError(f"The schematic has no component {reference!r}. Nothing changed.")
    check_one_component(reference, [item.symbol for item in units])
    unit, *others = units
    check_one_use(schematic, unit.sheet)
    old = unit.symbol
    shapes = _shapes(schematic, unit.sheet, lib_id)
    if others or old.definition.unit_count > 1 or shapes[0].symbol.definition.unit_count > 1:
        raise InputError(
            f"{reference} or {lib_id} has more than one unit: the tool replaces only symbols with "
            "one unit. Use remove_schematic_items, place_symbols and connect_pins. Nothing changed."
        )
    if old.locked:
        raise InputError(f"The user locked {reference}. Nothing changed.")

    items = SheetItems(schematic, unit.sheet, placed)
    old_pins = {pin.number: pin for pin in part_of(old).pins}
    for names in items.others.values():
        names[:] = [name for name in names if name.rpartition(".")[0] != reference]
    flags = {number: items.flags.get(pin.place) for number, pin in old_pins.items()}
    in_use = {number for number, pin in old_pins.items() if _is_used(items, pin.place)}
    pairs = pair_pins(old_pins, shapes[0].pins, pins or {}, in_use)

    ends = [ends for _, *ends in items.wires]
    around = Surroundings(
        wires=[(start, end) for start, end in ends],
        places={place for place, names in items.others.items() if names}
        | {place for _, place in items.labels}
        # The flags of the component go with its pins.
        | (set(items.flags) - {pin.place for pin in old_pins.values()}),
        boxes=[body_of(i) for i in on_sheet(placed, unit.sheet) if i.id.value != old.id.value],
    )
    fit = find_place(old_pins, shapes, {a: b for a, b in pairs.items() if a in in_use}, around)
    if fit is None:
        raise InputError(
            f"There is no place for {lib_id} where short wires can connect its pins with the old "
            "wires. Nothing changed. Move the items around it (move_schematic_blocks). Or make a "
            "copy of the old symbol with a new name (copy_to_project_library) and give it the pins "
            "of the new part (change_library_symbol): its pins have the places of the old ones."
        )
    moved = [items.wires[index][0] for index in fit.shorter] + [i for i in flags.values() if i]
    if any(item.locked for item in moved):
        raise InputError(
            f"The user locked a wire or a no-connect flag at {reference} that must change. Nothing "
            "changed."
        )
    symbol, fields, kept = _new_symbol(old, fit, value, footprint)
    new_pins = {pin.number: pin for pin in part_of(symbol).pins}

    def change(editor: Any) -> None:
        update_symbols(editor, [symbol], with_definition=True)
        changed, gone = [], []
        for index, (start, end) in fit.shorter.items():
            line = items.wires[index][0]
            _set(line.proto.start, start)
            _set(line.proto.end, end)
            changed.append(line)
        for number, flag in flags.items():
            if flag is None:
                continue
            if number in pairs:
                _set(flag.proto.position, new_pins[pairs[number]].place)
                changed.append(flag)
            else:
                gone.append(flag)
        if changed:
            editor.update_items(changed)
        if gone:
            editor.remove_items(gone)
        if fit.new:
            editor.create_items([line_between(*ends) for ends in fit.new])

    def check(before: Netlist, after: Netlist) -> str:
        return wrong_connections(reference, pairs, old_pins, new_pins, before, after)

    _, after = change_sheet(schematic, unit.sheet, {f"Replace {reference}": change}, check)
    nets = net_names(after)

    def net_of(number: str) -> str:
        return next((nets[k] for n in pad_numbers(number) if (k := (reference, n)) in nets), "")

    used = {pairs[number] for number in pairs}
    names = {new_pins[number].name for number in used}
    return Replaced(
        old_symbol=part_of(old).symbol,
        pins=[(old_pins[a], new_pins[b], net_of(b)) for a, b in pairs.items()],
        open_pins=[
            pin
            for number, pin in new_pins.items()
            if number not in used
            and not (pin.name in names and any(pin.place == new_pins[n].place for n in used))
        ],
        fields=fields,
        kept=kept,
        variants=[v.name for v in symbol.proto.variants.variants if v.fields],
        no_pad=[number for number in new_pins if not net_of(number)],
        wires=len(fit.new),
    )


def pair_pins(
    old: dict[str, PlacedPin],
    new: dict[str, PlacedPin],
    given: dict[str, str],
    in_use: set[str],
) -> dict[str, str]:
    """The number of the new pin for each old pin.

    Two pins belong together when only they have a name, or when also their numbers are the same. No
    guess: "IN" and "VI" are different names.

    Raises:
        InputError: A pin in use has no partner.
    """
    for title, numbers, there in (("old", given, old), ("new", given.values(), new)):
        if wrong := [number for number in numbers if number not in there]:
            raise InputError(
                f"The {title} symbol has no pin {', '.join(wrong)}. Nothing changed.\n\n"
                f"{_pin_lists(old, new, in_use)}"
            )
    if len(set(given.values())) != len(given):
        raise InputError("Two old pins have the same new pin. Nothing changed.")
    pairs = dict(given)

    def rest(pins: dict[str, PlacedPin], done: set[str]) -> dict[str, list[str]]:
        names = defaultdict(list)
        for number, pin in pins.items():
            if number not in done:
                names[_plain(pin.name)].append(number)
        return names

    old_names, new_names = rest(old, set(pairs)), rest(new, set(pairs.values()))
    for name, numbers in old_names.items():
        others = new_names.get(name, [])
        pairs |= {number: number for number in numbers if number in others}
        if name and len(numbers) == len(others) == 1:
            pairs[numbers[0]] = others[0]
    if missing := sorted(in_use - set(pairs), key=natural_key):
        free = new.keys() - set(pairs.values())
        same = ", ".join(f'"{number}": "{number}"' for number in missing if number in free)
        numbers = (
            f" When each number has the same function in the two datasheets: {{{same}}}."
            if all(number in free for number in missing)
            else ""
        )
        raise InputError(
            f"The new symbol has no pin with the name of these pins: {', '.join(missing)}. Nothing "
            "changed. Read the datasheets of the two parts, and give pins: the old number and the "
            f"new number.{numbers}\n\n{_pin_lists(old, new, in_use)}"
        )
    return dict(sorted(pairs.items(), key=lambda pair: natural_key(pair[0])))


def _plain(name: str) -> str:
    return "" if name == "~" else name.casefold()


def _pin_lists(old: dict[str, PlacedPin], new: dict[str, PlacedPin], in_use: set[str]) -> str:
    def text(pins: dict[str, PlacedPin], numbers: list[str]) -> str:
        return ", ".join(f"{number} = {pins[number].name or '~'}" for number in numbers)

    used = [number for number in old if number in in_use]
    return f"- Old pins in use: {text(old, used)}\n- New pins: {text(new, list(new))}"


def _is_used(items: SheetItems, place: Point) -> bool:
    return (
        bool(items.others.get(place))
        or any(is_on(place, *ends) for _, *ends in items.wires)
        or any(place == at for _, at in items.labels)
    )


def _shapes(schematic: Any, sheet: Any, lib_id: str) -> list[Shape]:
    """The new symbol in its eight orientations. KiCad places them, in a step that it drops."""
    turns = [(turn, mirror) for mirror in ("", "y") for turn in (0, 90, 180, 270)]
    with dropped_step(schematic):
        symbols = from_libraries(
            schematic.for_sheet(sheet),
            [NewSymbol(lib_id, 0, 0, rotation=turn, mirror=mirror) for turn, mirror in turns],
        )
    return [
        Shape(symbol, {pin.number: pin for pin in part_of(symbol).pins}, body_of(symbol))
        for symbol in symbols
    ]


def find_place(
    old: dict[str, PlacedPin], shapes: list[Shape], pairs: dict[str, str], around: Surroundings
) -> Fit | None:
    """The best place where wires can connect the pins, or None.

    The best place has no body above an other body, the pins on their old sides, and the most pins
    at their old places.
    """
    if not pairs:
        return None if not old else _with_no_wires(old, shapes, around)
    candidates = []
    for index, shape in enumerate(shapes):
        moves = [(old[a].place, shape.pins[b].place) for a, b in pairs.items()]
        turned = sum(old[a].side != shape.pins[b].side for a, b in pairs.items())
        for x in {place[0] - pin[0] + step for place, pin in moves for step in SHIFTS}:
            for y in {place[1] - pin[1] + step for place, pin in moves for step in SHIFTS}:
                far = [abs(p[0] - q[0] - x) + abs(p[1] - q[1] - y) for p, q in moves]
                above = _above(shape, (x, y), around)
                score = (above, turned, sum(map(bool, far)), sum(far), index, x, y)
                candidates.append((score, shape, (x, y)))
    candidates.sort(key=lambda item: item[0])
    for _, shape, position in candidates[:ATTEMPTS]:
        if fit := _connect(old, shape, position, pairs, around):
            return fit
    return None


def _with_no_wires(
    old: dict[str, PlacedPin], shapes: list[Shape], around: Surroundings
) -> Fit | None:
    """The place of a symbol whose pins are all open: its first pin is at an old place."""
    for shape in shapes:
        for pin in old.values():
            for new in shape.pins.values():
                position = pin.place[0] - new.place[0], pin.place[1] - new.place[1]
                if fit := _connect(old, shape, position, {}, around):
                    return fit
    return None


def _above(shape: Shape, position: Point, around: Surroundings) -> int:
    left, top, right, bottom = _moved(shape.box, position)
    return sum(
        left < box[2] and box[0] < right and top < box[3] and box[1] < bottom
        for box in around.boxes
    )


def _moved(box: Box, position: Point) -> Box:
    (left, top, right, bottom), (x, y) = box, position
    return left + x, top + y, right + x, bottom + y


def _connect(
    old: dict[str, PlacedPin],
    shape: Shape,
    position: Point,
    pairs: dict[str, str],
    around: Surroundings,
) -> Fit | None:
    """The wires that connect the pins at a place, or None when something is in the way."""
    x, y = position
    places = {n: (pin.place[0] + x, pin.place[1] + y) for n, pin in shape.pins.items()}
    ends = {b: old[a].place for a, b in pairs.items()}
    wires, shorter, new = list(around.wires), {}, []
    # First the pins that lie on their own old wire: this makes room.
    for number, start in ends.items():
        goal = places[number]
        if goal != start and (found := _shorter(start, goal, wires, around.places)):
            index, line = found
            wires[index] = shorter[index] = line
    done = {number for number, goal in places.items() if any(goal in w for w in shorter.values())}
    for number, goal in places.items():
        if number in done or goal == ends.get(number):
            continue
        # A new pin touches nothing. A pin at the place of an other pin has the same net.
        if goal in around.places or any(is_on(goal, *line) for line in wires):
            if not any(goal == places[n] for n in ends if n != number):
                return None
    box = _moved(shape.box, position)
    bodies = [pin_line(pin, places[n], box) for n, pin in shape.pins.items()]
    for number, start in ends.items():
        goal = places[number]
        if number in done or goal == start:
            continue
        others = {place for n, place in places.items() if place != goal}
        others |= {place for n, place in ends.items() if n != number and place != start}
        path = next(
            (
                path
                for path in _paths(start, goal)
                if _is_free(path, start, goal, [*wires, *new], bodies, around.places | others, box)
            ),
            None,
        )
        if path is None:
            return None
        new += path
    return Fit(shape, position, new, shorter)


def _shorter(
    start: Point, goal: Point, wires: list[Ends], places: set[Point]
) -> tuple[int, Ends] | None:
    """The one wire from the old pin over the place of the new pin, with its new ends."""
    here = [index for index, line in enumerate(wires) if is_on(start, *line)]
    if len(here) != 1 or start not in wires[here[0]] or start in places:
        return None
    index = here[0]
    one, two = wires[index]
    end = two if one == start else one
    if goal == end or not is_on(goal, start, end):
        return None
    lost = (start, goal)
    others = [line for n, line in enumerate(wires) if n != index]
    # An end on a wire that only crosses here would connect the two.
    if any(is_on(goal, *line) for line in others):
        return None
    branches = [place for line in others for place in line]
    if any(is_on(place, *lost) for place in (*branches, *places)):
        return None
    return index, (goal, end)


def _paths(start: Point, goal: Point) -> Iterator[list[Ends]]:
    """The ways from a place to an other one: straight, with one corner and with two corners."""
    (x1, y1), (x2, y2) = start, goal
    if x1 == x2 or y1 == y2:
        yield [(start, goal)]
        return
    steps = lambda a, b: [a, b, *range(min(a, b) + GRID, max(a, b), GRID)]  # noqa: E731
    for x in steps(x1, x2):
        yield _lines(start, (x, y1), (x, y2), goal)
    for y in steps(y1, y2):
        yield _lines(start, (x1, y), (x2, y), goal)


def _lines(*places: Point) -> list[Ends]:
    return [(a, b) for a, b in zip(places, places[1:], strict=False) if a != b]


def _is_free(
    path: list[Ends],
    start: Point,
    goal: Point,
    wires: list[Ends],
    pins: list[Ends],
    places: set[Point],
    box: Box,
) -> bool:
    """True when a path touches only what is at its start, and goes around the symbol."""
    left, top, right, bottom = box
    for line in path:
        (x1, x2), (y1, y2) = (sorted(values) for values in zip(*line, strict=True))
        if x1 <= right and x2 >= left and y1 <= bottom and y2 >= top:
            return False
        if any(is_on(place, *line) for place in places if place != start):
            return False
        for wire in wires:
            if overlap(line, wire) or (touch(line, wire) and not _only_at(start, line, wire)):
                return False
        for pin in pins:
            if _cross(line, pin) and not (goal == pin[0] and _only_at(goal, line, pin)):
                return False
    return True


def _cross(one: Ends, two: Ends) -> bool:
    """True when two horizontal or vertical lines have a place in common."""
    return all(
        max(min(a), min(b)) <= min(max(a), max(b))
        for a, b in zip(zip(*one, strict=True), zip(*two, strict=True), strict=True)
    )


def _only_at(place: Point, one: Ends, two: Ends) -> bool:
    common = {end for end in one if is_on(end, *two)} | {end for end in two if is_on(end, *one)}
    return common == {place}


def _new_symbol(
    old: Any, fit: Fit, value: str, footprint: str
) -> tuple[Any, list[tuple[str, str, str]], dict[str, str]]:
    """The symbol with its new definition, the changed fields, and the other fields with a text."""
    source = fit.shape.symbol
    message = type(old.proto)()
    message.CopyFrom(old.proto)
    message.definition.CopyFrom(source.proto.definition)
    message.ClearField("lib_id")  # The definition has it. KiCad would write it one more time.
    message.transform.CopyFrom(source.proto.transform)
    message.body_style.CopyFrom(source.proto.body_style)
    # These settings are for the pins of the old symbol.
    for name in ("show_pin_names", "show_pin_numbers", "pin_name_offset", "pin_map_override"):
        message.ClearField(name)
    symbol = type(old)(proto_ref=message)
    dx, dy = fit.position[0] - old.position.x, fit.position[1] - old.position.y
    texts = [
        message.reference_field,
        message.value_field,
        message.footprint_field,
        message.datasheet_field,
        message.description_field,
        *message.user_fields,
    ]
    for item in texts:
        item.text.position.x_nm += dx
        item.text.position.y_nm += dy
    # The two important texts get the places of the new library symbol, not those next to the old body.
    for item, other in (
        (message.reference_field, source.proto.reference_field),
        (message.value_field, source.proto.value_field),
    ):
        size = item.text.attributes.size.x_nm, item.text.attributes.size.y_nm
        item.text.attributes.CopyFrom(other.text.attributes)
        item.text.attributes.size.x_nm, item.text.attributes.size.y_nm = size
        item.text.position.x_nm = other.text.position.x_nm + fit.position[0]
        item.text.position.y_nm = other.text.position.y_nm + fit.position[1]
    _set(message.position, fit.position)

    default = old.definition.proto.value_field.text.text
    if not value:
        value = source.value if old.value == default else old.value
    library = source.footprint_field.text.value
    new = {
        "Value": (symbol.value_field, value),
        "Footprint": (
            symbol.footprint_field,
            footprint or library or old.footprint_field.text.value,
        ),
        "Datasheet": (symbol.datasheet_field, source.datasheet_field.text.value),
        "Description": (symbol.description_field, source.description_field.text.value),
    }
    changes = []
    for name, (item, text) in new.items():
        if item.text.value != text:
            changes.append((name, item.text.value, text))
            item.text.value = text
    arrange_texts(symbol)
    kept = {item.name: item.text.text for item in message.user_fields if item.text.text}
    return symbol, changes, kept


def wrong_connections(
    reference: str,
    pairs: dict[str, str],
    old: dict[str, PlacedPin],
    new: dict[str, PlacedPin],
    before: Netlist,
    after: Netlist,
) -> str:
    """The text of a problem when the connections of the new pins are not those of the old pins."""

    def named(netlist: Netlist, names: dict[str, str]) -> set[frozenset]:
        """The nets, with one name for the two pins of a pair."""
        known = {number for pin in names for number in pad_numbers(pin)}
        titles = {number: title for pin, title in names.items() for number in pad_numbers(pin)}
        result = set()
        for group in groups(netlist):
            result.add(
                frozenset(
                    (r, titles[n] if r == reference else n)
                    for r, n in group
                    if r != reference or n in known
                )
            )
        return result - {frozenset()}

    # KiCad leaves out a pin with no pad in the footprint: compare the pairs that are in the two.
    there = [
        {number for r, number in net_names(netlist) if r == reference}
        for netlist in (before, after)
    ]
    both = {
        (a, b)
        for a, b in pairs.items()
        if set(pad_numbers(a)) & there[0] and set(pad_numbers(b)) & there[1]
    }
    was = named(before, {a: f"pair {a}" for a, _ in both})
    now = named(after, {b: f"pair {a}" for a, b in both})
    if was != now:
        pins = sorted({f"{r}.{n}" for group in was ^ now for r, n in group}, key=natural_key)
        return f"The connections would change at {', '.join(pins[:10])}."
    partners = {number for _, b in pairs.items() for number in pad_numbers(b)}
    names = {new[b].name for b in pairs.values()}
    for net in after.nets:
        own = [pin for pin in net.pins if pin.reference == reference]
        extra = [p for p in own if p.number not in partners and p.name not in names]
        if extra and len(net.pins) > len(extra):
            return f"The new pin {reference}.{extra[0].number} would connect to {net.name}."
    return ""


def _set(vector: Any, place: Point) -> None:
    vector.x_nm, vector.y_nm = place
