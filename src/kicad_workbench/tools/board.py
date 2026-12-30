"""The tools that read a board: its general data, its footprints, its nets, the DRC, the
ratsnest and the picture."""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Literal

from fastmcp.utilities.types import Image

from ..errors import InputError
from ..server import mcp
from ..utils.board_picture import (
    default_layers,
    draw_board,
    full_region,
    read_labels,
    read_region,
)
from ..utils.board_reader import (
    BoardInfo,
    Footprint,
    number,
    read_footprints,
    read_info,
    read_nets,
    read_pads,
)
from ..utils.board_render import View, board_box, frame_of, render
from ..utils.board_shape import shape_text
from ..utils.counts import count_of
from ..utils.documents import Project, find_board
from ..utils.drc import check_board, check_copy, limited_rules, load_footprint_libraries
from ..utils.exports import shown_names, without_body
from ..utils.ratsnest import read_ratsnest
from ..utils.schematic_reader import natural_key
from ..utils.session import OpenDocument, open_board
from ..utils.tables import cell, matches, page, table
from ..utils.tool_errors import error_answer
from ..utils.tool_inputs import RegionInput
from ..utils.violations import report
from ..utils.zones import old_fills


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


@mcp.tool(output_schema=None)
async def get_board_info(project: str) -> str:
    """Give the size, the outline, the layers, the stackup, the statistics, the minimum rules and
    the title block of a board.

    Args:
        project: The project folder, or a file of the project.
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
        if block := [f"{name} {cell(text)!r}" for name, text in info.title_block.items() if text]:
            lines.append(f"- Title block: {', '.join(block)}")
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
        lines += ["", "## Shape", "", shape_text(board)]
        return "\n".join(lines) + f"\n\n## Stackup\n\n{table(titles, rows)}"

    return await _answer(project, read)


@mcp.tool(output_schema=None)
async def list_footprints(project: str, match: str = "", start: int = 1) -> str:
    """List the footprints of a board with their side, position, rotation and marks (locked, DNP).

    Args:
        project: The project folder, or a file of the project.
        match: Only this reference, value, footprint name or side ("front", "back"); * and ?
            are wildcards ("R*", "*0603*").
        start: The first row; one answer has up to 200.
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


@mcp.tool(output_schema=None)
async def get_footprint(project: str, reference: str) -> str:
    """Give one footprint of a board: its position, its fields, and its pads with their nets.

    The data is that of the board. get_component gives the schematic.

    Args:
        project: The project folder, or a file of the project.
        reference: For example "U3".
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


@mcp.tool(output_schema=None)
async def list_board_nets(project: str, match: str = "", start: int = 1) -> str:
    """List the nets of a board with their class, pads, track length, widths, layers, vias and
    zones.

    The length is the sum of all tracks of the net, not the path between two pads. A net with
    tracks can still have missing connections: run_drc and get_ratsnest find them.

    Args:
        project: The project folder, or a file of the project.
        match: Only this net, pad ("U3.4") or footprint ("U3"); * and ? are wildcards
            ("*USB*").
        start: The first row; one answer has up to 200.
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


def _drc_text(project: Project, opened: OpenDocument, match: str, start: int) -> str:
    if not opened.source.in_window:  # A window loads its libraries itself.
        load_footprint_libraries(opened.kicad)
    result = check_board(opened.api)
    text = report(result, "Board Setup", match, start)
    if rules := limited_rules(result):
        text = (
            f"⚠️ KiCad stops to count the violations of one rule at a limit: {', '.join(rules)} "
            f"can have more violations than the table shows.\n\n{text}"
        )
    changed, count = old_fills(project, opened)
    if changed:
        text = (
            f"⚠️ The fill of {changed} of {count_of(count, 'copper zone')} is old, or an older KiCad "
            "made it: a new fill gives different copper. The DRC examined the old copper: it can show errors that a new fill "
            f"removes, and other errors can be missing. Call fill_zones, then run_drc again.\n\n"
            + text.removeprefix("✅ ")  # The board is not correct when its copper is old.
        )
    return text


@mcp.tool(output_schema=None)
async def run_drc(project: str, match: str = "", start: int = 1) -> str:
    """Run the design rules check (DRC) of KiCad on a board, and warn when the fill of a zone is
    old.

    "unconnected_items" are missing connections. The DRC does not compare the board with the
    schematic: use update_board_from_schematic with test_only.

    Args:
        project: The project folder, or a file of the project.
        match: Only this severity (error, warning, excluded), rule or item; * and ? are
            wildcards ("silk_*", "*U3*", "*[GND]*").
        start: The first row; one answer has up to 200.
    """

    def run() -> str:
        found = find_board(project)
        with open_board(found) as opened:
            text = _drc_text(found, opened, match, start)
            return f"# DRC of {found.board.name}\n\n{opened.source.text()}\n\n{text}"

    try:
        return await asyncio.to_thread(run)
    except Exception as error:
        return error_answer(error, "Error running the DRC")


def _ratsnest_text(project: Project, opened: OpenDocument, match: str, start: int) -> str:
    ratsnest = read_ratsnest(opened.api, check_copy(project, opened))
    crossed = defaultdict(set)
    crossings = ratsnest.crossings()
    for one, other in crossings:
        crossed[one.items, one.start].add(other.net)
        crossed[other.items, other.start].add(one.net)
    found = sorted(ratsnest.connections, key=lambda c: (natural_key(c.net), c.length))
    rows = []
    for connection in found:
        others = sorted(crossed[connection.items, connection.start], key=natural_key)
        ends = [item.removesuffix(f" [{connection.net}]") for item in connection.items]
        if matches(match, connection.net, *ends, *others):
            length = f"{connection.length:.1f}" if connection.start else ""
            rows.append([connection.net, *ends, length, ", ".join(others)])
    text = (
        f"{count_of(len(found), 'missing connection')}, {ratsnest.length:.1f} mm, "
        f"{count_of(len(crossings), 'crossing')}."
    )
    if not found:
        return f"✅ {text}"
    titles = ["Net", "From", "To", "Length (mm)", "Crosses"]
    return f"{text}\n\n{page(titles, rows, len(found), 'connection', start)}"


