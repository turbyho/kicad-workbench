"""The tools for the hierarchy of a schematic: a new sheet, and new pins of a sheet."""

from typing import Any, Literal, Required, TypedDict

from ..server import mcp
from ..utils.documents import find_project
from ..utils.new_sheet import NewPin, NewSheet, add_pins, add_sheet
from ..utils.session import OpenDocument
from .schematic_drawing import answer_change, sheet_table

NEXT = (
    "Each pin needs a hierarchical label with the same name in the sheet {path}: draw it with "
    'connect_pins (kind "hierarchical").'
)


class SheetPinInput(TypedDict, total=False):
    """A pin of a sheet."""

    name: Required[str]
    side: Literal["left", "right", "top", "bottom"]
    shape: Literal["input", "output", "bidirectional", "tri-state", "passive"]


@mcp.tool()
async def add_schematic_sheet(
    project: str,
    name: str,
    x: float,
    y: float,
    pins: list[SheetPinInput] | None = None,
    width: float = 0,
    height: float = 0,
    file: str = "",
    sheet: str = "/",
) -> str:
    """Add a new, empty sheet below a sheet of the schematic, with its symbol and its pins.

    Use more sheets only when one page is not sufficient, or when the user wants them: one sheet with
    blocks in frames is easier to read. A larger page (set_page_format) is an other solution. Ask the
    user before you divide a schematic that is there already.

    A signal goes into the sheet through a sheet pin: outside, wires or labels connect to the pin on
    the edge of the sheet symbol. Inside, a hierarchical label with the same name continues the net.
    Global labels and power symbols (GND) are the same net on all sheets, and need no pin.

    The steps: this tool, then place_symbols, connect_pins and the other tools with the path of the new
    sheet, then run_erc: it finds a pin with no label, and a label with no pin.

    The tool refuses, and changes nothing, when: the parent sheet has a sheet with this name, the file
    is there already (KiCad would write over it), the place is not free or is outside of the page, a
    pin would touch an item, or the design uses the parent sheet more than one time.

    The user can keep the window of the schematic open. When its API is on, the sheet goes into that
    window as one step of Ctrl+Z, and KiCad makes its file when the user saves. With no window, the
    tool saves the schematic. A schematic in the format of KiCad 10 or older is refused: ask the user if
    the project moves to KiCad 11 (convert_project).

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        name: The name of the sheet, for example "Power supply". It is a part of the net names.
        x: The left edge of the sheet symbol in mm, on the grid of 1.27 mm.
        y: The top edge in mm. The name is above it, and the file name is below the symbol.
        pins: The pins. name: the name of the net in the sheet. side: "left" (the default, for
            inputs), "right" (for outputs), "top" or "bottom". shape: "input", "output",
            "bidirectional", "tri-state" or "passive" (the default), seen from the sheet. The pins
            of a side are in the sequence of the list, 2.54 mm apart.
        width: The width in mm. 0: from the pins.
        height: The height in mm. 0: from the pins.
        file: The name of the new file, for example "power.kicad_sch". Empty: from the name.
        sheet: The path of the parent sheet, for example "/" or "/Power/".

    Returns:
        The state of the change, the path of the new sheet, its box and the positions of its pins.
    """
    found = [NewPin(**pin) for pin in pins or []]

    def change(opened: OpenDocument, target: Any) -> str:
        new = NewSheet(name, x, y, width, height, file, found)
        place = add_sheet(find_project(project), opened, target, new)
        text = sheet_table([place])
        return f"{text}\n\n{NEXT.format(path=place.path)}" if found else text

    return await answer_change(project, sheet, change)


@mcp.tool()
async def add_sheet_pins(project: str, sheet: str, pins: list[SheetPinInput]) -> str:
    """Add pins to the symbol of a sheet that is there already, for more signals into the sheet.

    A pin gets the first free place on its side, 2.54 mm from the next one. The tool refuses, and
    changes nothing, when the side is full, when the sheet has a pin with this name, or when the pin
    would touch an item. The old pins and their wires stay.

    The path of the change (an open window, the save, an older format) is as in add_schematic_sheet.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        sheet: The path of the sheet that gets the pins, for example "/Power/", not of its parent.
        pins: The pins, as in add_schematic_sheet.

    Returns:
        The state of the change, and the positions of all pins of the sheet.
    """
    found = [NewPin(**pin) for pin in pins]

    def change(opened: OpenDocument, target: Any) -> str:
        place = add_pins(opened.api, sheet, found)
        return f"{sheet_table([place])}\n\n{NEXT.format(path=place.path)}"

    return await answer_change(project, sheet, change)
