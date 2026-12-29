"""The tools for the base of a board: a new board, its outline, the copper zones and the keepout
areas."""

import asyncio
from collections.abc import Callable
from typing import Any, Literal, Required, TypedDict

from fastmcp.utilities.types import Image
from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import cut_nets, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_outline import OutlineChange, apply_outline, outside
from ..utils.board_reader import number
from ..utils.counts import count_of
from ..utils.documents import find_board, find_project
from ..utils.keepouts import (
    Keepout,
    KeepoutChange,
    NewKeepout,
    apply_keepouts,
    read_keepouts,
)
from ..utils.new_board import Outline
from ..utils.new_board import create_board as make_board
from ..utils.routing import try_change
from ..utils.schematic_edit import check_format
from ..utils.session import open_board
from ..utils.tables import table
from ..utils.tool_errors import error_answer
from ..utils.zones import CopperZone, NewZone, ZoneChange, apply_zones, read_zones


@with_config(ConfigDict(extra="forbid"))
class ZoneInput(TypedDict, total=False):
    """A new copper zone. A value that is not there gets the default of the board editor."""

    net: Required[str]
    layers: Required[list[str]]
    outline: list[list[float]]
    name: str
    priority: int
    clearance: float
    min_width: float
    connection: Literal["thermal", "solid", "none"]
    thermal_gap: float
    spoke_width: float


@with_config(ConfigDict(extra="forbid"))
class KeepoutInput(TypedDict, total=False):
    """A new keepout area. The outline is a list of the corners [x, y] in mm."""

    outline: Required[list[list[float]]]
    layers: list[str]
    forbid: list[Literal["tracks", "vias", "pads", "zones", "footprints"]]
    name: str


@mcp.tool()
async def create_board(
    project: str,
    width: float,
    height: float,
    corner_radius: float = 0,
    copper_layers: int = 2,
    left: float = 100,
    top: float = 50,
) -> str:
    """Make the board of a project that has only a schematic: its layers and a rectangular outline.

    KiCad makes the board with its default rules, and the tool saves it. KiCad also adds the settings
    of a board to the project file. The next step is update_board_from_schematic: it brings the
    footprints and the nets. Then place_footprints, change_zones and route_tracks.

    The rules of the board (clearance, smallest track and via) are the defaults of KiCad:
    change_design_rules sets the rules of the manufacturer. change_board_outline changes the outline
    later.

    The tool refuses a project that has a board, and a schematic in the format of KiCad 10 or older.
    It does not make an outline of a different form: the user draws or imports it in KiCad.

    Args:
        project: The path of the project file (.kicad_pro), the schematic or the project folder.
        width: The width of the board in mm.
        height: The height of the board in mm.
        corner_radius: The radius of the four corners in mm. 0: no rounding.
        copper_layers: The number of the copper layers: 2, 4, 6 and so on to 32.
        left: The left side of the board, in mm from the left side of the page.
        top: The top side of the board, in mm from the top side of the page.

    Returns:
        The path of the new board, its outline and its copper layers.
    """

    def make() -> str:
        found = find_project(project)
        check_format([found.schematic], "schematic")
        make_board(found, Outline(left, top, width, height, corner_radius), copper_layers)
        corners = (
            f"({number(left)}, {number(top)}) to ({number(left + width)}, {number(top + height)})"
        )
        return (
            f"# {found.board.name}\n\n✅ New board, saved: `{found.board}`\n\nThe outline is "
            f"{number(width)} x {number(height)} mm, from {corners}, with "
            f"{count_of(copper_layers, 'copper layer')}. The board is empty: call "
            "update_board_from_schematic."
        )

    try:
        return await asyncio.to_thread(make)
    except Exception as error:
        return error_answer(error, "Error creating the board")


def _outline_text(outline: Outline) -> str:
    right, bottom = outline.left + outline.width, outline.top + outline.height
    return (
        f"{number(outline.width)} x {number(outline.height)} mm, from ({number(outline.left)}, "
        f"{number(outline.top)}) to ({number(right)}, {number(bottom)}), corner radius "
        f"{number(outline.radius)}"
    )


