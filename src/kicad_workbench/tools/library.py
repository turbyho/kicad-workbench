"""The tools for the libraries: the search, one item, and a copy into a library of the project."""

import asyncio
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from fastmcp.utilities.types import Image

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import number
from ..utils.counts import count_of
from ..utils.documents import Project, find_any_project
from ..utils.library_edit import Written, copy_item
from ..utils.library_reader import (
    Kind,
    LibraryFootprint,
    Symbol,
    differences,
    draw_item,
    footprint_of,
    open_libraries,
    orphans,
    project_file,
    read_item,
    read_items,
    split_id,
    symbol_of,
    table_rows,
)
from ..utils.schematic_reader import natural_key
from ..utils.tables import page, table
from ..utils.tool_errors import error_answer

SEARCH_LIMIT = 50


def _source(project: Project) -> str:
    return (
        f"Source: the library files of the project {project.name} and of the global tables. A "
        "change in an open library editor is not there before the user saves it."
    )


def _score(name: str, words: list[str]) -> int:
    """The best matches come first: the full name, its start, a part of it, then the other texts."""
    entry = name.partition(":")[2].casefold()
    if entry == " ".join(words):
        return 0
    if entry.startswith(words[0]):
        return 1
    return 2 if all(word in entry for word in words) else 3


@mcp.tool()
async def search_library(
    project: str,
    query: str,
    kind: Literal["symbol", "footprint"] = "symbol",
    library: str = "",
    start: int = 1,
) -> str:
    """Find symbols or footprints in the libraries of KiCad and of the project.

    KiCad reads all libraries of the global tables and of the project tables. Search here before
    you draw a new item: a part of the libraries of KiCad needs only the check against the
    datasheet.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        query: Words that must all be in the library ID, the description or the keywords, for example
            "ams1117 3.3" or "QFN 32 5x5mm 0.5mm". Upper case and lower case are equal. "" with a
            library: all its items.
        kind: "symbol" or "footprint".
        library: Only this library. Empty: all.
        start: The first row of the answer. One answer has up to 50 rows.

    Returns:
        The library IDs with their description. A symbol has its default footprint, a footprint
        the number of its pads. The matches in the name come first.
    """

    def search() -> str:
        words = query.casefold().split()
        if not words and not library:
            raise InputError("Give words to search, or a library.")
        found = find_any_project(project)
        rows, total = [], 0
        with open_libraries(project_file(found), kind) as kicad:
            if library and library not in {row.nickname for row in table_rows(kicad, kind)}:
                raise InputError(f"The library tables have no {kind} library {library!r}.")
            for lib_id, item in read_items(kicad, kind, [library] if library else []):
                total += 1
                if kind == "symbol":
                    description, tags = item.description_field.text.text, item.keywords
                    last = item.footprint_field.text.text
                else:
                    description, tags = item.attributes.description, item.attributes.keywords
                    last = str(sum(part.type_url.endswith(".Pad") for part in item.items))
                text = f"{lib_id} {description} {tags}".casefold()
                if all(word in text for word in words):
                    score = _score(lib_id, words) if words else 0
                    rows.append((score, natural_key(lib_id), [lib_id, description, last]))
        rows.sort(key=lambda row: row[:2])
        titles = ["Library ID", "Description", "Footprint" if kind == "symbol" else "Pads"]
        answer = page(titles, [row[2] for row in rows], total, kind, start, SEARCH_LIMIT)
        return f"# {kind.capitalize()}s: {query or library}\n\n{_source(found)}\n\n{answer}"

    try:
        return await asyncio.to_thread(search)
    except Exception as error:
        return error_answer(error, "Error searching the libraries")


def symbol_answer(symbol: Symbol) -> str:
    """The properties and the pins of a symbol."""
    lines = [
        f"- Description: {symbol.description or '(none)'}",
        f"- Keywords: {symbol.keywords or '(none)'}",
        *(f"- {name}: {value or '(empty)'}" for name, value in symbol.fields.items()),
        f"- Footprint filters: {' '.join(symbol.filters) or '(none)'}",
    ]
    if symbol.parent:
        lines.append(f"- Derived from: {symbol.parent} (it gives the pins)")
    if symbol.units > 1:
        lines.append(f"- Units: {symbol.units}")
    pins = sorted(symbol.pins, key=lambda pin: natural_key(pin.number))
    rows = [
        [
            pin.number,
            pin.name,
            pin.type + ("" if pin.visible else ", hidden"),
            str(pin.unit) if pin.unit else "all",
            ", ".join(pin.alternates),
        ]
        for pin in pins
    ]
    titles = ["Pin", "Name", "Type", "Unit", "Alternate functions"]
    if symbol.units == 1:
        titles.remove("Unit")
        rows = [[*row[:3], row[4]] for row in rows]
    if not any(pin.alternates for pin in pins):
        titles, rows = titles[:-1], [row[:-1] for row in rows]
    return "\n".join(lines) + f"\n\n{count_of(len(rows), 'pin')}.\n\n{table(titles, rows)}"


