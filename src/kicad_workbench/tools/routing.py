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
from ..utils.board_picture import read_region
from ..utils.board_reader import number, read_copper
from ..utils.counts import count_of
from ..utils.documents import find_board
from ..utils.routing import Applied, Change, Removal, Route, Trial, apply_change, try_change
from ..utils.session import open_board
from ..utils.tables import matches, page
from ..utils.tool_errors import error_answer
from ..utils.tool_inputs import Point, RegionInput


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
    """The tracks and vias of a net: all, the ones that are fully in the region, or the one
    with its middle at a point. layer: only the tracks of this layer."""

    net: Required[str]
    region: RegionInput
    at: Point
    layer: str


@mcp.tool(output_schema=None)
async def list_copper(
    project: str, region: RegionInput | None = None, match: str = "", start: int = 1
) -> str:
    """List the pads, the tracks and the vias of a board with their exact places, to plan a path.

    Args:
        project: The project folder, or a file of the project.
        region: Only the items that touch [left, top, width, height] in mm.
        match: Only this net or pad ("U3.4"); * and ? are wildcards.
        start: The first row; one answer has up to 200.
    """

    def read() -> str:
        found = find_board(project)
        part = read_region(region)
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
    """Add the tracks and the vias of your paths, and remove tracks.

    You plan the path (view_board, list_copper), and KiCad examines it on a copy of the board: a
    new error of the DRC refuses it, and the answer shows the place in a picture. Thus an attempt
    is cheap.

    Route the supplies and the critical signals (RF, clocks, fast buses) first. When they need long
    ways, move the parts. To route a net again, use remove and routes in one call. Use angles of 45
    or 90 degrees, and take the width of a supply from its current. The answer names nets that lost
    connections, for example a ground zone that a track cuts. A via to a plane that is not there yet
    gives the warning via_dangling until change_zones.

    Args:
        project: The project folder, or a file of the project.
        routes: For example {"net": "+12V", "layer": "B.Cu", "width": 1, "points": ["J5.1",
            [183.5, 89], [183.5, 101], "C3.2"]}. A point is a pad or [x, y] (give [x, y] when a
            footprint has more than one pad with the number, as a SOT-223). [x, y, "F.Cu"]
            makes a via, and the path continues on that layer; as the only point, it is a
            single via. Default sizes: the net class.
        remove: For example {"net": "+12V", "region": [180, 85, 10, 20]}. No region: the
            full net. A track counts when its two ends are in the region. For one track or via,
            give "at": [x, y], its middle. "layer" takes only the tracks of that layer.
        test_only: Examine the change, and do not make it.
    """
    try:
        change = Change(
            tuple(
                Route(**{**route, "points": tuple(map(_point, route["points"]))})
                for route in routes or []
            ),
            tuple(map(_removal, remove or [])),
        )
        if not change.routes and not change.removals:
            raise InputError("Give a path or the copper to remove. Nothing changed.")
        return await asyncio.to_thread(_route, project, change, test_only)
    except Exception as error:
        return error_answer(error, "Error routing the tracks")


def _removal(item: RemovalInput) -> Removal:
    if "at" in item and "region" in item:
        raise InputError("Give a region or a point (at), not the two. Nothing changed.")
    at = tuple(item["at"]) if "at" in item else None
    return Removal(item["net"], read_region(item.get("region")), at, item.get("layer", ""))


def _point(point: str | list[float | str]) -> str | tuple:
    return point if isinstance(point, str) else tuple(point)