def _change_outline(
    project: str, change: OutlineChange, test_only: bool
) -> list[Image | str] | str:
    found = find_board(project)
    with edit_board(found) as opened:
        trial = try_change(found, opened, lambda board: apply_outline(board, change))
        old, new = trial.applied.old, trial.applied.new
        lost = sorted(outside(opened.api, new) - outside(opened.api, old))
        # For KiCad, copper that is fully outside of the board is only a warning.
        copper = sum(violation.rule == "copper_outside_board" for violation in trial.made)
        if trial.errors or lost or copper:
            reasons = []
            if trial.errors:
                reasons.append(f"{count_of(len(trial.errors), 'new error')} in the DRC")
            if copper:
                reasons.append(f"{count_of(copper, 'copper item')} outside of the new outline")
            if lost:
                reasons.append(f"footprints outside of the new outline: {', '.join(lost)}")
            state = f"❌ Nothing changed: {'; '.join(reasons)}. Move the items first."
        elif test_only:
            state = "✅ The test is complete, with no new error. Nothing changed."
        else:
            apply_outline(opened.api, change)
            if save_board(found, opened):
                state = f"✅ The new outline is saved: `{found.board}`"
            else:
                state = (
                    "✅ The new outline is in the open window of KiCad. The fill of the zones is a "
                    "step of Ctrl+Z of its own. The change is not saved: tell the user to save the "
                    "board."
                )
    parts = [
        f"# {found.board.name}",
        state,
        f"- Old outline: {_outline_text(old)}\n- New outline: {_outline_text(new)}\n- Zones that "
        f"have the new outline: {trial.applied.zones}. Zones that stay: {trial.applied.others}",
        ratsnest_text(trial.old_ratsnest, trial.new_ratsnest),
    ]
    if cut := cut_nets(trial.old_ratsnest, trial.new_ratsnest):
        nets = ", ".join(f"{net} ({count} more)" for net, count in cut.items())
        parts.append(f"⚠️ These nets have more missing connections than before: {nets}.")
    parts.append(violations_text(trial.before, trial.after, trial.made))
    text = "\n\n".join(parts)
    if trial.picture:
        return [Image(data=trial.picture.png, format="png"), text]
    return text


