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
from ..utils.drc import check_board, limited_rules, load_footprint_libraries
from ..utils.exports import shown_names, without_body
from ..utils.ratsnest import read_ratsnest
from ..utils.schematic_reader import natural_key
from ..utils.session import OpenDocument, open_board
from ..utils.tables import cell, matches, page, table
from ..utils.tool_errors import error_answer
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
        The statistics of KiCad, the minimum rules, the title block, the outline and the
        cutouts with their IDs (as change_board_shape gets them), the stackup, and the variants of the board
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


@mcp.tool()
async def run_drc(project: str, match: str = "", start: int = 1) -> str:
    """Run the design rules check (DRC) of KiCad 11 on a board.

    The tool changes no file (the source of the data: see get_board_info). When a window of
    KiCad has the board open and its API is on, that window runs the DRC, also on the changes
    that are not saved, and it shows the new markers. The rules, the severities and the
    exclusions come from the project.

    - "unconnected_items" are the connections that have no copper: one violation for each line
      of the ratsnest.
    - "courtyards_overlap" are two footprints that are too near to each other.
    - "lib_footprint_issues" and "lib_footprint_mismatch" compare the board with the libraries of
      this computer. They tell also about a library that is not in the library tables here.
    - The check uses the zones with the fill that they have now. The tool fills a copy of the board
      and compares the copper: when a zone has an old fill, the answer starts with a warning. A
      board that an older KiCad filled can get it with no change of the board: KiCad 11 fills in a
      different way.
    - The tool does not compare the board with the schematic.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        match: Only the violations with this severity (error, warning, excluded), rule or item.
            It must match the full text; * is any text and ? is one character ("error",
            "silk_*", "*U3*", "*[GND]*"). Upper case and lower case are equal. Empty: all
            violations.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        The numbers of the errors, the warnings and the excluded violations (the user accepted
        these in KiCad) and of the checks that the project ignores, the number of the violations of
        each rule, and a table of the violations, the errors first. The position is the marker,
        in mm from the top left corner of the page, Y downwards.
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


def _ratsnest_text(board: Any, match: str, start: int) -> str:
    ratsnest = read_ratsnest(board, check_board(board))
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


@mcp.tool()
async def get_ratsnest(project: str, match: str = "", start: int = 1) -> str:
    """Give the connections of a board that have no copper, and the nets that they cross.

    Use it for the placement and before the routing: long connections and crossings show the
    parts that are at a bad place or have a bad rotation. When nets cross at pins that are equal in
    the circuit (the channels of a level shifter, the free GPIOs of an MCU), a swap of the pins in
    the schematic can remove the crossing. Read in the datasheet which pins are equal, and ask
    the user: for an MCU, the firmware must change too.

    The connections come from the DRC of KiCad (see run_drc: a window shows its markers). KiCad
    gives not more than 499. A connection is a straight line between the nearest ends. Two lines
    of one net are no crossing.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        match: Only the connections with this net, item or crossed net. It must match the full
            text; * is any text and ? is one character ("*SDA", "Pad U1.*"). Upper case and lower
            case are equal. Empty: all connections.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        The number of the connections, the sum of their lengths and the number of the crossings, and
        a table with the two ends of each connection, its length and the nets that it crosses. A
        connection to a zone has no length.
    """
    return await _answer(project, lambda board: _ratsnest_text(board, match, start))


@mcp.tool(output_schema=None)
async def view_board(
    project: str,
    side: Literal["front", "back"] = "front",
    layers: list[str] | None = None,
    region: list[float] | None = None,
    ratsnest: bool = True,
    labels: bool = True,
) -> list[Image | str] | str:
    """Give a picture of a board, to see the placement and the tracks.

    KiCad plots the layers, with the colors of the board editor (the source of the data: see
    get_board_info). The picture is always seen from the front, also for the back side: the
    positions agree with the positions of the other tools, and the texts of the back are mirrored.

    The picture has a grid in mm: its coordinates are those of place_footprints, route_tracks and
    change_zones. A pad on a layer of the picture has its number and its net ("3 SDA"), and the
    longest track of a net has the name of the net. A name has no path of the sheet and at most 20
    characters: list_copper gives the full names and the exact positions. A pad with only a number
    has no connection, or there is no room for the name.

    Look first at the full board, then at a region of 20 to 50 mm: there, the texts and the pads
    are easy to read. To plan a track, look at the region with the two copper layers. The filled
    zones can hide the other layers. Then use F.Mask in place of F.Cu: it shows only the pads.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        side: The side whose copper, silkscreen and courtyards the picture shows.
        layers: The names of the layers in place of the layers of the side, the last one on top,
            for example ["B.Cu", "F.Cu", "F.Silkscreen", "Edge.Cuts"]. get_board_info gives the
            names.
        region: The part of the board in mm: [left, top, width, height]. Empty: the outline and
            all footprints.
        ratsnest: Draw the missing connections as white lines. KiCad runs its DRC for this.
        labels: Draw the grid and the names. False: only the board, for a picture to show to a
            person.

    Returns:
        The PNG image, and a text with its region and its layers.
    """

    def draw() -> list[Image | str]:
        found = find_board(project)
        with open_board(found) as opened:
            board = opened.api
            names = layers or default_layers(board, side)
            part = read_region(region) or full_region(board)
            lines = read_ratsnest(board, check_board(board)) if ratsnest else None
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
    region: list[float] | None = None,
) -> list[Image | str] | str:
    """Give a 3D picture of a board with its components, as in the 3D viewer of KiCad.

    Use it to find what a flat picture does not show: a connector that points to the wrong side or
    does not reach the edge, a high part next to a low one, a component on the wrong side, a
    reference below a body, the place of a battery or an antenna. Look at the board from more than
    one direction, for example:

    - the front and the back at an angle (the default tilt)
    - the front with tilt 0 (from above, for the silkscreen)
    - each edge that has a connector: tilt 90, with the turn of the edge

    KiCad makes the picture, and the board does not change. When a window has the board open, the
    picture also has its changes that are not saved: the line "Source" tells it. The picture has no
    perspective, thus equal lengths stay equal. Its layers are those of the plot settings of the
    board (File, Plot): when the silkscreen or the solder mask is not there, look at them.

    KiCad leaves out a component with DNP, and a component whose 3D model it does not find. It
    gives no message for a missing model: export_step lists these components, and
    set_component_model gives a component its model. The bodies come from the 3D models, not from
    the datasheets.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        side: The side of the board that is at the top.
        tilt: The angle in degrees: 0 looks straight at the side, 90 looks at the edge of the board
            with the side at the top.
        turn: The edge that is near, in degrees: 0 the bottom edge of view_board, 90 the left one,
            180 the top one, 270 the right one. 45 is the corner between the bottom and the left
            edge. It is the same for the two sides.
        region: The part of the board in mm: [left, top, width, height], as in view_board. Empty:
            the outline and all footprints. A part that is higher than 15 mm can be cut in the full
            picture: give a larger region.

    Returns:
        The PNG image, and a text with its region and direction, and the components that have no
        body in it because of DNP or because their footprint has no 3D model.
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
