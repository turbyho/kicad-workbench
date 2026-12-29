"""The tools for the routing: the copper of a region, and new or removed tracks."""

import asyncio
import dataclasses
from typing import Required, TypedDict

from fastmcp.utilities.types import Image
from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import cut_nets, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_picture import Region
from ..utils.board_reader import number, read_copper
from ..utils.counts import count_of
from ..utils.documents import find_board
from ..utils.routing import Applied, Change, Removal, Route, Trial, apply_change, try_change
from ..utils.session import open_board
from ..utils.tables import matches, page
from ..utils.tool_errors import error_answer


@with_config(ConfigDict(extra="forbid"))
class RouteInput(TypedDict, total=False):
    """A path of one net. The sizes that are not there come from the net class."""

    net: Required[str]
    layer: Required[str]
    points: Required[list[str | list[float | str]]]
    width: float
    via_diameter: float
    via_drill: float


@with_config(ConfigDict(extra="forbid"))
class RemovalInput(TypedDict, total=False):
    """The tracks and vias of a net, all or only the ones that are fully in the region."""

    net: Required[str]
    region: list[float]


def _region(values: list[float] | None) -> Region | None:
    if values is None:
        return None
    if len(values) != 4 or values[2] <= 0 or values[3] <= 0:
        raise InputError("The region has 4 numbers: left, top, width, height.")
    return Region(*values)


@mcp.tool()
async def list_copper(
    project: str, region: list[float] | None = None, match: str = "", start: int = 1
) -> str:
    """List the pads, the tracks and the vias of a board with their places, to plan a path.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info). It does not give the zones: route_tracks fills them again after a change, and a
    zone of a different net then makes room for the track.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        region: The part of the board in mm: [left, top, width, height]. An item counts when its box
            touches the region. Empty: the full board.
        match: Only the items of this net, or this pad ("U3.4"). It must match the full text; * is
            any text and ? is one character. Upper case and lower case are equal. Empty: all.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        A table with the item, its net, its copper layers, its place (the center, or the two ends
        of a track), its width or its size, and its box [left, top, right, bottom] in mm. The box
        includes the rotation of a pad.
    """

    def read() -> str:
        found = find_board(project)
        part = _region(region)
        with open_board(found) as opened:
            items = read_copper(opened.api)
            source = opened.source.text()
        inside = [item for item in items if part is None or item.touches(part)]
        rows = [
            [
                item.name + (" (locked)" if item.locked else ""),
                item.net,
                ", ".join(item.layers),
                " to ".join(f"{number(x)}, {number(y)}" for x, y in item.places),
                item.size,
                ", ".join(number(value) for value in item.box),
            ]
            for item in inside
            if matches(match, item.net, item.name)
        ]
        titles = ["Item", "Net", "Layers", "Place", "Size", "Box"]
        return (
            f"# {found.board.name}\n\n{source}\n\n{page(titles, rows, len(inside), 'item', start)}"
        )

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the copper")


def _done(applied: Applied) -> str:
    parts = []
    if applied.tracks or applied.vias:
        parts.append(
            f"{count_of(applied.tracks, 'new track')} ({applied.length:.1f} mm) and "
            f"{count_of(applied.vias, 'new via')}"
        )
    if applied.removed:
        parts.append(f"{count_of(applied.removed, 'item')} removed")
    return ", ".join(parts)


def _comparison(trial: Trial) -> str:
    text = [ratsnest_text(trial.old_ratsnest, trial.new_ratsnest)]
    if trial.applied.locked:
        text.append(f"⚠️ {count_of(trial.applied.locked, 'locked item')} did not change.")
    if trial.applied.tracks and (cut := cut_nets(trial.old_ratsnest, trial.new_ratsnest)):
        nets = ", ".join(f"{net} ({count} more)" for net, count in cut.items())
        text.append(f"⚠️ These nets have more missing connections than before: {nets}.")
    text.append(violations_text(trial.before, trial.after, trial.made))
    return "\n\n".join(text)