def footprint_answer(footprint: LibraryFootprint) -> str:
    """The properties and the pads of a footprint."""
    lines = [
        f"- Description: {footprint.description or '(none)'}",
        f"- Keywords: {footprint.keywords or '(none)'}",
        f"- 3D models: {', '.join(footprint.models) or '(none)'}",
    ]
    if not footprint.layers & {"F.CrtYd", "B.CrtYd"}:
        lines.append("- ⚠️ No courtyard: the DRC cannot find parts that are too near")
    openings = Counter(
        f"{number(pad.width)} x {number(pad.height)}"
        for pad in footprint.pads
        if pad.layers == ("F.Paste",)
    )
    if openings:
        sizes = ", ".join(f"{count} of {size} mm" for size, count in openings.items())
        lines.append(f"- Pads that are only openings for the solder paste: {sizes}")
    pads = [pad for pad in footprint.pads if pad.layers != ("F.Paste",)]
    rows = [
        [
            pad.number or "(none)",
            pad.type,
            pad.shape,
            f"{number(pad.x)}, {number(pad.y)}",
            f"{number(pad.width)} x {number(pad.height)}"
            + (f", {number(pad.rotation)}°" if pad.rotation else ""),
            pad.drill,
            " ".join(pad.layers) if len(pad.layers) < 5 else "all copper",
        ]
        for pad in pads
    ]
    titles = ["Pad", "Type", "Shape", "Center x, y (mm)", "Size (mm)", "Drill", "Layers"]
    return "\n".join(lines) + f"\n\n{count_of(len(rows), 'pad')}.\n\n{table(titles, rows)}"


def comparison(symbol: Symbol, footprint: LibraryFootprint) -> str:
    """The numbers of the pins against the numbers of the pads."""
    no_pad, no_pin = differences(symbol, footprint)
    if not no_pad and not no_pin:
        return f"Each pin has a pad in {footprint.lib_id}, and each pad has a pin."
    parts = []
    if no_pad:
        parts.append(f"⚠️ Pins with no pad in {footprint.lib_id}: {', '.join(no_pad)}")
    if no_pin:
        parts.append(f"⚠️ Pads of {footprint.lib_id} with no pin: {', '.join(no_pin)}")
    return "\n".join(parts)


def compared(kicad: Any, symbol: Symbol) -> str:
    """The comparison of a symbol with its default footprint, or "" with no footprint."""
    name = symbol.fields["Footprint"]
    if not name:
        return ""
    try:
        footprint = footprint_of(name, read_item(kicad, "footprint", name))
    except InputError as error:
        return f"⚠️ The default footprint is not there: {error}"
    return comparison(symbol, footprint)


def pictures(kind: Kind, library: Path, name: str, units: int = 1) -> list[Image]:
    """The pictures of an item: one for each unit of a symbol, up to four."""
    drawn = [draw_item(kind, library, name, unit) for unit in range(1, min(units, 4) + 1)]
    return [Image(data=png, format="png") for png in drawn if png]


def _path(kicad: Any, kind: Kind, library: str) -> Path:
    # The row of the project comes before a global row with the same name.
    rows = [row for row in table_rows(kicad, kind) if row.nickname == library]
    return Path(rows[0].uri)


