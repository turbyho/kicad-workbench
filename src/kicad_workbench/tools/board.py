"""The tools that read a board: its general data, its footprints and its nets."""

import asyncio
from collections.abc import Callable
from typing import Any

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import (
    BoardInfo,
    Footprint,
    number,
    read_footprints,
    read_info,
    read_nets,
    read_pads,
)
from ..utils.counts import count_of
from ..utils.documents import find_board
from ..utils.session import open_board
from ..utils.tables import cell, matches, page, table
from ..utils.tool_errors import error_answer


def _read(project: str, read: Callable[[Any], str]) -> str:
    found = find_board(project)
    with open_board(found) as opened:
        return f"# {found.board.name}\n\n{opened.source.text()}\n\n{read(opened.api)}"


async def _answer(project: str, read: Callable[[Any], str]) -> str:
    """Give the text of read for the open board, off the event loop."""
    try:
        return await asyncio.to_thread(_read, project, read)
    except Exception as error:
        return error_answer(error, "Error reading the board")


def _marks(footprint: Footprint) -> str:
    marks = {
        "locked": footprint.locked,
        "DNP": footprint.dnp,
        "not in BOM": not footprint.in_bom,
        "not in position files": not footprint.in_position_files,
        "not in schematic": not footprint.in_schematic,
    }
    return ", ".join(mark for mark, is_set in marks.items() if is_set)


def _statistics(info: BoardInfo) -> list[str]:
    """The lines from the statistics of KiCad, which have the decimal sign of the user."""
    values = {
        name: "none" if text in (None, "None") else str(text).replace(",", ".")
        for name, text in info.statistics["board"].items()
    }
    parts, pads = info.statistics["components"], info.statistics["pads"]
    vias = ", ".join(f"{n} {kind}" for kind, n in info.statistics["vias"].items() if n)
    if info.statistics["board"]["has_outline"]:
        size = f"- Size: {values['width']} x {values['height']}, area {values['area']}"
    else:
        size = "- ⚠️ The board has no closed outline on Edge.Cuts: KiCad gives no size."
    return [
        size,
        f"- Thickness: {values['board_thickness']}",
        f"- Copper layers: {len(info.copper_layers)} ({', '.join(info.copper_layers)})",
        f"- Footprints: {parts['total']['front']} on the front, {parts['total']['back']} on the "
        f"back ({parts['smd']['total']} SMD, {parts['tht']['total']} THT, "
        f"{parts['unspecified']['total']} unspecified)",
        f"- Pads: {pads['smd']} SMD, {pads['through_hole']} THT, {pads['npth']} NPTH, "
        f"{pads['connector']} connector",
        f"- Nets: {info.nets}",
        f"- Tracks: {info.tracks}, the smallest width {values['min_track_width']}, the smallest "
        f"clearance {values['min_track_clearance']}",
        f"- Vias: {vias or 'none'}",
        f"- Smallest drill: {values['min_drill_diameter']}",
        f"- Copper zones: {info.zones}. Rule areas: {info.rule_areas}",
    ]


@mcp.tool()
async def get_board_info(project: str) -> str:
    """Give the size, the layers, the numbers of the items and the minimum rules of a board.

    The tool reads the board through KiCad 11 and changes nothing. When a window of KiCad has the
    board open and its API is on, the result has the changes that are not saved. Else the result
    is the state of the file. The line "Source" tells which one it is.

    The tool does no DRC: it does not tell if the board is fully routed or correct. The smallest
    clearance and widths of the statistics are those that KiCad finds on the board. The minimum
    rules are the limits of the board setup, and a rule with 0 is not set. A net class or a custom
    rule can have a larger limit.

    Args:
        project: The path of the board, the project file (.kicad_pro), the schematic or the
            project folder.

    Returns:
        The statistics of KiCad, the minimum rules, the stackup, and the variants of the board
        (the schematic has its own list of variants).
    """

    def read(board: Any) -> str:
        info = read_info(board)
        lines = _statistics(info)
        rules = ", ".join(f"{name} {number(value)}" for name, value in info.minimums.items())
        lines.append(f"- Minimum rules in mm: {rules}")
        if info.custom_rules == "CRS_VALID":
            lines.append("- The board has custom rules.")
        elif info.custom_rules == "CRS_INVALID":
            lines.append("- ⚠️ The custom rules have an error: KiCad does not use them.")
        if info.variants:
            names = [f"{n} ({cell(d)})" if d else n for n, d in info.variants.items()]
            lines.append(f"- The variants of the board: {', '.join(names)}")
        rows = [
            [
                layer.name or "-",
                layer.kind,
                number(layer.thickness),
                layer.material,
                number(layer.epsilon_r) if layer.epsilon_r else "",
            ]
            for layer in info.stackup
        ]
        titles = ["Layer", "Type", "Thickness mm", "Material", "Epsilon r"]
        return "\n".join(lines) + f"\n\n## Stackup\n\n{table(titles, rows)}"

    return await _answer(project, read)