def _route(project: str, change: Change, test_only: bool) -> list[Image | str] | str:
    found = find_board(project)
    with edit_board(found) as opened:
        trial = try_change(found, opened, lambda board: apply_change(board, change))
        if trial.errors:
            state = (
                f"❌ Nothing changed: the change makes {count_of(len(trial.errors), 'new error')} in the "
                "DRC. Change the path, then try again."
            )
        elif test_only:
            state = f"✅ The test is complete, with no new error: {_done(trial.applied)}. "
            state += "Nothing changed."
        else:
            applied = apply_change(opened.api, change)
            if save_board(found, opened):
                state = f"✅ {_done(applied)}. Saved: `{found.board}`"
            else:
                state = (
                    f"✅ {_done(applied)}, in the open window of KiCad. The fill of the zones is a "
                    "step of Ctrl+Z of its own. The change is not saved: tell the user to save the "
                    "board."
                )
    text = f"# {found.board.name}\n\n{state}\n\n{_comparison(trial)}"
    if not (picture := trial.picture):
        return text
    region = ", ".join(number(value) for value in dataclasses.astuple(picture.region))
    text += (
        f"\n\nThe picture shows the path that did not go to the board: the new copper in yellow, and "
        f"{picture.errors} of {count_of(len(trial.errors), 'error')} in a circle. Layer "
        f"{picture.layer}, region [{region}], seen from the front."
    )
    return [Image(data=picture.png, format="png"), text]


@mcp.tool(output_schema=None)
async def route_tracks(
    project: str,
    routes: list[RouteInput] | None = None,
    remove: list[RemovalInput] | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Add the tracks and the vias of your paths to a board, and remove tracks.

    You plan the path, and KiCad examines it. The tool makes the change on a copy of the board
    first, fills the zones and runs the DRC with all rules of the project. A path with a new error
    does not go to the board: the answer gives each error with its place, and a picture
    of the wrong path. Thus an attempt is cheap, and a wrong path is no damage.

    How to route:

    1. Look at the board (view_board, get_ratsnest) and get the exact places (list_copper).
    2. Start with the supplies and the critical signals (RF, clocks, fast buses, sensitive analog
       nodes). They show if the placement is good. When they need long ways or many vias, move
       the parts (move_footprints) before you route the rest.
    3. Route some nets in one call. Then look at the picture. When a net is in the way, remove it
       and route it again: "remove" and "routes" of one call are one change.

    Use segments of 0, 45 or 90 degrees, and no acute angles. Select the width of a supply from its
    current, not from the net class.

    - A window that has the board open gets the change, and the user saves it. With no window, the
      tool saves the board.
    - The tool fills all zones, as the key B of KiCad. In a window, this is one more step of
      Ctrl+Z.
    - A warning does not stop the change, for example "track_dangling" for a path that ends at no
      pad.
    - A net can lose connections, for example when a track cuts a ground zone: the answer tells it.
      Route the track on a different way, or connect the parts of the zone with vias.
    - KiCad does not give each conflict of a track at the same time. Thus the next attempt can show
      an error at an other place of the same track.
    - A point with a layer as the only point of a path is a single via, for example to connect a
      ground zone of the two sides: {"net": "GND", "layer": "B.Cu", "points": [[186, 104, "F.Cu"]]}.
    - Locked tracks stay. A violation that the user excluded comes back when you remove its track or
      via and route it again: the exclusion is for the old item.

    The tool refuses a board in the format of KiCad 10 or older (ask the user if the project moves
    to KiCad 11: convert_project).

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        routes: The paths, for example {"net": "+12V", "layer": "B.Cu", "width": 1, "points":
            ["J5.1", [183.5, 89], [183.5, 101], "C3.2"]}. A point is a pad, or [x, y] in mm from
            the top left corner of the page, Y downwards. A point [x, y, "F.Cu"] makes a through
            via, and the path continues on that layer. The width, via_diameter and via_drill are in
            mm; their default is the net class.
        remove: The copper to remove, for example {"net": "+12V", "region": [180, 85, 10, 20]}. With
            no region: all tracks and vias of the net. A track counts when its two ends are in the
            region.
        test_only: Examine the change, and do not change the board. Use it to compare two paths.

    Returns:
        The state of the change, the ratsnest before and after (for a path that did not go to the
        board: with that path), and the new violations of the DRC. For a refused path also a PNG
        image of the path and the errors.
    """
    try:
        change = Change(
            tuple(
                Route(**{**route, "points": tuple(map(_point, route["points"]))})
                for route in routes or []
            ),
            tuple(Removal(item["net"], _region(item.get("region"))) for item in remove or []),
        )
        if not change.routes and not change.removals:
            raise InputError("Give a path or the copper to remove. Nothing changed.")
        return await asyncio.to_thread(_route, project, change, test_only)
    except Exception as error:
        return error_answer(error, "Error routing the tracks")


def _point(point: str | list[float | str]) -> str | tuple:
    return point if isinstance(point, str) else tuple(point)