@mcp.tool(output_schema=None)
async def get_ratsnest(project: str, match: str = "", start: int = 1) -> str:
    """List the missing connections of a board with their length and the nets that they cross.

    Use it to judge a placement before the routing: long lines and crossings show parts at a bad
    place. A swap of equal pins (swap_pins) can also remove a crossing.

    Args:
        project: The project folder, or a file of the project.
        match: Only this net, item or crossed net; * and ? are wildcards ("*SDA", "Pad
            U1.*").
        start: The first row; one answer has up to 200.
    """

    def run() -> str:
        found = find_board(project)
        with open_board(found) as opened:
            text = _ratsnest_text(found, opened, match, start)
            return f"# {found.board.name}\n\n{opened.source.text()}\n\n{text}"

    try:
        return await asyncio.to_thread(run)
    except Exception as error:
        return error_answer(error, "Error reading the ratsnest")


@mcp.tool(output_schema=None)
async def view_board(
    project: str,
    side: Literal["front", "back"] = "front",
    layers: list[str] | None = None,
    region: RegionInput | None = None,
    ratsnest: bool = True,
    labels: bool = True,
) -> list[Image | str] | str:
    """Give a picture of a board with a grid in mm, the numbers and the nets of the pads, and the
    missing connections.

    The view is always from the front, also for the back side. Look at the full board first, then
    at regions of 20 to 50 mm. When filled zones hide the pads, use F.Mask in place of F.Cu.

    Args:
        project: The project folder, or a file of the project.
        side: The side whose copper, silkscreen and courtyards are shown.
        layers: Layers in place of those of the side, the last one on top, for example
            ["B.Cu", "F.Cu", "Edge.Cuts"].
        region: [left, top, width, height] in mm. Default: the full board.
        ratsnest: Draw the missing connections as white lines (not those to a zone).
        labels: Draw the grid and the names. False: to examine the silkscreen, or to show the
            picture to a person.
    """

    def draw() -> list[Image | str]:
        found = find_board(project)
        with open_board(found) as opened:
            board = opened.api
            names = layers or default_layers(board, side)
            part = read_region(region) or full_region(board)
            lines = read_ratsnest(board, check_copy(found, opened)) if ratsnest else None
            texts = read_labels(board, opened.kicad, names, part) if labels else None
            png = draw_board(board, names, part, lines, labels=texts)
            source = opened.source.text()
        place = ", ".join(number(value) for value in (part.left, part.top))
        text = (
            f"# {found.board.name}\n\n{source}\n\n- Region: {number(part.width)} x "
            f"{number(part.height)} mm, the top left corner at {place}\n- Layers: "
            f"{', '.join(names)}\n- Seen from the front"
        )
        if texts and texts.no_text:
            text += f"\n- {count_of(texts.no_text, 'pad')} with no text: too small. Show a smaller region."
        if texts and texts.only_number:
            text += (
                f"\n- {count_of(texts.only_number, 'pad')} with only the number: no room for the name "
                "of the net."
            )
        return [Image(data=png, format="png"), text]

    try:
        return await asyncio.to_thread(draw)
    except Exception as error:
        return error_answer(error, "Error drawing the board")


@mcp.tool(output_schema=None)
async def view_board_3d(
    project: str,
    side: Literal["front", "back"] = "front",
    tilt: float = 40,
    turn: float = 0,
    region: RegionInput | None = None,
) -> list[Image | str] | str:
    """Give a 3D picture of a board with its components, from any direction.

    Use it for the direction of connectors, the height of parts, texts below bodies, and the two
    sides. Components with DNP or with no 3D model are not in the picture.

    Args:
        project: The project folder, or a file of the project.
        side: The side that is at the top.
        tilt: 0 looks straight at the side, 90 at the edge of the board.
        turn: The near edge: 0 bottom, 90 left, 180 top, 270 right, for the two sides.
        region: [left, top, width, height] in mm. Default: the full board.
    """

    def draw() -> list[Image | str]:
        if not 0 <= tilt <= 90:
            raise InputError("tilt is from 0 (from above) to 90 (from the edge).")
        found = find_board(project)
        view = View(side == "back", tilt, turn)
        with open_board(found) as opened:
            box = board_box(opened.api)
            part = read_region(region) or full_region(opened.api)
            png = render(opened.api, box, part, view, frame_of(part, box, view))
            dnp, no_model = without_body(opened.api)
            source = opened.source.text()
        place = ", ".join(number(value) for value in (part.left, part.top))
        lines = [
            f"- Region: {number(part.width)} x {number(part.height)} mm, the top left corner at "
            f"{place}",
            f"- The {side} side, tilt {number(tilt)}°, turn {number(turn)}°",
        ]
        if dnp:
            lines.append(f"- Not in the picture because of DNP: {shown_names(dnp)}")
        if no_model:
            lines.append(f"- The footprint has no 3D model: {shown_names(no_model)}")
        text = f"# {found.board.name}\n\n{source}\n\n" + "\n".join(lines)
        return [Image(data=png, format="png"), text]

    try:
        return await asyncio.to_thread(draw)
    except Exception as error:
        return error_answer(error, "Error drawing the board in 3D")
