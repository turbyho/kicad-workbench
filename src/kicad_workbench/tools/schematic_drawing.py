"""The tools that draw a schematic: new symbols, their connections, the removal and the picture."""

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal, Required, TypedDict

from fastmcp.utilities.types import Image
from pydantic import ConfigDict, Field, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_picture import read_region
from ..utils.board_reader import number
from ..utils.component_edit import placed_symbols
from ..utils.connection_drawing import NewLabel, draw_connections
from ..utils.counts import count_of, some_of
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
from ..utils.symbol_replacement import Replaced
from ..utils.symbol_replacement import replace_symbol as replace_part
from ..utils.symbol_update import Updated, library_items, update_from_library
from ..utils.tables import page, table
from ..utils.tool_errors import error_answer
from ..utils.tool_inputs import Point, RegionInput


@with_config(ConfigDict(extra="forbid"))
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
    unit: Annotated[int, Field(ge=1)]


@with_config(ConfigDict(extra="forbid"))
class LabelInput(TypedDict, total=False):
    """A label to draw."""

    text: Required[str]
    at: Required[str | Point]
    kind: Literal["global", "local", "hierarchical"]
    shape: Literal["input", "output", "bidirectional", "tri-state", "passive"]
    side: Literal["left", "right", "top", "bottom"]


def _change(
    project: str,
    sheet: str | None,
    change: Callable[[OpenDocument, Any], str],
    steps: str = "one step",
) -> str:
    """Do a change on a sheet, save it when no window has the schematic open, and give the text."""
    found = find_project(project)
    with edit_schematic(found) as opened:
        text = change(opened, None if sheet is None else find_sheet(opened.api, sheet))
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
    project: str,
    sheet: str | None,
    change: Callable[[OpenDocument, Any], str],
    steps: str = "one step",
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
        rows.append([net.name, str(len(pins)), some_of(pins, 20)])
    return table(["Net", "Pins", "All pins of the net"], rows)


@mcp.tool(output_schema=None)
async def place_symbols(project: str, symbols: list[SymbolInput], sheet: str = "/") -> str:
    """Place components, power symbols and flags from the libraries on a sheet of the schematic.

    The answer gives the positions of the pins for connect_pins. A power net is a symbol too:
    power:GND, power:+3V3, and power:PWR_FLAG where a supply comes from a connector or a passive
    part. Use a grid of 2.54 mm (the pins must be on 1.27 mm): supplies at the top, grounds at the
    bottom, signals from left to right, with room for labels. No pin can touch an other pin, a wire
    or a label: connect them with connect_pins. Then look at view_schematic.

    Args:
        project: The project folder, or a file of the project.
        symbols: symbol: library:name (search_library). x, y in mm. reference: default the next
            free number. value: "100nF"; for a power symbol the net. footprint: library:name.
            Default of the two: that of the library. rotation: 0, 90, 180, 270. mirror: "x"
            turns top and bottom, "y" left and right. unit: place each unit with the same
            reference.
        sheet: The path of the sheet, for example "/Power/".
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


@mcp.tool(output_schema=None)
async def connect_pins(
    project: str,
    wires: list[list[str | Point]] | None = None,
    labels: list[LabelInput] | None = None,
    no_connects: list[str] | None = None,
    sheet: str = "/",
) -> str:
    """Draw wires, labels and no-connect flags on a sheet of the schematic.

    A place is a pin ("U1.14", "#PWR01.1") or [x, y] on the grid of 1.27 mm. Give a pin by its
    name, not by its position. A wire has horizontal and vertical parts: give its corners. Its end on
    an other wire makes a branch; wires that only cross are not connected. Use wires in a block,
    and labels between blocks. The tool refuses a wire that touches something that you did not
    name. Read the nets of the answer, then run_erc.

    Args:
        project: The project folder, or a file of the project.
        wires: Lists of two or more places, for example [["U1.17", [99.06, 71.12], "C1.1"]].
        labels: text: the net. at: a pin or a position on a wire. kind: "global" (default,
            all sheets), "local" (this sheet) or "hierarchical" (the sheet pin with this
            name). shape: "input", "output", "bidirectional", "tri-state", "passive"
            (default). side: the direction of the text.
        no_connects: Pins that stay open, for example ["U1.8"].
        sheet: The path of the sheet, for example "/Power/".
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


