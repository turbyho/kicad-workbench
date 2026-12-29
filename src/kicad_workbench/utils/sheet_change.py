"""A change of the drawing on one sheet of a schematic, with a check of its nets.

KiCad shows the connections of a change only after the step is complete. Thus the check comes
after the step, and one more step brings back the old state when the check fails.
"""

from collections.abc import Callable
from typing import Any

from ..errors import InputError
from .board_edit import commit
from .component_edit import Placed, update_symbols
from .schematic_reader import Netlist, natural_key, read_netlist
from .sheet_items import path_of

PinKey = tuple[str, str]  # The reference and the number of a pin.


def sheet_names(schematic: Any) -> dict[str, Any]:
    """The sheets of the hierarchy by their path, for example "/" and "/Power/"."""
    names = {}

    def add(sheet: Any, path: str) -> None:
        names[path] = sheet
        for child in sheet.children:
            add(child, f"{path}{child.name}/")

    top = list(schematic.get_hierarchy().top_level_sheets)
    for sheet in top:
        add(sheet, "/" if len(top) == 1 else f"/{sheet.name}/")
    return names


def find_sheet(schematic: Any, name: str) -> Any:
    """The sheet with a path.

    Raises:
        InputError: The schematic has no such sheet.
    """
    names = sheet_names(schematic)
    path = f"/{name.strip('/')}/" if name.strip("/") else "/"
    if path not in names:
        raise InputError(f"The schematic has no sheet {path!r}. Its sheets: {', '.join(names)}")
    return names[path]


def check_one_use(schematic: Any, sheet: Any) -> None:
    """Refuse a sheet whose file the design uses more than one time.

    Raises:
        InputError: A change of the sheet would also change an other sheet.
    """
    # The last part of a path is the symbol of the sheet. Two sheets with the same file have the
    # same items.
    file = sheet.filename
    others = [name for name, item in sheet_names(schematic).items() if item.filename == file]
    if file and len(others) > 1:
        raise InputError(
            f"The design uses the sheet file {file} more than one time ({', '.join(others)}). The "
            "change would go into all of them. Nothing changed. Tell the user to draw it in the "
            "schematic editor."
        )


class SheetState:
    """The items of a sheet that a change can add, remove or change."""

    def __init__(self, schematic: Any, sheet: Any) -> None:
        self.items = {item.id.value: item for item in items_of(schematic, sheet)}
        self.content = {
            key: item.proto.SerializeToString(deterministic=True)
            for key, item in self.items.items()
        }

    def bring_back(self, schematic: Any, sheet: Any) -> None:
        """Change the sheet to this state, as one step of Ctrl+Z."""
        now = SheetState(schematic, sheet)
        editor = schematic.for_sheet(sheet)
        with commit(schematic, "Bring back the old state"):
            editor.remove_items([item for key, item in now.items.items() if key not in self.items])
            if gone := [item for key, item in self.items.items() if key not in now.items]:
                editor.create_items(gone)
            if changed := [
                item
                for key, item in self.items.items()
                if key in now.items and self.content[key] != now.content[key]
            ]:
                other = [
                    item
                    for item in changed
                    if _definition(item) != _definition(now.items[item.id.value])
                ]
                if other:
                    update_symbols(editor, other, with_definition=True)
                if rest := [item for item in changed if item not in other]:
                    update_items(editor, rest)


def _definition(item: Any) -> bytes:
    """The library symbol of a symbol. Empty for an other item."""
    from kipy.schematic_types import SchematicSymbolInstance

    if not isinstance(item, SchematicSymbolInstance):
        return b""
    return item.definition.proto.SerializeToString(deterministic=True)


def items_of(schematic: Any, sheet: Any) -> list[Any]:
    """All items of a sheet that have a place."""
    readers = (
        schematic.get_symbols,
        schematic.get_lines,
        schematic.get_junctions,
        schematic.get_labels,
        schematic.get_no_connects,
        schematic.get_bus_entries,
        schematic.get_sheet_symbols,
        schematic.get_text,
        schematic.get_shapes,
        schematic.get_images,
        schematic.get_rule_areas,
        schematic.get_tables,
    )
    return [item for read in readers for item in read(sheet_path=sheet)]


def update_items(editor: Any, items: list[Any]) -> None:
    """Send changed items of all kinds. A symbol goes with no definition (update_symbols)."""
    from kipy.schematic_types import SchematicSymbolInstance

    symbols = [item for item in items if isinstance(item, SchematicSymbolInstance)]
    if symbols:
        update_symbols(editor, symbols)
    if others := [item for item in items if not isinstance(item, SchematicSymbolInstance)]:
        editor.update_items(others)


def change_sheet(
    schematic: Any,
    sheet: Any,
    steps: dict[str, Callable[[Any], None]],
    check: Callable[[Netlist, Netlist], str],
) -> tuple[Netlist, Netlist]:
    """Do a change of a sheet, and compare the netlist of KiCad before and after.

    Args:
        schematic: The schematic of kicad-python.
        sheet: The sheet.
        steps: The changes by their names in the undo list of KiCad. Each one gets the editor of
            the sheet, and is one step of Ctrl+Z.
        check: It gets the two netlists, and gives the text of a problem or an empty text.

    Raises:
        InputError: The check found a problem. The sheet has the old state again.
    """
    before, old = read_netlist(schematic), SheetState(schematic, sheet)
    try:
        for title, change in steps.items():
            with commit(schematic, title):
                change(schematic.for_sheet(sheet))
    except Exception:
        if len(steps) > 1:
            old.bring_back(schematic, sheet)
        raise
    after = read_netlist(schematic)
    if problem := check(before, after):
        old.bring_back(schematic, sheet)
        complete = groups(read_netlist(schematic)) == groups(before)
        raise InputError(
            f"{problem} "
            + (
                "The tool brought back the old state with one more step."
                if complete
                else "The tool did not bring back the old state fully: when the schematic is open "
                "in KiCad, tell the user to press Ctrl+Z until the change is gone."
            )
        )
    return before, after


def net_names(netlist: Netlist) -> dict[PinKey, str]:
    """The name of the net of each pin."""
    return {(pin.reference, pin.number): net.name for net in netlist.nets for pin in net.pins}


def groups(netlist: Netlist) -> set[frozenset[PinKey]]:
    """The pins of each net, with no names: KiCad makes a name for a net from its pins."""
    return {frozenset((pin.reference, pin.number) for pin in net.pins) for net in netlist.nets}


def lost_connections(before: Netlist, after: Netlist) -> list[str]:
    """The pins that are not on one net with all their old pins."""
    new = {pin: group for group in groups(after) for pin in group}
    lost = [
        pin for group in groups(before) for pin in group if not group <= new.get(pin, frozenset())
    ]
    return sorted((f"{reference}.{number}" for reference, number in lost), key=natural_key)


def has_own_name(name: str) -> bool:
    """True when a net has its name from a label or a power symbol, not from a pin."""
    return bool(name) and not name.startswith(("Net-(", "unconnected-("))


def joined_nets(before: Netlist, after: Netlist) -> list[list[str]]:
    """The old names of each new net that has the pins of two or more nets with an own name."""
    old = net_names(before)
    result = []
    for net in after.nets:
        names = {old.get((pin.reference, pin.number), "") for pin in net.pins}
        if len(own := sorted(filter(has_own_name, names), key=natural_key)) > 1:
            result.append(own)
    return result


def on_sheet(placed: list[Placed], sheet: Any) -> list[Any]:
    """The symbols of a sheet."""
    return [item.symbol for item in placed if path_of(item.sheet) == path_of(sheet)]
