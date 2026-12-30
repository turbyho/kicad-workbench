"""The tools for the libraries: the search, one item, and a copy into a library of the project."""

import asyncio
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from fastmcp.utilities.types import Image

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import number
from ..utils.counts import count_of, some_of
from ..utils.documents import Project, find_any_project
from ..utils.library_arrangement import arrange_items, users_of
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
from ..utils.library_table import change_table, read_table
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


@mcp.tool(output_schema=None)
async def search_library(
    project: str,
    query: str,
    kind: Literal["symbol", "footprint"] = "symbol",
    library: str = "",
    start: int = 1,
) -> str:
    """Find symbols or footprints in the libraries of KiCad and of the project.

    Search here before you draw a new item.

    Args:
        project: The project folder, or a file of the project.
        query: Words that must all be in the name, the description or the keywords ("QFN 32
            5x5mm 0.5mm"). Use the terms of KiCad: TerminalBlock, PinHeader, 0603. For a
            footprint, also try the package code of the manufacturer ("DRL"): one JEDEC name can
            have different pads. "" with a library: all its items.
        kind: "symbol" or "footprint".
        library: Only this library.
        start: The first row; one answer has up to 50.
    """

    def search() -> str:
        words = query.casefold().split()
        if not words and not library:
            raise InputError("Give words to search, or a library.")
        found = find_any_project(project)
        rows, total, alone = [], 0, Counter()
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
                there = {word for word in words if word in text}
                alone.update(there)
                if there == set(words):
                    score = _score(lib_id, words) if words else 0
                    rows.append((score, natural_key(lib_id), [lib_id, description, last]))
        rows.sort(key=lambda row: row[:2])
        titles = ["Library ID", "Description", "Footprint" if kind == "symbol" else "Pads"]
        answer = page(titles, [row[2] for row in rows], total, kind, start, SEARCH_LIMIT)
        if not rows and words:
            numbers = ", ".join(f"{word}: {alone[word]}" for word in dict.fromkeys(words))
            answer += f"\n\nThe matches of each word alone: {numbers}. Leave out a word."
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
    if footprint.courtyard:
        box = ", ".join(number(value) for value in footprint.courtyard)
        lines.append(f"- Courtyard from the anchor (left, top, right, bottom): {box} mm")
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


def with_pictures(images: list[Image], text: str) -> list[Image | str] | str:
    """The answer of a tool. FastMCP sends a list with no picture as JSON, not as a text."""
    return [*images, text] if images else text


def _path(kicad: Any, kind: Kind, library: str) -> Path:
    # The row of the project comes before a global row with the same name.
    rows = [row for row in table_rows(kicad, kind) if row.nickname == library]
    return Path(rows[0].uri)


@mcp.tool(output_schema=None)
async def get_library_symbol(
    project: str, lib_id: str, picture: bool = True
) -> list[Image | str] | str:
    """Give one symbol of a library: its fields, its pins and a picture.

    Compare the pins with the datasheet before you use it: a library can have an error, or an other
    package.

    Args:
        project: The project folder, or a file of the project.
        lib_id: For example "Regulator_Linear:AMS1117-3.3".
        picture: False: only the text.
    """

    def read() -> list[Image | str] | str:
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
        return with_pictures(pictures("symbol", path, name, symbol.units) if picture else [], text)

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the symbol")


@mcp.tool(output_schema=None)
async def get_library_footprint(
    project: str, lib_id: str, picture: bool = True
) -> list[Image | str] | str:
    """Give one footprint of a library: its pads, its 3D models and a picture.

    Compare the pads with the land pattern of the datasheet before you use it: a library can have
    an error.

    Args:
        project: The project folder, or a file of the project.
        lib_id: For example "Package_TO_SOT_SMD:SOT-223-3_TabPin2".
        picture: False: only the text.
    """

    def read() -> list[Image | str] | str:
        found = find_any_project(project)
        library, name = split_id(lib_id)
        with open_libraries(project_file(found), "footprint") as kicad:
            footprint = footprint_of(lib_id, read_item(kicad, "footprint", lib_id))
            path = _path(kicad, "footprint", library)
        text = f"# {lib_id}\n\n{_source(found)}\n\n{footprint_answer(footprint)}"
        return with_pictures(pictures("footprint", path, name) if picture else [], text)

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


@mcp.tool(output_schema=None)
async def copy_to_project_library(
    project: str,
    lib_id: str,
    library: str,
    kind: Literal["symbol", "footprint"] = "symbol",
    name: str = "",
) -> str:
    """Copy a symbol or a footprint of a library into a library of the project, for a change or to
    keep it.

    Placed components keep their old library ID.

    Args:
        project: The project folder, or a file of the project.
        lib_id: The source, for example "Regulator_Linear:AMS1117-3.3".
        library: The library of the project. The tool makes a new one.
        kind: "symbol" or "footprint".
        name: A new name for the copy, for example for a variant in the same library.
    """

    def copy() -> str:
        written = copy_item(find_any_project(project), kind, lib_id, library, name)
        text = written_text(written, f"Copied {lib_id}")
        if isinstance(written.item, Symbol) and (footprint := written.item.fields["Footprint"]):
            text += f"\n- Its default footprint stays {footprint}."
        if isinstance(written.item, Symbol) and name:
            text += f"\n- Its Value stays {written.item.fields['Value']} (change_library_symbol)."
        return text

    try:
        return await asyncio.to_thread(copy)
    except Exception as error:
        return error_answer(error, "Error copying the item")