@mcp.tool(output_schema=None)
async def remove_schematic_items(
    project: str,
    references: list[str] | None = None,
    places: list[Point] | None = None,
    sheet: str = "/",
) -> str:
    """Remove components, wires, labels and no-connect flags from a sheet of the schematic.

    The wires of a component stay. A place removes each full straight wire that goes through it,
    also with branches, and each label and flag at it.

    Args:
        project: The project folder, or a file of the project.
        references: For example ["R3", "#PWR04"].
        places: Positions [x, y] of wires, labels and flags.
        sheet: The path of the sheet, for example "/Power/".
    """

    def change(opened: OpenDocument, target: Any) -> str:
        done = remove_items(opened.api, target, references or [], places or [])
        text = "Removed:\n\n" + "\n".join(f"- {item}" for item in done.items)
        if done.pins:
            text += f"\n\nOther pins with a changed connection: {some_of(done.pins, 50)}"
        if done.labels:
            text += f"\n\n⚠️ Labels with no wire and no pin now: {', '.join(done.labels)}."
        return text

    return await answer_change(project, sheet, change)


def _replaced_text(reference: str, lib_id: str, done: Replaced) -> str:
    rows = [
        [f"{old.number} {old.name}".strip(), f"{new.number} {new.name}".strip(), net]
        for old, new, net in done.pins
    ]
    parts = [
        f"{reference}: {done.old_symbol} → {lib_id}, with {count_of(done.wires, 'short wire')}.",
        table(["Old pin", "New pin", "Net"], rows),
        "The nets of all other pins are the same as before. Compare the pins with the datasheet of "
        "the new part.",
    ]
    if done.open_pins:
        pins = ", ".join(
            f"{reference}.{pin.number} {pin.name} ({pin.type}) at {_place(pin.place)}"
            for pin in done.open_pins
        )
        parts.append(f"⚠️ New pins with no connection: {pins}. Connect them with connect_pins.")
    if done.no_pad:
        parts.append(
            f"⚠️ These pins are not in the netlist, because the footprint has no pad for them: "
            f"{', '.join(done.no_pad)}."
        )
    if done.fields:
        parts.append(table(["Field", "Before", "After"], [list(row) for row in done.fields]))
    if done.kept:
        fields = ", ".join(f"{name} = {text}" for name, text in done.kept.items())
        parts.append(
            f"⚠️ These fields are still those of the old part: {fields}. Correct them with "
            "set_symbol_fields."
        )
    if done.variants:
        parts.append(
            f"⚠️ These variants have own fields for {reference}: {', '.join(done.variants)}. Look at "
            "them with get_component."
        )
    return "\n\n".join(parts)


def _updated_text(done: Updated) -> str:
    parts = []
    if done.symbols:
        rows = [f"- {name}: {some_of(items, 20)}" for name, items in done.symbols.items()]
        parts.append("The symbols have the definition of the library:\n\n" + "\n".join(rows))
    if done.same:
        parts.append(f"No difference to the library: {', '.join(done.same)}.")
    if done.numbers:
        rows = [f"- {old} is now pin {number}" for old, number in done.numbers]
        parts.append("Pins with a new number at the same place:\n\n" + "\n".join(rows))
    if done.lost:
        parts.append(
            f"⚠️ No pin is now at the place of these pins, which had a connection: "
            f"{some_of(done.lost, 30)}. Look at the sheet, and draw the wires again."
        )
    if done.new:
        rows = [f"- {pin}: {net or 'no net'}" for pin, net in done.new[:30]]
        parts.append("⚠️ Pins at a new place, with their nets:\n\n" + "\n".join(rows))
    if done.no_pad:
        parts.append(
            f"⚠️ The footprint has no pad for {some_of(done.no_pad, 30)}. Give the component an other "
            "footprint, or correct the numbers."
        )
    if done.symbols and not (done.lost or done.new or done.no_pad):
        parts.append("Each pin has the same connections as before.")
    if done.copies:
        parts.append(
            f"⚠️ {some_of(done.copies, 20)}: these components have an own, different copy of a symbol "
            "in the schematic. The tool did not change them: only the file tells the library of a copy. "
            "Ask the user to save the schematic, then call the tool again."
        )
    if done.inexact:
        parts.append(
            f"⚠️ {', '.join(done.inexact)}: the API of KiCad loses a detail of the drawing (a double "
            "point of a line, or the mark of the De Morgan shape). The pins are correct, but run_erc "
            'can show "lib_symbol_mismatch". The user can remove it in the schematic editor with '
            '"Update Symbols from Library".'
        )
    if done.fields:
        rows = [[name, text, some_of(items, 10)] for name, text, items in done.fields]
        parts.append(
            "The fields of the components stay. These are different in the library "
            "(set_symbol_fields changes them):\n\n"
            + table(["Field", "Text in the library", "Components with an other text"], rows)
        )
    return "\n\n".join(parts)