@mcp.tool(output_schema=None)
async def change_board_outline(
    project: str,
    left: float | None = None,
    top: float | None = None,
    width: float | None = None,
    height: float | None = None,
    corner_radius: float | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Change the size, the place or the corners of a rectangular board outline.

    KiCad examines the change first, as in route_tracks: a copy of the board gets the outline, a
    fill and the DRC. A change with a new error does not go to the board, for example a track that is
    too near to the new edge. The tool also refuses an outline that leaves a footprint or copper
    outside.

    - The left and the top side stay when only width or height change. To make the board larger on
      the left, give left and width.
    - A zone with the same outline as the board gets the new outline. The other zones stay: change
      them with change_zones. The holes of the board on Edge.Cuts also stay.
    - The footprints, the tracks and the texts do not move.
    - A window that has the board open gets the change, and the user saves it. With no window, the
      tool saves the board. The tool fills all zones: in a window, one more step of Ctrl+Z.

    The tool refuses an outline that is not a rectangle: the user changes it in the board editor. It
    also refuses a locked outline, and a board in the format of KiCad 10 or older.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        left: The new left side, in mm from the left side of the page. Empty: no change.
        top: The new top side, in mm from the top side of the page.
        width: The new width in mm.
        height: The new height in mm.
        corner_radius: The new radius of the four corners in mm. 0: no rounding.
        test_only: Examine the change, and do not change the board.

    Returns:
        The state of the change, the old and the new outline, the ratsnest before and after, and the
        new violations of the DRC. For a refused change also a PNG image of the errors.
    """
    try:
        change = OutlineChange(left, top, width, height, corner_radius)
        if change == OutlineChange():
            raise InputError("Give a new value of the outline. Nothing changed.")
        return await asyncio.to_thread(_change_outline, project, change, test_only)
    except Exception as error:
        return error_answer(error, "Error changing the outline")


def _zone_table(zones: list[CopperZone]) -> str:
    if not zones:
        return "The board has no copper zones."
    rows = [
        [
            zone.key + (" (locked)" if zone.locked else ""),
            zone.name,
            zone.net,
            str(zone.priority),
            number(zone.clearance),
            ", ".join(number(value) for value in zone.box),
            "; ".join(
                f"{fill.layer}: {fill.area:.0f} mm², {count_of(fill.parts, 'part')}"
                if fill.parts
                else f"{fill.layer}: no fill"
                for fill in zone.fills
            ),
        ]
        for zone in zones
    ]
    return table(["ID", "Name", "Net", "Priority", "Clearance", "Box", "Fill"], rows)


def _keepout_table(areas: list[Keepout]) -> str:
    if not areas:
        return "The board has no keepout areas."
    rows = [
        [
            area.key + (" (locked)" if area.locked else ""),
            area.name,
            ", ".join(area.forbid) + (" (places footprints)" if area.places else ""),
            ", ".join(area.layers),
            ", ".join(number(value) for value in area.box),
        ]
        for area in areas
    ]
    return table(["ID", "Name", "Forbids", "Layers", "Box"], rows)


def _zones_text(board: Any) -> str:
    return "\n\n".join(
        [
            _zone_table(read_zones(board)),
            "## Keepout areas",
            _keepout_table(read_keepouts(board)),
        ]
    )


@mcp.tool()
async def list_zones(project: str) -> str:
    """List the copper zones of a board with their fill, and the keepout areas.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info). The fill is the last fill of KiCad: it can be older than the last change of the
    board. The list has no teardrops, and no zones and areas that are a part of a footprint.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.

    Returns:
        A table with the ID of the zone (for change_zones), its name, its net, its priority, its
        clearance, the box of its outline [left, top, right, bottom] in mm, and for each layer the
        copper area and the number of separate parts. A plane with more than one part is cut: look
        at it (view_board), and connect the parts with vias or move the tracks that cut it.
        Then a table with the ID of each keepout area (for change_keepouts), the items that it
        forbids, its layers and its box.
    """

    def read() -> str:
        found = find_board(project)
        with open_board(found) as opened:
            zones, source = _zones_text(opened.api), opened.source.text()
        return f"# {found.board.name}\n\n{source}\n\n{zones}"

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the zones")


def _change(
    project: str, apply: Callable[[Any], Any], noun: str, test_only: bool
) -> list[Image | str] | str:
    """Examine a change of the zones or of the keepout areas on a copy, then make it."""
    found = find_board(project)
    with edit_board(found) as opened:
        trial = try_change(found, opened, apply)
        done = f"{count_of(trial.applied.added, noun)}, {trial.applied.removed} removed"
        if trial.errors:
            state = (
                f"❌ Nothing changed: the change makes {count_of(len(trial.errors), 'new error')} in "
                "the DRC."
            )
        elif test_only:
            state = f"✅ The test is complete, with no new error: {done}. Nothing changed."
        else:
            apply(opened.api)
            if save_board(found, opened):
                state = f"✅ {done}. Saved: `{found.board}`"
            else:
                state = (
                    f"✅ {done}, in the open window of KiCad. The fill of the zones is a step of "
                    "Ctrl+Z of its own. The change is not saved: tell the user to save the board."
                )
        zones = _zones_text(opened.api)
    parts = [f"# {found.board.name}", state, ratsnest_text(trial.old_ratsnest, trial.new_ratsnest)]
    if cut := cut_nets(trial.old_ratsnest, trial.new_ratsnest):
        nets = ", ".join(f"{net} ({count} more)" for net, count in cut.items())
        parts.append(f"⚠️ These nets have more missing connections than before: {nets}.")
    parts += [
        violations_text(trial.before, trial.after, trial.made),
        "## The zones of the board now",
        zones,
    ]
    text = "\n\n".join(parts)
    if trial.picture:
        return [Image(data=trial.picture.png, format="png"), text]
    return text


@mcp.tool(output_schema=None)
async def change_zones(
    project: str,
    add: list[ZoneInput] | None = None,
    remove: list[str] | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Add copper zones to a board, for example the ground plane, and remove zones.

    KiCad examines the change first, as in route_tracks: a copy of the board gets the zones, a fill
    and the DRC. A change with a new error does not go to the board.

    - Usual: one ground zone on each outer layer over the full board (no outline), then the vias that
      connect the two (route_tracks with a single point).
    - KiCad cuts the fill at the outline of the board, and keeps the clearance of each other net.
      A part of the fill with no pad of the net goes away.
    - A small zone in a larger one of a different net needs a higher priority.
    - To change a zone, remove it and add it again in one call.
    - A window that has the board open gets the change, and the user saves it. With no window, the
      tool saves the board. The tool fills all zones: in a window, one more step of Ctrl+Z.

    change_keepouts makes the areas with no copper. The tool refuses the removal of a locked zone,
    and a board in the format of KiCad 10 or older.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        add: The new zones, for example {"net": "GND", "layers": ["F.Cu", "B.Cu"]}. "outline" is a
            list of the corners [x, y] in mm; with no outline, the zone covers the full board.
            Default sizes in mm: clearance 0.5, min_width 0.25, thermal_gap 0.5, spoke_width 0.5.
            "connection" tells how the pads of the net connect: thermal (spokes, for the soldering),
            solid, or none.
        remove: The IDs of the zones to remove (list_zones).
        test_only: Examine the change, and do not change the board.

    Returns:
        The state of the change, the ratsnest before and after, the new violations of the DRC, and
        the zones with their copper area and their separate parts. For a refused change also a
        PNG image of the errors.
    """
    try:
        change = ZoneChange(
            tuple(
                NewZone(
                    **{
                        **zone,
                        "layers": tuple(zone["layers"]),
                        "outline": tuple(map(tuple, zone.get("outline", ()))),
                    }
                )
                for zone in add or []
            ),
            tuple(remove or ()),
        )
        if not change.zones and not change.removals:
            raise InputError("Give a zone to add or to remove. Nothing changed.")
        return await asyncio.to_thread(
            _change, project, lambda board: apply_zones(board, change), "new zone", test_only
        )
    except Exception as error:
        return error_answer(error, "Error changing the zones")