@mcp.tool()
async def get_library_symbol(
    project: str, lib_id: str, picture: bool = True
) -> list[Image | str] | str:
    """Read one symbol of a library: its fields, its pins and a picture.

    Compare each pin with the pin table of the datasheet before you use a symbol for a part: also
    a symbol of the KiCad libraries can have an error, or be for an other package.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        lib_id: The library ID, for example "Regulator_Linear:AMS1117-3.3".
        picture: False: only the text.

    Returns:
        The picture of each unit (up to four), the fields, the footprint filters, the pins with
        their types, and the comparison of the pins with the pads of the default footprint. The
        symbol "~" as a name of a pin is no name.
    """

    def read() -> list[Image | str]:
        found = find_any_project(project)
        library, name = split_id(lib_id)
        with open_libraries(project_file(found), "symbol", "footprint") as kicad:
            symbol = symbol_of(lib_id, read_item(kicad, "symbol", lib_id))
            check = compared(kicad, symbol)
            path = _path(kicad, "symbol", library)
            lost = orphans(read_items(kicad, "symbol", [library]))
        text = f"# {lib_id}\n\n{_source(found)}\n\n{symbol_answer(symbol)}"
        if check:
            text += f"\n\n{check}"
        if lost:
            names = ", ".join(f"{child} (parent {parent})" for child, parent in lost.items())
            text += (
                f"\n\n⚠️ The library {library} has derived symbols with no parent: {names}. They "
                "have no pins, and kicad-cli cannot load the library. Tell the user."
            )
        return [*(pictures("symbol", path, name, symbol.units) if picture else []), text]

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the symbol")


@mcp.tool()
async def get_library_footprint(
    project: str, lib_id: str, picture: bool = True
) -> list[Image | str] | str:
    """Read one footprint of a library: its pads, its 3D models and a picture.

    Compare the pads with the recommended land pattern of the datasheet before you use a footprint
    for a part: the number of the pads, the pitch, the sizes, the exposed pad and the place of
    pad 1.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        lib_id: The library ID, for example "Package_TO_SOT_SMD:SOT-223-3_TabPin2".
        picture: False: only the text.

    Returns:
        The picture, the properties and the pads: type, shape, center, size, drill and layers.
        The coordinates are in mm from the anchor, Y downwards. The size is the size before the
        rotation of the pad. A pad with no number is a hole or has only paste or mask. The
        openings with only solder paste are in one line, not in the table.
    """

    def read() -> list[Image | str]:
        found = find_any_project(project)
        library, name = split_id(lib_id)
        with open_libraries(project_file(found), "footprint") as kicad:
            footprint = footprint_of(lib_id, read_item(kicad, "footprint", lib_id))
            path = _path(kicad, "footprint", library)
        text = f"# {lib_id}\n\n{_source(found)}\n\n{footprint_answer(footprint)}"
        return [*(pictures("footprint", path, name) if picture else []), text]

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the footprint")


def written_text(written: Written, action: str) -> str:
    """The head of the answer for an item that is new in a library."""
    lines = [f"✅ {action}: {written.item.lib_id} (`{written.target.path}`)"]
    if written.target.is_new:
        lines.append(f"- The library {written.target.nickname} is new in the project.")
    if written.replaced:
        lines.append("- It replaced the item with the same name.")
    if written.parents:
        lines.append(
            f"- With its parents, because it is a derived symbol: {', '.join(written.parents)}"
        )
    return "\n".join([*lines, *(f"- {note}" for note in written.notes)])


@mcp.tool()
async def copy_to_project_library(
    project: str, lib_id: str, library: str, kind: Literal["symbol", "footprint"] = "symbol"
) -> str:
    """Copy a symbol or a footprint of a library into a library of the project.

    The project then has its own copy: an update of the KiCad libraries does not change it, and the
    user can change it. KiCad writes the library. A derived symbol gets its parents too: with no
    parent, KiCad cannot load the library.

    The user can keep the windows of the schematic and of the board open. The tool refuses a library
    that has an item open in the symbol editor or the footprint editor, a library or a project in
    the format of KiCad 10 or older, and an item with the same name. The placed components of the
    schematic keep their library ID.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        lib_id: The library ID of the source, for example "Regulator_Linear:AMS1117-3.3".
        library: The name of the library of the project. When the project does not have it, the
            tool makes it in the project folder.
        kind: "symbol" or "footprint".

    Returns:
        The library that has the item now, and the parents that came with it.
    """

    def copy() -> str:
        written = copy_item(find_any_project(project), kind, lib_id, library)
        text = written_text(written, f"Copied {lib_id}")
        if isinstance(written.item, Symbol) and (footprint := written.item.fields["Footprint"]):
            text += f"\n- Its default footprint stays {footprint}."
        return text

    try:
        return await asyncio.to_thread(copy)
    except Exception as error:
        return error_answer(error, "Error copying the item")
