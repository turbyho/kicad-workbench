"""The tools that draw a new symbol or a new footprint into a library of the project, or change one."""

import asyncio
from typing import Any, Literal, Required, TypedDict

from fastmcp.utilities.types import Image
from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import number
from ..utils.counts import some_of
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
from ..utils.footprint_editing import PadChange, edit_footprint, pad_warnings
from ..utils.library_arrangement import users_of
from ..utils.library_edit import add_item, check_name
from ..utils.library_reader import open_libraries, project_file, split_id
from ..utils.symbol_drawing import NewPin, NewSymbol, check_symbol, symbol_text
from ..utils.symbol_editing import PinChange, SymbolChange, edit_symbol
from ..utils.tool_errors import error_answer
from ..utils.tool_inputs import Point
from .library import (
    compared,
    footprint_answer,
    pictures,
    symbol_answer,
    with_pictures,
    written_text,
)

PinType = Literal[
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
PinShape = Literal["line", "inverted", "clock", "inverted_clock"]


@with_config(ConfigDict(extra="forbid"))
class PinInput(TypedDict, total=False):
    """A pin of a new symbol."""

    number: Required[str]
    name: Required[str]
    type: Required[PinType]
    side: Required[Literal["left", "right", "top", "bottom"]]
    unit: int
    shape: PinShape
    hidden: bool
    gap: bool


@with_config(ConfigDict(extra="forbid"))
class PinChangeInput(TypedDict, total=False):
    """The new values of a pin."""

    number: str
    name: str
    type: PinType
    shape: PinShape
    hidden: bool


@with_config(ConfigDict(extra="forbid"))
class PadChangeInput(TypedDict, total=False):
    """The new values of a pad. All sizes are in mm."""

    number: str
    x: float
    y: float
    width: float
    height: float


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
    drill: float | Point
    plated: bool
    paste: float
    paste_openings: OpeningsInput
    count: int
    dx: float
    dy: float


@mcp.tool(output_schema=None)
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
    """Draw a new symbol from a datasheet into a library of the project.

    Use search_library first. Read each pin from the page image of the datasheet for the correct
    package, and compare the answer with it again. Order: supplies at the top, grounds at the
    bottom, inputs at the left, outputs at the right.

    Args:
        project: The project folder, or a file of the project.
        library: The library of the project. The tool makes a new one.
        name: Usually the part number. It is also the Value.
        reference: The letters, for example "U".
        pins: For each side in sequence: {"number": "1", "name": "VDD", "type": "power_in",
            "side": "top"}. Optional: unit, shape ("inverted", "clock", "inverted_clock"),
            hidden, gap (a free place before the pin). An inverted signal is "~{RESET}".
            Supplies and grounds are "power_in"; a pin that must stay open is "no_connect",
            one with no inner connection "free". One pin for more pads: "[5,9,12-14]".
        description: The part and its package.
        datasheet: The URL.
        footprint: The library ID. The answer compares its pads with the pins.
        keywords: Words for the search.
        footprint_filters: For example ["SOIC*3.9x4.9mm*"].
        replace: Replace the symbol with this name. Ask the user when it is not from your
            work.
    """

    def create() -> list[Image | str] | str:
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
        return with_pictures(
            pictures("symbol", written.target.path, name, written.item.units), text
        )

    try:
        return await asyncio.to_thread(create)
    except Exception as error:
        return error_answer(error, "Error drawing the symbol")


@mcp.tool(output_schema=None)
async def change_library_symbol(
    project: str,
    lib_id: str,
    pins: dict[str, PinChangeInput] | None = None,
    remove_pins: list[str] | None = None,
    fields: dict[str, str] | None = None,
    keywords: str | None = None,
    footprint_filters: list[str] | None = None,
) -> list[Image | str] | str:
    """Change the pins or the fields of a symbol in a library of the project.

    Read the pins from the page image of the datasheet. Placed components keep the old symbol: the
    answer names them. For new pins or an other drawing, use create_symbol with replace.

    Args:
        project: The project folder, or a file of the project.
        lib_id: For example "own:TPS7A02". For a symbol of KiCad, call copy_to_project_library
            first.
        pins: The new values by the old number, for example {"3": {"name": "EN", "type":
            "input"}}. Also number, shape, hidden, as in create_symbol.
        remove_pins: The numbers of pins.
        fields: For example {"Description": "...", "Datasheet": "...", "Footprint": "..."}. A
            name that is not there makes a new hidden field.
        keywords: Words for the search.
        footprint_filters: All filters of the symbol.
    """

    def edit() -> list[Image | str] | str:
        found = find_any_project(project)
        library, name = split_id(lib_id)
        change = SymbolChange(
            pins={number: PinChange(**values) for number, values in (pins or {}).items()},
            removed=tuple(remove_pins or ()),
            fields=fields or {},
            keywords=keywords,
            filters=None if footprint_filters is None else tuple(footprint_filters),
        )
        # Before the change: an error here must not hide a change that is done.
        users = users_of(found, "symbol", library)
        done = edit_symbol(found, lib_id, change)
        symbol = done.written.item
        text = f"{written_text(done.written, 'Changed')}\n\n{symbol_answer(symbol)}"
        if symbol.fields["Footprint"]:
            with open_libraries(project_file(found), "footprint") as kicad:
                text += f"\n\n{compared(kicad, symbol)}"
        changed = [name]
        if (pins or remove_pins) and done.derived:
            changed += done.derived
            text += f"\n\nThe derived symbols have the same pins: {', '.join(done.derived)}."
        if used := [item for item in changed if item in users]:
            rows = "\n".join(f"- {item}: {some_of(users[item], 20)}" for item in used)
            text += (
                "\n\n⚠️ These components still have the old symbol. update_symbols_from_library gives "
                f"them the new one.\n\n{rows}"
            )
        return with_pictures(pictures("symbol", done.written.target.path, name, symbol.units), text)

    try:
        return await asyncio.to_thread(edit)
    except Exception as error:
        return error_answer(error, "Error changing the symbol")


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


@mcp.tool(output_schema=None)
async def create_footprint(
    project: str,
    library: str,
    name: str,
    pads: list[PadInput],
    body: Point,
    description: str,
    keywords: str = "",
    courtyard: float | None = None,
    mask_margin: float | None = None,
    model: str = "",
    replace: bool = False,
) -> list[Image | str] | str:
    """Draw a new footprint from a datasheet into a library of the project.

    Use search_library first. Read the recommended land pattern from the page image of the
    datasheet, in the top view. When a dimension is not clear, ask the user. Compare the answer
    with the drawing again. The tool adds the body outline, the silkscreen, the mark of pad 1 and
    the courtyard.

    Args:
        project: The project folder, or a file of the project.
        library: The library of the project. The tool makes a new one.
        name: For example "QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm".
        pads: Centers in mm from the center of the body, Y downwards: {"number": "1", "x":
            -2.7, "y": -1.905, "width": 1.5, "height": 0.6}. A row: add count and dx or dy;
            the number increases. Optional: shape, rotation, drill (diameter, or [width,
            height] of a slot), plated (false: a hole with no copper, number ""), paste (the
            part of the area with paste, 0 to 1), paste_openings {"columns": 2, "rows": 2,
            "width": 0.58, "height": 0.72, "dx": 0.86, "dy": 1.0} (dx, dy: distances of the
            centers).
        body: [width, height] in mm.
        description: The package, its dimensions, and the source (document and page).
        keywords: Words for the search.
        courtyard: The distance to the pads and the body in mm. Default 0.25, or 0.15
            for a body below 1.5 mm. Give 0.5 for a connector or a crystal, 1 for a BGA.
        mask_margin: The mask opening beyond the pad on each side in mm, when the datasheet
            gives it.
        model: The path of a 3D model, for example "${KIPRJMOD}/lib/part.step".
        replace: Replace the footprint with this name. Ask the user when it is not from your
            work.
    """

    def create() -> list[Image | str] | str:
        found = find_any_project(project)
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
        return with_pictures(pictures("footprint", written.target.path, name), text)

    try:
        return await asyncio.to_thread(create)
    except Exception as error:
        return error_answer(error, "Error drawing the footprint")


@mcp.tool(output_schema=None)
async def change_library_footprint(
    project: str,
    lib_id: str,
    pads: dict[str, PadChangeInput] | None = None,
    remove_pads: list[str] | None = None,
) -> list[Image | str] | str:
    """Change or remove pads of a footprint in a library of the project.

    Read the values from the page image of the datasheet. The board keeps the old footprint until
    update_board_from_schematic loads it again. For new pads or an other body, use create_footprint
    with replace.

    Args:
        project: The project folder, or a file of the project.
        lib_id: For example "own:QFN-16". For a footprint of KiCad, call copy_to_project_library
            first.
        pads: The new values by the old number, in mm from the anchor, Y downwards, for example
            {"1": {"width": 1.5}}. Possible: number, x, y, width, height.
        remove_pads: The numbers of pads.
    """

    def edit() -> list[Image | str] | str:
        found = find_any_project(project)
        library, name = split_id(lib_id)
        # Before the change: an error here must not hide a change that is done.
        users = users_of(found, "footprint", library).get(name, [])
        changes = {number: PadChange(**values) for number, values in (pads or {}).items()}
        _, written = edit_footprint(found, lib_id, changes, tuple(remove_pads or ()))
        parts = [
            written_text(written, "Changed"),
            footprint_answer(written.item),
            *pad_warnings(written.item),
        ]
        if users:
            parts.append(
                f"⚠️ {some_of(users, 20)}: these components have the old footprint on the board. "
                f'update_board_from_schematic with reload_footprints ["{lib_id}"] gives them the '
                "new one."
            )
        return with_pictures(pictures("footprint", written.target.path, name), "\n\n".join(parts))

    try:
        return await asyncio.to_thread(edit)
    except Exception as error:
        return error_answer(error, "Error changing the footprint")