@mcp.tool(output_schema=None)
async def change_keepouts(
    project: str,
    add: list[KeepoutInput] | None = None,
    remove: list[str] | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Add keepout areas to a board, for example below an antenna, and remove them.

    A keepout area (a rule area of KiCad) forbids items on its layers. The fill of the copper zones
    stays out of it, and the DRC gives an error for each other item that it forbids. Take the size
    of the area from the datasheet of the part, for example of the antenna.

    KiCad examines the change first, as in change_zones: a copy of the board gets the areas, a
    fill and the DRC. A change with a new error does not go to the board. The area must be free:

    - Move or remove the tracks, the vias and the footprints in it first (route_tracks,
      place_footprints). A ground via in the area has no plane after the fill: this is an error too.
    - The pads of the antenna are usually in its area: do not forbid "pads" and "footprints" there.
    - An area can cut a plane into parts, or cut the way of a return current: look at the parts of
      the fill in the answer.
    - To change an area, remove it and add it again in one call.
    - A window that has the board open gets the change, and the user saves it. With no window, the
      tool saves the board. The tool fills all zones: in a window, one more step of Ctrl+Z.

    The tool refuses the removal of a locked area, and a board in the format of KiCad 10 or older.
    It does not show the areas that are a part of a footprint.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        add: The new areas, for example {"outline": [[100, 50], [110, 50], [110, 58], [100, 58]],
            "name": "antenna"}. "layers" are copper layers; with no layers, the area is on all
            copper layers. "forbid" has one or more of tracks, vias, pads, zones and footprints;
            the default is tracks, vias and zones.
        remove: The IDs of the areas to remove (list_zones).
        test_only: Examine the change, and do not change the board.

    Returns:
        The state of the change, the ratsnest before and after, the new violations of the DRC, the
        zones with their copper area and their separate parts, and the keepout areas. For a
        refused change also a PNG image of the errors.
    """
    try:
        change = KeepoutChange(
            tuple(
                NewKeepout(
                    outline=tuple(map(tuple, area["outline"])),
                    **{key: tuple(area[key]) for key in ("layers", "forbid") if key in area},
                    name=area.get("name", ""),
                )
                for area in add or []
            ),
            tuple(remove or ()),
        )
        if not change.areas and not change.removals:
            raise InputError("Give a keepout area to add or to remove. Nothing changed.")
        return await asyncio.to_thread(
            _change,
            project,
            lambda board: apply_keepouts(board, change),
            "new keepout area",
            test_only,
        )
    except Exception as error:
        return error_answer(error, "Error changing the keepout areas")
