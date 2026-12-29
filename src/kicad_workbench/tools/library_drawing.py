"""The tools that draw a new symbol or a new footprint into a library of the project."""

import asyncio
from typing import Any, Literal, Required, TypedDict

from fastmcp.utilities.types import Image
from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import number
from ..utils.documents import find_any_project
from ..utils.footprint_drawing import (
    NewFootprint,
    NewPad,
    PasteOpenings,
    check_footprint,
    extent,
    footprint_text,
    repeated,
    smallest_gap,
)
from ..utils.library_edit import add_item, check_name
from ..utils.library_reader import open_libraries, project_file
from ..utils.symbol_drawing import NewPin, NewSymbol, check_symbol, symbol_text
from ..utils.tool_errors import error_answer
from .library import compared, footprint_answer, pictures, symbol_answer, written_text


@with_config(ConfigDict(extra="forbid"))
class PinInput(TypedDict, total=False):
    """A pin of a new symbol."""

    number: Required[str]
    name: Required[str]
    type: Required[
        Literal[
            "input",
            "output",
            "bidirectional",
            "tri_state",
            "passive",
            "free",
            "unspecified",
            "power_in",
            "power_out",
            "open_collector",
            "open_emitter",
            "no_connect",
        ]
    ]
    side: Required[Literal["left", "right", "top", "bottom"]]
    unit: int
    shape: Literal["line", "inverted", "clock", "inverted_clock"]
    hidden: bool
    gap: bool


@with_config(ConfigDict(extra="forbid"))
class OpeningsInput(TypedDict, total=False):
    """A grid of equal openings for the solder paste in one pad. All sizes are in mm."""

    columns: Required[int]
    rows: Required[int]
    width: Required[float]
    height: Required[float]
    dx: float
    dy: float


@with_config(ConfigDict(extra="forbid"))
class PadInput(TypedDict, total=False):
    """A pad, or a row of equal pads, of a new footprint. All sizes are in mm."""

    number: Required[str]
    x: Required[float]
    y: Required[float]
    width: Required[float]
    height: Required[float]
    shape: Literal["roundrect", "rect", "circle", "oval"]
    rotation: float
    drill: float | list[float]
    plated: bool
    paste: float
    paste_openings: OpeningsInput
    count: int
    dx: float
    dy: float