@mcp.tool(output_schema=None)
async def update_symbols_from_library(
    project: str, symbols: Annotated[list[str], Field(min_length=1)]
) -> str:
    """Give the placed components the changed symbols of their library.

    The wires, the fields and the footprints on the board stay. The answer tells the pins whose
    place changed. For an other symbol, use replace_symbol.

    Args:
        project: The project folder, or a file of the project.
        symbols: Library IDs, for example ["own:TPS7A02"]. All components with them change.
    """

    def change(opened: OpenDocument, _: Any) -> str:
        found = find_project(project)
        items = library_items(found, list(dict.fromkeys(symbols)))
        if not opened.source.in_window:
            load_libraries(opened.kicad, "symbol")
        done = update_from_library(found, opened.api, items)
        text = _updated_text(done)
        if not done.symbols:
            raise InputError(f"Nothing changed. {text}")
        return text

    return await answer_change(project, None, change, "two steps")


@mcp.tool(output_schema=None)
async def replace_symbol(
    project: str,
    reference: str,
    symbol: str,
    value: str = "",
    footprint: str = "",
    pins: dict[str, str] | None = None,
) -> str:
    """Give a component an other library symbol, for a part with other pins. The wires, the
    reference and the place on the board stay.

    The tool connects each new pin to the net of the old pin with the same name, and draws short
    wires where the pins have an other place. When a name is not there, it asks for pins and
    changes nothing. Then look at view_schematic, and call run_erc and update_board_from_schematic.

    Args:
        project: The project folder, or a file of the project.
        reference: For example "U3".
        symbol: library:name (search_library).
        value: Default: the old value, or the value of the new symbol when the old value was that
            of the old symbol.
        footprint: library:name. Default: that of the new symbol, or the old one.
        pins: The new pin for an old pin whose name is different, by their numbers from the two
            datasheets, for example {"1": "3"}.
    """

    def change(opened: OpenDocument, _: Any) -> str:
        if not opened.source.in_window:
            load_libraries(opened.kicad, "symbol")
        done = replace_part(opened.api, reference, symbol, value, footprint, pins)
        return _replaced_text(reference, symbol, done)

    return await answer_change(project, None, change)


@mcp.tool(output_schema=None)
async def view_schematic(
    project: str,
    sheet: str = "/",
    region: RegionInput | None = None,
    pins_of: list[str] | None = None,
    start: int = 1,
) -> list[Image | str] | str:
    """Give a picture of a sheet of the schematic, and the positions of its symbols.

    Use it to find a free place before you draw, and to see the result after it. Look at the full
    sheet first, then at regions of 60 to 120 mm.

    Args:
        project: The project folder, or a file of the project.
        sheet: The path of the sheet, for example "/Power/".
        region: [left, top, width, height] in mm. Default: the full page.
        pins_of: References whose pin positions you need, for example ["U1", "R3"].
        start: The first row of the list of the symbols.
    """

    def draw() -> list[Image | str]:
        found = find_project(project)
        with open_schematic(found) as opened:
            target = find_sheet(opened.api, sheet)
            png, part = draw_sheet(opened.api, target, read_region(region))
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
