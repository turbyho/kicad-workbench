"""The removal of items from a sheet: components, and the wires, labels and flags at a place."""

from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .component_edit import check_one_component, placed_symbols
from .connection_drawing import meeting
from .schematic_reader import Netlist, natural_key
from .sheet_change import PinKey, change_sheet, check_one_use, groups
from .sheet_items import Point, SheetItems, is_on, point_of
from .symbol_placement import NM, find_placed, shown


@dataclass(frozen=True)
class Removal:
    """The texts of the removed items, the other pins whose connections changed, and the labels that
    lost their wire or their pin."""

    items: list[str]
    pins: list[str]
    labels: list[str]


def remove_items(
    schematic: Any, sheet: Any, references: list[str], places: list[list[float]]
) -> Removal:
    """Remove components, and all wires, labels and flags at places, as one step of Ctrl+Z.

    Raises:
        InputError: A component is not on the sheet, a place has no item, or an item is locked.
        KicadError: KiCad refuses a request.
    """
    check_one_use(schematic, sheet)
    placed = placed_symbols(schematic)
    items = SheetItems(schematic, sheet, placed)
    found: dict[str, tuple[Any, str]] = {}
    for reference in references:
        symbols = find_placed(placed, sheet, reference)
        check_one_component(reference, symbols)
        for symbol in symbols:
            found[symbol.id.value] = (symbol, f"{reference} ({symbol.value})")
    dots = {point_of(item.position): item for item in schematic.get_junctions(sheet_path=sheet)}
    for x, y in places:
        place = round(x * NM), round(y * NM)
        here = [
            (line, f"wire {shown(start)} to {shown(end)}")
            for line, start, end in items.wires
            if is_on(place, start, end)
        ]
        here += [(i, f"label {i.text.value}") for i, at in items.labels if at == place]
        here += [
            (i, f"no-connect flag {shown(at)}") for at, i in items.flags.items() if at == place
        ]
        if not here:
            raise InputError(
                f"At {shown(place)} is no wire, label or no-connect flag. Give a component by its "
                "reference. Nothing changed."
            )
        found |= {item.id.value: (item, text) for item, text in here}
    if not found:
        raise InputError("Give references or places to remove.")
    if locked := [text for item, text in found.values() if item.locked]:
        raise InputError(f"The user locked {', '.join(locked)}. Nothing changed.")
    # A dot goes when it loses a wire or a pin, and less than three of the others meet there. All
    # other dots stay, also a dot of a bus.
    old_count = {place: meeting(place, items) for place in dots}
    held = [(i, at) for i, at in items.labels if _holds(items, at)]
    items.wires = [line for line in items.wires if line[0].id.value not in found]
    for names in items.others.values():
        names[:] = [name for name in names if name.rpartition(".")[0] not in references]
    old_dots = [
        item for place, item in dots.items() if meeting(place, items) < min(3, old_count[place])
    ]

    before, after = change_sheet(
        schematic,
        sheet,
        {
            "Remove items": lambda editor: editor.remove_items(
                [*(item for item, _ in found.values()), *old_dots]
            )
        },
        lambda before, after: "",
    )
    return Removal(
        [text for _, text in found.values()],
        _changed_pins(before, after, references),
        [
            f"{item.text.value} at {shown(at)}"
            for item, at in held
            if item.id.value not in found and not _holds(items, at)
        ],
    )


def _holds(items: SheetItems, place: Point) -> bool:
    """Tell if a wire or a pin is at the place of a label."""
    return bool(items.others.get(place)) or any(is_on(place, *ends) for _, *ends in items.wires)


def _changed_pins(before: Netlist, after: Netlist, references: list[str]) -> list[str]:
    """The pins that lost a connection to an other pin that is still there."""

    def connections(netlist: Netlist) -> dict[PinKey, frozenset[PinKey]]:
        rest = [frozenset(p for p in group if p[0] not in references) for group in groups(netlist)]
        return {pin: group for group in rest for pin in group}

    old, new = connections(before), connections(after)
    changed = {pin for pin in new if old.get(pin) != new[pin]}
    return sorted((f"{reference}.{number}" for reference, number in changed), key=natural_key)