@mcp.tool()
async def create_symbol(
    project: str,
    library: str,
    name: str,
    reference: str,
    pins: list[PinInput],
    description: str,
    datasheet: str = "",
    footprint: str = "",
    keywords: str = "",
    footprint_filters: list[str] | None = None,
    replace: bool = False,
) -> list[Image | str] | str:
    """Draw a new symbol from the datasheet of a part, into a library of the project.

    First look if a library has the part (search_library): then copy it (copy_to_project_library).
    For a new symbol, read each pin from the page image of the datasheet, not from its text: the
    number, the name and the type, for the correct package. Do not guess a pin. After the call,
    compare the table of the answer with the datasheet again, pin by pin, and show the user the
    picture.

    The tool draws a rectangle with the pins on its sides, on the grid of 2.54 mm. Good order: the
    supplies at the top, the grounds at the bottom, the inputs at the left, the outputs at the
    right, and the pins of one interface together with a gap before them. A part with many pins
    can have more than one unit, for example one unit for the supplies.

    KiCad writes the library. The open windows and the refused cases are as with
    copy_to_project_library.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        library: The library of the project. The tool makes a new one in the project folder.
        name: The name of the symbol, usually the part number. It is also the Value.
        reference: The letters of the reference, for example "U", "J" or "Q".
        pins: The pins, for each side from the top to the bottom or from the left to the right:
            {"number": "1", "name": "VDD", "type": "power_in", "side": "top"}. Optional: unit
            (from 1), shape ("inverted", "clock", "inverted_clock"), hidden, gap (one free place
            before the pin). Write an inverted signal as "~{RESET}". A supply pin is "power_in", also
            a ground. A pin that must stay open is "no_connect", a pin with no inner connection
            "free". One pin for more than one pad has the number "[5,9,12-14]": use it for the
            grounds and the supplies that have the same name.
        description: What the part is, for the search, with its package, for example "500mA
            low-dropout regulator, 3.3V, SOT-23-5".
        datasheet: The URL of the datasheet.
        footprint: The library ID of the default footprint. The answer compares its pads with the
            pins.
        keywords: Words for the search.
        footprint_filters: Patterns for the choice of a footprint, for example ["SOIC*3.9x4.9mm*"].
        replace: True replaces a symbol with the same name. Ask the user before you replace a symbol
            that is not from this work.

    Returns:
        The picture of each unit (up to four), the fields and the pins as KiCad reads them from the
        library, and the comparison with the pads of the footprint.
    """

    def create() -> list[Image | str]:
        found = find_any_project(project)
        symbol = NewSymbol(
            name=name,
            reference=reference,
            pins=[NewPin(**pin) for pin in pins],
            description=description,
            datasheet=datasheet,
            footprint=footprint,
            keywords=keywords,
            filters=tuple(footprint_filters or ()),
        )
        check_name(name, "name of a symbol")
        check_symbol(symbol)
        written = add_item(found, "symbol", library, name, symbol_text(symbol), replace)
        check = ""
        if footprint:
            with open_libraries(project_file(found), "footprint") as kicad:
                check = f"\n\n{compared(kicad, written.item)}"
        text = f"{written_text(written, 'New symbol')}\n\n{symbol_answer(written.item)}{check}"
        text += "\n\nCompare each pin with the pin table of the datasheet."
        return [*pictures("symbol", written.target.path, name, written.item.units), text]

    try:
        return await asyncio.to_thread(create)
    except Exception as error:
        return error_answer(error, "Error drawing the symbol")


def _pads(rows: list[PadInput]) -> list[NewPad]:
    pads = []
    for row in rows:
        values: dict[str, Any] = dict(row)
        if openings := values.pop("paste_openings", None):
            values["openings"] = PasteOpenings(**openings)
        count, dx, dy = values.pop("count", 1), values.pop("dx", 0), values.pop("dy", 0)
        drill = values.pop("drill", None)
        if drill is not None:
            values["drill"] = tuple(drill) if isinstance(drill, list) else (drill,)
            if len(values["drill"]) not in (1, 2):
                raise InputError("A drill has one size, or two sizes for a slot.")
            values.setdefault("shape", "oval" if len(values["drill"]) == 2 else "circle")
        pads += repeated(NewPad(**values), count, dx, dy)
    return pads


def _dimensions(footprint: NewFootprint) -> str:
    """The dimensions that the drawing of a datasheet gives."""
    left, top, right, bottom = extent(footprint.pads)
    text = (
        "Dimensions to compare with the drawing (mm):\n"
        f"- Over all pads: {number(right - left)} x {number(bottom - top)}\n"
        f"- Body: {number(footprint.body[0])} x {number(footprint.body[1])}"
    )
    if nearest := smallest_gap(footprint.pads):
        distance, one, two = nearest
        text += f"\n- Smallest distance between two pads: {number(distance)} ({one} and {two})"
        if distance < 0.1:
            text += " ⚠️ This is less than most manufacturers can make."
    if footprint.mask_margin is not None:
        text += f"\n- Solder mask opening: {number(footprint.mask_margin)} larger on each side"
    parts = [(pad.number, round(100 * pad.paste_part())) for pad in footprint.pads if not pad.drill]
    less = {part: [name for name, other in parts if other == part] for _, part in parts}
    for part, names in less.items():
        if part < 100:
            text += f"\n- Solder paste on {part} % of the area: {', '.join(names)}"
    return text


