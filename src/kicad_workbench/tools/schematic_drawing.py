"""The tools that draw a schematic: new symbols, their connections, the removal and the picture."""

import asyncio
from collections.abc import Callable
from typing import Any, Literal, Required, TypedDict

from fastmcp.utilities.types import Image

from ..errors import InputError
from ..server import mcp
from ..utils.board_picture import Region
from ..utils.board_reader import number
from ..utils.component_edit import placed_symbols
from ..utils.connection_drawing import NewLabel, draw_connections
from ..utils.counts import count_of
from ..utils.documents import find_project
from ..utils.drawing_sheet import drawing_sheet_of
from ..utils.item_removal import remove_items
from ..utils.library_reader import load_libraries
from ..utils.new_sheet import SheetPlace, sheet_places
from ..utils.schematic_edit import edit_schematic, save_files
from ..utils.schematic_picture import draw_sheet
from ..utils.schematic_reader import Net, natural_key
from ..utils.session import OpenDocument, open_schematic
from ..utils.sheet_change import find_sheet, on_sheet
from ..utils.sheet_page import page_of
from ..utils.symbol_placement import NM, NewPart, NewSymbol, add_symbols, find_placed, part_of
from ..utils.tables import page, table
from ..utils.tool_errors import error_answer


class SymbolInput(TypedDict, total=False):
    """A symbol to place."""

    symbol: Required[str]
    x: Required[float]
    y: Required[float]
    reference: str
    value: str
    footprint: str
    rotation: Literal[0, 90, 180, 270]
    mirror: Literal["x", "y"]
    unit: int


class LabelInput(TypedDict, total=False):
    """A label to draw."""

    text: Required[str]
    at: Required[str | list[float]]
    kind: Literal["global", "local", "hierarchical"]
    shape: Literal["input", "output", "bidirectional", "tri-state", "passive"]
    side: Literal["left", "right", "top", "bottom"]


def _change(
    project: str, sheet: str, change: Callable[[OpenDocument, Any], str], steps: str = "one step"
) -> str:
    """Do a change on a sheet, save it when no window has the schematic open, and give the text."""
    found = find_project(project)
    with edit_schematic(found) as opened:
        text = change(opened, find_sheet(opened.api, sheet))
        if save_files(found, opened):
            state = f"Changed and saved: `{found.schematic}`"
        else:
            undo = f", as {steps} of Ctrl+Z" if steps else ". KiCad has no Ctrl+Z for this change"
            state = (
                f"Changed in the open window of KiCad{undo}. The change is not saved: tell the "
                "user to save the schematic."
            )
    return f"# {found.name}\n\n✅ {state}\n\n{text}"


async def answer_change(
    project: str, sheet: str, change: Callable[[OpenDocument, Any], str], steps: str = "one step"
) -> str:
    try:
        return await asyncio.to_thread(_change, project, sheet, change, steps)
    except Exception as error:
        return error_answer(error, "Error changing the schematic")


def _place(place: tuple[int, int]) -> str:
    return f"{number(place[0] / NM)}, {number(place[1] / NM)}"


def _parts(parts: list[NewPart]) -> str:
    rows = [
        [part.reference, str(part.unit), part.symbol, part.value, _place(part.place)]
        for part in parts
    ]
    return table(["Reference", "Unit", "Symbol", "Value", "Position"], rows)


def _pins(parts: list[NewPart]) -> str:
    rows = [
        [f"{part.reference}.{pin.number}", pin.name, pin.type, _place(pin.place), pin.side]
        for part in parts
        for pin in part.pins
    ]
    return table(["Pin", "Name", "Type", "Position", "Side"], rows)


def sheet_table(sheets: list[SheetPlace]) -> str:
    """The sheet symbols of a sheet, with their pins."""
    rows = []
    for sheet in sheets:
        pins = "; ".join(f"{name} ({side}) {_place(at)}" for name, side, at in sheet.pins)
        box = f"{_place(sheet.box[:2])} to {_place(sheet.box[2:])}"
        rows.append([sheet.path, sheet.file, box, pins])
    return table(["Sheet", "File", "Box", "Pins with their positions"], rows)


def _nets(nets: list[Net]) -> str:
    rows = []
    for net in nets:
        pins = [f"{pin.reference}.{pin.number}" for pin in net.pins]
        shown = ", ".join(pins[:20]) + (f" and {len(pins) - 20} more" if len(pins) > 20 else "")
        rows.append([net.name, str(len(pins)), shown])
    return table(["Net", "Pins", "All pins of the net"], rows)