@mcp.tool()
async def list_footprints(project: str, match: str = "", start: int = 1) -> str:
    """List the footprints of a board with their positions.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info). The positions are in millimeters from the top left corner of the page, and Y
    increases downwards, as in the board editor. A position file can have an other origin and an
    other sign of Y. The rotation is in degrees, counterclockwise.

    A footprint with no symbol (a mounting hole, a logo) can have an empty reference, or the same
    reference as an other one. The marks are those of the default variant.

    Args:
        project: The path of the board, the project file (.kicad_pro), the schematic or the
            project folder.
        match: Only the footprints with this reference, value or footprint name, or on this side
            ("front", "back"). It must match the full text; * is any text and ? is one character
            ("R*", "*0603*"). Upper case and lower case are equal. Empty: all footprints.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        A table with the reference, the value, the footprint, the side, the position, the
        rotation and the marks (locked, DNP, not in BOM, not in position files, not in schematic).
    """

    def read(board: Any) -> str:
        footprints = read_footprints(board)
        rows = [
            [f.reference, f.value, f.name, f.side, number(f.x), number(f.y), number(f.rotation)]
            + [_marks(f)]
            for f in footprints
            if matches(match, f.reference, f.value, f.name, f.side)
        ]
        titles = ["Reference", "Value", "Footprint", "Side", "X", "Y", "Rotation", "Marks"]
        return page(titles, rows, len(footprints), "footprint", start)

    return await _answer(project, read)


@mcp.tool()
async def get_footprint(project: str, reference: str) -> str:
    """Give one footprint of a board: its position, its fields, and its pads with their nets.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info; the positions: see list_footprints). The fields and the nets are those of the
    board. They are different from the schematic when the user did not update the board from the
    schematic (get_component gives the schematic).

    Args:
        project: The path of the board, the project file (.kicad_pro), the schematic or the
            project folder.
        reference: The reference, for example "U3". When more than one footprint has it, the
            answer has all of them.

    Returns:
        The data and the fields of the footprint, its differences in the variants of the board,
        and a table with the number, the net, the position, the size, the drill and the layers of
        each pad. The size is that of the first copper layer, before the rotation of the pad.
    """

    def read(board: Any) -> str:
        wanted = reference.strip().casefold()
        found = [f for f in read_footprints(board) if f.reference.casefold() == wanted]
        if not wanted or not found:
            raise InputError(
                f"The board has no footprint {reference!r}. Call list_footprints for the "
                "references."
            )
        return "\n\n".join(_footprint_text(board, footprint) for footprint in found)

    return await _answer(project, read)


def _footprint_text(board: Any, footprint: Footprint) -> str:
    place = f"{footprint.side}, X {number(footprint.x)}, Y {number(footprint.y)}"
    data = {
        "Value": footprint.value,
        "Footprint": footprint.name,
        "Position in mm": f"{place}, rotation {number(footprint.rotation)}",
        "Mounting": footprint.mounting,
        "Sheet": footprint.sheet,
        "Marks": _marks(footprint),
        **footprint.fields,
    }
    lines = [f"- {name}: {cell(text)}" for name, text in data.items() if text]
    for name, texts in footprint.variants.items():
        lines.append(f"- Variant {name}: {cell(', '.join(texts)) or 'no mark'}")
    rows = [
        [pad.number, pad.net, number(pad.x), number(pad.y), pad.size, pad.drill]
        + [", ".join(pad.layers)]
        for pad in read_pads(board, footprint)
    ]
    titles = ["Pad", "Net", "X", "Y", "Size", "Drill", "Layers"]
    listed = "\n".join(lines)
    return (
        f"## {footprint.reference}\n\n{listed}\n\n{count_of(len(rows), 'pad')}.\n\n"
        f"{table(titles, rows)}"
    )


@mcp.tool()
async def list_board_nets(project: str, match: str = "", start: int = 1) -> str:
    """List the nets of a board with their copper: tracks, length, widths, layers, vias, zones.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info). The length is the sum of all tracks of the net in millimeters. It is not the
    length of the path between two pads, and it has no height of the vias. A net with tracks is
    not always complete: only a DRC finds the connections that are missing.

    list_nets gives the nets of the schematic with their pins.

    Args:
        project: The path of the board, the project file (.kicad_pro), the schematic or the
            project folder.
        match: Only the nets with this name, or with this pad ("U3.4") or footprint ("U3"). It
            must match the full text; * is any text and ? is one character ("*USB*"). Upper case
            and lower case are equal. Empty: all nets.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        A table with the net, its net class (more names when the net has more classes), the
        numbers of its pads, tracks and vias, the length, the widths of the tracks, the layers of
        the tracks and the layers of its copper zones.
    """

    def read(board: Any) -> str:
        nets = read_nets(board)
        rows = [
            [
                net.name,
                net.net_class,
                str(net.pads),
                str(net.tracks),
                number(net.length),
                ", ".join(number(width) for width in sorted(net.widths)),
                ", ".join(net.layers),
                str(net.vias),
                ", ".join(net.zone_layers),
            ]
            for net in nets
            if matches(match, net.name, *net.pad_names, *net.references)
        ]
        titles = ["Net", "Net class", "Pads", "Tracks", "Length", "Widths", "Track layers"]
        return page([*titles, "Vias", "Zone layers"], rows, len(nets), "net", start)

    return await _answer(project, read)