@mcp.tool()
async def create_footprint(
    project: str,
    library: str,
    name: str,
    pads: list[PadInput],
    body: list[float],
    description: str,
    keywords: str = "",
    courtyard: float | None = None,
    mask_margin: float | None = None,
    model: str = "",
    replace: bool = False,
) -> list[Image | str] | str:
    """Draw a new footprint from the datasheet of a part, into a library of the project.

    First look if a library has the package (search_library): most standard packages are there. For a
    new footprint, use the recommended land pattern of the datasheet. Read each dimension from the
    page image, not from its text. The drawing must be the top view: the bottom view has the pads
    mirrored. When the datasheet has no land pattern, or a dimension is not clear, ask the user. Do
    not guess: a wrong footprint makes the board useless. After the call, compare the dimensions of
    the answer with the drawing again, and show the user the picture.

    The tool draws the pads as you give them, and it adds the outline of the body on the fabrication
    layer (with a cut corner at pad 1), the silkscreen with a distance to the pads and a dot at pad
    1, and the courtyard.

    KiCad writes the library. The open windows and the refused cases are as with
    copy_to_project_library.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        library: The library of the project. The tool makes a new one in the project folder.
        name: The name of the footprint, for example "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm".
        pads: The pads. x and y are the center in mm from the center of the body, Y downwards:
            {"number": "1", "x": -2.7, "y": -1.905, "width": 1.5, "height": 0.6}. A row of equal
            pads: add count and the step dx or dy, and the number increases by one, for example
            {"number": "1", ..., "count": 4, "dy": 1.27}. A negative step is possible. Optional:
            shape ("roundrect" is the default of an SMD pad, "circle" of a pad with a drill),
            rotation in degrees, drill (a diameter, or [width, height] for a slot), plated: false
            for a hole with no copper (number ""), paste (the part of the area that gets solder
            paste, from 0 to 1; for an exposed pad 0.5 to 0.8, as the datasheet tells).
            paste_openings, when the datasheet shows more than one opening in a pad: {"columns": 2,
            "rows": 2, "width": 0.58, "height": 0.72, "dx": 0.86, "dy": 1.0}. dx and dy are the
            distances of the centers. The directions are as the width and the height of the pad:
            a pad that is turned by exchanged sizes needs exchanged openings too.
        body: The width and the height of the body in mm.
        description: The package and its dimensions, and the source (document and page).
        keywords: Words for the search.
        courtyard: The distance of the courtyard to the pads and the body in mm. The rules of the
            KiCad libraries: 0.25 (0.15 for a body smaller than 1.5 mm), this is the default. Give
            0.5 for a connector, a crystal or a canned capacitor, and 1 for a BGA.
        mask_margin: How much the opening of the solder mask is larger than the pad, on each side,
            when the datasheet gives it. Empty: the rule of the board.
        model: The path of a 3D model, for example "${KIPRJMOD}/lib/part.step".
        replace: True replaces a footprint with the same name. Ask the user before you replace a
            footprint that is not from this work.

    Returns:
        The picture, the dimensions to compare, and the pads as KiCad reads them from the library.
    """

    def create() -> list[Image | str]:
        found = find_any_project(project)
        if len(body) != 2:
            raise InputError("The body has 2 numbers: width, height.")
        footprint = NewFootprint(
            name=name,
            pads=_pads(pads),
            body=(body[0], body[1]),
            description=description,
            keywords=keywords,
            courtyard=courtyard,
            model=model,
            mask_margin=mask_margin,
        )
        check_name(name, "name of a footprint")
        check_footprint(footprint)
        written = add_item(found, "footprint", library, name, footprint_text(footprint), replace)
        text = (
            f"{written_text(written, 'New footprint')}\n\n{_dimensions(footprint)}\n\n"
            f"{footprint_answer(written.item)}\n\nCompare the pads with the land pattern of the "
            "datasheet, also the place of pad 1 in the top view."
        )
        return [*pictures("footprint", written.target.path, name), text]

    try:
        return await asyncio.to_thread(create)
    except Exception as error:
        return error_answer(error, "Error drawing the footprint")