@mcp.tool()
async def place_symbols(project: str, symbols: list[SymbolInput], sheet: str = "/") -> str:
    """Place symbols from the libraries on a sheet of the schematic: components, power symbols and
    flags. connect_pins then connects them.

    KiCad takes each symbol from its library (search_library finds it, get_library_symbol gives its
    pins). A power net is a symbol too: power:GND, power:+3V3, and power:PWR_FLAG where a power net
    gets its supply through a connector or a passive part.

    The positions are in mm on the sheet, from the top left corner, with y downwards. The pins must
    be on the grid of 1.27 mm. Use a grid of 2.54 mm for the parts, supply at the top, ground at the
    bottom, signals from left to right, and leave space for the labels and the texts. Without
    rotation and mirror, a symbol is as get_library_symbol shows it. The rotation is
    counterclockwise.

    The tool puts the reference and the value next to the body, on a side with no pin. A power
    symbol, and a symbol with pins on all sides, keeps the places of its library. Look at the result
    with view_schematic. set_symbol_fields then writes other fields, for example MPN.

    The tool refuses, and changes nothing, when: a symbol is not in a library, a reference is in use, a
    position is outside of the page, a pin is not on the grid, a pin would touch an other pin, a
    wire or a label (this would connect them), or the design uses the sheet file more than one time.

    The user can keep the window of the schematic open. When its API is on, the symbols go into that
    window as two steps of Ctrl+Z, and the user saves them. With no window, the tool saves the
    schematic. A schematic in the format of KiCad 10 or older is refused: ask the user if the
    project moves to KiCad 11 (convert_project).

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        symbols: The symbols. symbol: library:name. x, y: the position. reference: for example
            "U3". Without it, the symbol gets the first free number. value: for example "100nF"; for
            a power symbol, it is the name of the net. footprint: library:name; without it, the
            footprint of the library symbol. rotation: 0, 90, 180 or 270. mirror: "x" turns top and
            bottom, "y" turns left and right (after the rotation). unit: the number of the unit.
            Place each unit of a component with the same reference.
        sheet: The path of the sheet, for example "/Power/". get_schematic_info gives the paths.

    Returns:
        The state of the change, the new symbols with their references, and the positions of all
        their pins. The side of a pin is the direction to the outside, for a wire or a label.
    """

    def change(opened: OpenDocument, target: Any) -> str:
        if not symbols:
            raise InputError("Give one or more symbols.")
        if not opened.source.in_window:
            load_libraries(opened.kicad, "symbol")
        new = [
            NewSymbol(
                lib_id=item["symbol"], **{k: value for k, value in item.items() if k != "symbol"}
            )
            for item in symbols
        ]
        parts, warnings = add_symbols(opened.api, target, new)
        text = "".join(f"⚠️ {warning}\n\n" for warning in warnings)
        return f"{text}{_parts(parts)}\n\n{_pins(parts)}"

    return await answer_change(project, sheet, change, "two steps")


@mcp.tool()
async def connect_pins(
    project: str,
    wires: list[list[str | list[float]]] | None = None,
    labels: list[LabelInput] | None = None,
    no_connects: list[str] | None = None,
    sheet: str = "/",
) -> str:
    """Draw wires, labels and no-connect flags on a sheet of the schematic, in one step.

    A place is a pin, for example "U1.14" (the reference and the number, also "#PWR01.1" of a power
    symbol), or a position [x, y] in mm on the grid of 1.27 mm. place_symbols gives the positions of
    the pins, and view_schematic gives them for symbols that are there already.

    A sheet pin has no name here: give its position, from add_schematic_sheet or view_schematic.

    A wire goes through its places with horizontal and vertical parts: give the corners. The end of a
    wire on an other wire makes a branch, and the tool draws the dot. Wires that only cross are not
    connected. Use wires inside of a block, and labels between blocks.

    A wire connects only what you name. The tool refuses it, and changes nothing, when it would touch
    a pin, a label or the end of an other wire on its way. It also refuses to connect two power nets,
    or two nets that have different names already: remove the wrong label or symbol first
    (remove_schematic_items). After the change, the tool compares the netlist of KiCad: the pins of
    each wire are on one net, and no old connection is lost. Else it brings back the old state.

    Read the nets of the answer: they show all pins of each net that the call changed, also the pins
    that a label with the same text connects on an other place. Then run_erc finds pins that have no
    connection.

    The path of the change (an open window, the save, an older format) is as in place_symbols.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        wires: The wires. Each wire is a list of two or more places, for example
            [["U1.17", [99.06, 71.12], "C1.1"], ["U1.2", [101.6, 71.12]]].
        labels: The labels. text: the name of the net. at: a pin, or a position on a wire. kind:
            "global" (the default, the same net on all sheets), "local" (only this sheet) or
            "hierarchical" (the net of the sheet pin with the same name, on the parent sheet). shape:
            the form of a global or a hierarchical label, seen from the net: "input", "output",
            "bidirectional", "tri-state" or "passive" (the default). side: the direction of the text; without it, away
            from the pin or from the end of the wire.
        no_connects: The pins that stay open, for example ["U1.8"]. The ERC then gives no error for
            them.
        sheet: The path of the sheet, for example "/Power/".

    Returns:
        The state of the change, the number of the new items, and the nets with all their pins.
    """

    def change(opened: OpenDocument, target: Any) -> str:
        if not (wires or labels or no_connects):
            raise InputError("Give one or more wires, labels or no_connects.")
        drawn = draw_connections(
            opened.api,
            target,
            wires or [],
            [NewLabel(**item) for item in labels or []],
            no_connects or [],
        )
        counts = [
            count_of(drawn.wires, "wire"),
            count_of(drawn.junctions, "dot"),
            count_of(drawn.labels, "label"),
            count_of(drawn.flags, "no-connect flag"),
        ]
        text = f"New: {', '.join(counts)}."
        if drawn.nets:
            text += f"\n\n{_nets(drawn.nets)}"
        if single := [net.name for net in drawn.nets if len(net.pins) == 1]:
            text += f"\n\n⚠️ Only one pin is on {', '.join(single)}."
        return text

    return await answer_change(project, sheet, change)