@mcp.tool(output_schema=None)
async def change_library_items(
    project: str,
    library: str,
    kind: Literal["symbol", "footprint"] = "symbol",
    remove: list[str] | None = None,
    rename: dict[str, str] | None = None,
) -> str:
    """Remove symbols or footprints from a library of the project, or give them a new name.

    A removal has no Ctrl+Z: ask the user first. Placed components do not change. The answer names
    those that have the old name of an item.

    Args:
        project: The project folder, or a file of the project.
        library: The library of the project.
        kind: "symbol" or "footprint".
        remove: The names of items.
        rename: The new names by the old names.
    """

    def change() -> str:
        found, gone, names = find_any_project(project), list(remove or ()), dict(rename or {})
        # Before the change: an error here must not hide a change that is done.
        users = users_of(found, kind, library)
        used = {name: users[name] for name in (*gone, *names) if name in users}
        done = arrange_items(found, kind, library, gone, names)
        lines = [f"- Removed: {', '.join(gone)}"] if gone else []
        lines += [f"- {old} is now {new}" for old, new in names.items()]
        lines += [f"- {note}" for note in done.notes]
        parts = [f"✅ Changed the library {library} (`{done.target.path}`)", "\n".join(lines)]
        if used:
            step = (
                "replace_symbol gives them an other symbol"
                if kind == "symbol"
                else "Set their field Footprint (set_symbol_fields), then call "
                "update_board_from_schematic"
            )
            rows = "\n".join(f"- {name}: {some_of(items, 20)}" for name, items in used.items())
            parts.append(f"⚠️ These components still have the old name. {step}.\n\n{rows}")
        parts.append(
            f"{count_of(len(done.names), kind)} in the library: {some_of(done.names, 50) or 'none'}."
        )
        return "\n\n".join(parts)

    try:
        return await asyncio.to_thread(change)
    except Exception as error:
        return error_answer(error, "Error changing the library")


def _table_text(project: Project, kind: Kind) -> str:
    rows, others = read_table(project, kind)
    lines = [[row.nickname, row.uri, str(row.items), row.state] for row in rows]
    text = f"{count_of(len(rows), f'{kind} library', f'{kind} libraries')} of the project."
    if rows:
        text += f"\n\n{table(['Name', 'Path', 'Items', 'State'], lines)}"
    return f"{text}\n\nLibraries of the global table: {len(others)}."


@mcp.tool(output_schema=None)
async def list_libraries(project: str, kind: Literal["symbol", "footprint"] = "symbol") -> str:
    """List the libraries in the library table of a project, with their paths and their state.

    Args:
        project: The project folder, or a file of the project.
        kind: "symbol" or "footprint".
    """

    def read() -> str:
        found = find_any_project(project)
        return f"# {found.name}\n\n{_table_text(found, kind)}"

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the library table")


@mcp.tool(output_schema=None)
async def change_library_table(
    project: str,
    kind: Literal["symbol", "footprint"] = "symbol",
    add: dict[str, str] | None = None,
    remove: list[str] | None = None,
) -> str:
    """Add a library to the library table of a project, make a new empty library, or remove a
    library from the table.

    Args:
        project: The project folder, or a file of the project.
        kind: "symbol" or "footprint".
        add: The paths by the names, for example {"parts": "lib/parts.kicad_sym"} or, for
            footprints, {"parts": "lib/parts.pretty"}. A relative path starts at the project
            folder. A path that does not exist gives a new library.
        remove: The names. The files stay on the disk.
    """

    def change() -> str:
        found, new, gone = find_any_project(project), dict(add or {}), list(remove or ())
        used = {name: users_of(found, kind, name) for name in gone if name not in new}
        made, notes = change_table(found, kind, new, gone)
        parts = ["✅ Changed the library table."]
        if made:
            parts.append(f"New empty libraries: {', '.join(f'`{path}`' for path in made)}")
        parts += notes
        for name, items in used.items():
            if references := sorted({x for one in items.values() for x in one}, key=natural_key):
                parts.append(
                    f"⚠️ These components have an item of the library {name}, which KiCad cannot "
                    f"find now: {some_of(references, 20)}."
                )
        return "\n\n".join([f"# {found.name}", *parts, _table_text(found, kind)])

    try:
        return await asyncio.to_thread(change)
    except Exception as error:
        return error_answer(error, "Error changing the library table")
