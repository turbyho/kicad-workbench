"""The tools for the hierarchy of a schematic: a new sheet, and new pins of a sheet."""

from typing import Any, Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from ..server import mcp
from ..utils.documents import find_project
from ..utils.new_sheet import NewPin, NewSheet, add_pins, add_sheet
from ..utils.session import OpenDocument
from .schematic_drawing import answer_change, sheet_table

NEXT = (
    "Each pin needs a hierarchical label with the same name in the sheet {path}: draw it with "
    'connect_pins (kind "hierarchical").'
)


@with_config(ConfigDict(extra="forbid"))
class SheetPinInput(TypedDict, total=False):
    """A pin of a sheet."""

    name: Required[str]
    side: Literal["left", "right", "top", "bottom"]
    shape: Literal["input", "output", "bidirectional", "tri-state", "passive"]


@mcp.tool(output_schema=None)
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

    One sheet with blocks in frames is easier to read: use more sheets only when the user wants
    them, or when a larger page is not sufficient. In the new sheet, a hierarchical label with the
    name of a sheet pin continues its net. Global labels and power symbols need no pin.

    Args:
        project: The project folder, or a file of the project.
        name: For example "Power supply". It is a part of the net names.
        x: The left edge of the sheet symbol in mm, on the grid of 1.27 mm.
        y: The top edge in mm.
        pins: name; side: "left" (default, inputs), "right" (outputs), "top", "bottom";
            shape: "input", "output", "bidirectional", "tri-state", "passive" (default),
            seen from the sheet.
        width: In mm. 0: from the pins.
        height: In mm. 0: from the pins.
        file: Default: from the name.
        sheet: The path of the parent sheet, for example "/".
    """
    found = [NewPin(**pin) for pin in pins or []]

    def change(opened: OpenDocument, target: Any) -> str:
        new = NewSheet(name, x, y, width, height, file, found)
        place = add_sheet(find_project(project), opened, target, new)
        text = sheet_table([place])
        return f"{text}\n\n{NEXT.format(path=place.path)}" if found else text

    return await answer_change(project, sheet, change)


@mcp.tool(output_schema=None)
async def add_sheet_pins(project: str, sheet: str, pins: list[SheetPinInput]) -> str:
    """Add pins to the symbol of a sheet, for more signals into the sheet.

    Args:
        project: The project folder, or a file of the project.
        sheet: The path of the sheet that gets the pins, for example "/Power/", not of its
            parent.
        pins: The pins, as in add_schematic_sheet.
    """
    found = [NewPin(**pin) for pin in pins]

    def change(opened: OpenDocument, target: Any) -> str:
        place = add_pins(opened.api, sheet, found)
        return f"{sheet_table([place])}\n\n{NEXT.format(path=place.path)}"

    return await answer_change(project, sheet, change)