@mcp.tool()
async def remove_schematic_items(
    project: str,
    references: list[str] | None = None,
    places: list[list[float]] | None = None,
    sheet: str = "/",
) -> str:
    """Remove components, wires, labels and no-connect flags from a sheet of the schematic.

    Use it to correct your own drawing. Ask the user before you remove an item that you did not
    draw. With no open window, the tool saves the file, and there is no Ctrl+Z.

    A component goes with all its units on the sheet, and its wires stay. A place removes each wire
    that goes through it, and each label and flag at it. KiCad keeps a straight wire as one item,
    also where other wires branch from it: the full wire goes. When two wires cross at the place,
    the two go. A dot goes when its wires do not need it. Power symbols have references too
    ("#PWR01", view_schematic gives them).

    The path of the change (an open window, the save, an older format) is as in place_symbols.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        references: The components, for example ["R3", "#PWR04"].
        places: The positions [x, y] in mm of wires, labels and flags.
        sheet: The path of the sheet, for example "/Power/".

    Returns:
        The state of the change, the removed items, the other pins whose connections changed, and
        the labels that have no wire and no pin now.
    """

    def change(opened: OpenDocument, target: Any) -> str:
        done = remove_items(opened.api, target, references or [], places or [])
        text = "Removed:\n\n" + "\n".join(f"- {item}" for item in done.items)
        if done.pins:
            pins = ", ".join(done.pins[:50])
            more = f" and {len(done.pins) - 50} more" if len(done.pins) > 50 else ""
            text += f"\n\nOther pins with a changed connection: {pins}{more}"
        if done.labels:
            text += f"\n\n⚠️ Labels with no wire and no pin now: {', '.join(done.labels)}."
        return text

    return await answer_change(project, sheet, change)


@mcp.tool()
async def view_schematic(
    project: str,
    sheet: str = "/",
    region: list[float] | None = None,
    pins_of: list[str] | None = None,
    start: int = 1,
) -> list[Image | str] | str:
    """Give a picture of a sheet of the schematic, and the positions of its symbols.

    Use it before you draw, to find a free place, and after you draw, to see the result: texts that
    are above wires or other texts, and symbols that are too near. Look first at the full sheet, then
    at a region of 60 to 120 mm, where the texts are easy to read.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        sheet: The path of the sheet, for example "/Power/". get_schematic_info gives the paths.
        region: The part of the sheet in mm: [left, top, width, height]. Empty: the full page. All
            positions of the schematic tools are from the top left corner of the page, with y
            downwards.
        pins_of: The references of components whose pins you need, for example ["U1", "R3"].
        start: The first row of the list of the symbols.

    Returns:
        The PNG image. A text with the source of the data, the region, the size of the page with the places
        of its frame and its title block, the symbols whose position is in the region, the
        positions of the pins of pins_of, and the sheets below this one with the positions of their pins.
    """

    def draw() -> list[Image | str]:
        found = find_project(project)
        if region is not None and len(region) != 4:
            raise InputError("The region has 4 numbers: left, top, width, height.")
        with open_schematic(found) as opened:
            target = find_sheet(opened.api, sheet)
            png, part = draw_sheet(opened.api, target, Region(*region) if region else None)
            placed = placed_symbols(opened.api)
            symbols = sorted(
                map(part_of, on_sheet(placed, target)),
                key=lambda item: (natural_key(item.reference), item.unit),
            )
            asked = [
                part_of(symbol)
                for reference in pins_of or []
                for symbol in find_placed(placed, target, reference)
            ]
            source = opened.source.text()
            below = sheet_places(opened.api, target)
            places = drawing_sheet_of(opened.api, target)
            page_text = f"{page_of(opened.api, target).text()}. {places.text()}"
        rows = [
            [item.reference, str(item.unit), item.symbol, item.value, _place(item.place)]
            for item in symbols
            if part.left <= item.place[0] / NM <= part.left + part.width
            and part.top <= item.place[1] / NM <= part.top + part.height
        ]
        titles = ["Reference", "Unit", "Symbol", "Value", "Position"]
        corner = ", ".join(number(value) for value in (part.left, part.top))
        text = (
            f"# {found.name}\n\n{source}\n\n- Sheet: {sheet}\n- Region: {number(part.width)} x "
            f"{number(part.height)} mm, the top left corner at {corner}\n- {page_text}\n\n"
            f"{page(titles, rows, len(symbols), 'symbol', start)}"
        )
        if asked:
            text += f"\n\n{_pins(asked)}"
        if below:
            text += f"\n\n{sheet_table(below)}"
        return [Image(data=png, format="png"), text]

    try:
        return await asyncio.to_thread(draw)
    except Exception as error:
        return error_answer(error, "Error drawing the schematic")
