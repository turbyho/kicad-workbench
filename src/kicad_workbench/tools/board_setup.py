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
from ..utils.board_shape import Form, ShapeChange, apply_shape, off_board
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
from ..utils.zones import (
    CopperZone,
    NewZone,
    ZoneChange,
    apply_zones,
    new_fill,
    read_zones,
)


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


@with_config(ConfigDict(extra="forbid"))
class ShapeInput(TypedDict, total=False):
    """A closed form in mm: corners [x, y] or [x, y, radius], or a circle with its center."""

    corners: list[list[float]]
    x: float
    y: float
    diameter: float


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
    change_board_shape gives the board an other form, for example with notches.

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
        f"- Outline: {number(outline.width)} x {number(outline.height)} mm, from ({number(outline.left)}, "
        f"{number(outline.top)}) to ({number(right)}, {number(bottom)}), corner radius "
        f"{number(outline.radius)}"
    )


def _change_outline(
    project: str,
    apply: Callable[[Any], Any],
    outside_of: Callable[[Any, Any], set[str]],
    text_of: Callable[[Any], str],
    test_only: bool,
) -> list[Image | str] | str:
    """Examine a change of the outline on a copy, then make it.

    Args:
        project: The path of the board or its project.
        apply: The change of a board of kicad-python. It gives the old and the new outline.
        outside_of: The footprints of a board that are outside of an outline.
        text_of: The text of an outline.
        test_only: Do not change the board.
    """
    found = find_board(project)
    with edit_board(found) as opened:
        trial = try_change(found, opened, apply)
        old, new = trial.applied.old, trial.applied.new
        lost = sorted(outside_of(opened.api, new) - outside_of(opened.api, old))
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
            apply(opened.api)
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
        f"Before:\n\n{text_of(old)}\n\nNew:\n\n{text_of(new)}",
        f"Zones that have the new outline: {trial.applied.zones}. Zones that stay: "
        f"{trial.applied.others}",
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

    The tool refuses an outline that is not a rectangle: change_board_shape changes it. It also
    refuses a locked outline, and a board in the format of KiCad 10 or older.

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
        return await asyncio.to_thread(
            _change_outline,
            project,
            lambda board: apply_outline(board, change),
            outside,
            _outline_text,
            test_only,
        )
    except Exception as error:
        return error_answer(error, "Error changing the outline")


def _form(shape: ShapeInput) -> Form:
    corners, circle = shape.get("corners"), [shape.get(name) for name in ("x", "y", "diameter")]
    if corners and circle == [None] * 3:
        if any(len(corner) not in (2, 3) for corner in corners):
            raise InputError("A corner is [x, y] or [x, y, radius] in mm. Nothing changed.")
        return Form(
            tuple((*corner[:2], corner[2] if len(corner) == 3 else 0) for corner in corners)
        )
    if corners or None in circle:
        raise InputError("A shape has corners, or x, y and diameter of a circle. Nothing changed.")
    return Form(circle=tuple(circle))


@mcp.tool(output_schema=None)
async def change_board_shape(
    project: str,
    outline: ShapeInput | None = None,
    add_cutouts: list[ShapeInput] | None = None,
    remove_cutouts: list[str] | None = None,
    test_only: bool = False,
) -> list[Image | str] | str:
    """Give the board an outline of any form (notches, rounded or cut corners, a circle), and add or
    remove cutouts in the board.

    get_board_info gives the present shape in the same form: change its corners, and give the full new
    outline. For a rectangle, change_board_outline is easier. Get the dimensions from the user or from
    the drawing of the enclosure: do not guess them.

    A shape is a list of corners [x, y] or [x, y, radius] in mm, in their sequence around, or a circle.
    A corner with a radius becomes an arc that touches its two sides:

    - A notch at the edge is a part of the outline: four more corners.
    - A cut corner is two corners.
    - A slot is a rectangle whose radius is one half of its short side.

    A mounting hole is not a cutout. It is a component: place the symbol Mechanical:MountingHole (or
    MountingHole_Pad for a connection to GND) with a footprint of the library MountingHole, then call
    update_board_from_schematic and place_footprints. Thus the schematic and the board stay equal.

    KiCad examines the change first, as in route_tracks: a copy of the board gets the shape, a fill
    and the DRC. A change with a new error does not go to the board. The tool also refuses a shape that
    leaves a footprint or copper outside or in a cutout, a cutout that is not fully in the outline (make
    it a notch), an outline that crosses itself, and a locked outline.

    - A zone with the four corners of the box of the old outline gets the box of the new one. KiCad
      fills only the copper that is on the board. The other zones stay.
    - The footprints, the tracks and the texts do not move. The old cutouts stay.
    - The path of the change (an open window, the save, an older format) is as in
      change_board_outline.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        outline: The full new outline, for example {"corners": [[100, 50, 2], [140, 50, 2], [140, 70],
            [130, 70], [130, 80], [100, 80, 2]]} or {"x": 120, "y": 70, "diameter": 40}. Empty: the
            outline stays.
        add_cutouts: The new cutouts, as the outline.
        remove_cutouts: The IDs of cutouts to remove, from get_board_info.
        test_only: Examine the change, and do not change the board.

    Returns:
        The state of the change, the old and the new shape, the ratsnest before and after, and the new
        violations of the DRC. For a refused change also a PNG image of the errors.
    """
    try:
        if not (outline or add_cutouts or remove_cutouts):
            raise InputError("Give an outline or a cutout. Nothing changed.")
        change = ShapeChange(
            _form(outline) if outline else None,
            tuple(map(_form, add_cutouts or [])),
            tuple(remove_cutouts or []),
        )
        return await asyncio.to_thread(
            _change_outline,
            project,
            lambda board: apply_shape(board, change),
            off_board,
            lambda shape: shape.text(),
            test_only,
        )
    except Exception as error:
        return error_answer(error, "Error changing the shape of the board")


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
    board (fill_zones makes a new one). The list has no teardrops, and no zones and areas that are a part of a footprint.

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


@mcp.tool()
async def fill_zones(project: str) -> str:
    """Fill all copper zones of a board again, as the key B of the board editor.

    Use it after a change that does not fill the zones (place_footprints, move_footprints,
    update_board_from_schematic, a change of the user), and when run_drc tells that a fill is old.
    The tools that examine a change on a copy (route_tracks, change_zones and others) fill the zones
    themselves.

    - The tool does not run the DRC: call run_drc after it.
    - A window that has the board open gets the fill as one step of Ctrl+Z, and the user saves it.
      With no window, the tool saves the board, but only when the copper changed.
    - The tool refuses a board in the format of KiCad 10 or older.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.

    Returns:
        The number of the zones whose copper changed, and the zones as in list_zones.
    """

    def fill() -> str:
        found = find_board(project)
        with edit_board(found) as opened:
            changed, count = new_fill(opened.api)
            if not count:
                state = "Nothing changed."
            elif not changed:
                state = "✅ The fill of all zones was correct. The copper did not change."
            else:
                state = f"✅ New copper in {changed} of {count_of(count, 'zone')}"
                if save_board(found, opened):
                    state += f". Saved: `{found.board}`"
                else:
                    state += (
                        ", in the open window of KiCad. The change is not saved: tell the user to "
                        "save the board."
                    )
            zones = _zone_table(read_zones(opened.api))
        return f"# {found.board.name}\n\n{state}\n\n{zones}"

    try:
        return await asyncio.to_thread(fill)
    except Exception as error:
        return error_answer(error, "Error filling the zones")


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

    When the DRC gives "starved_thermal", a pad has no room for its spokes. Route the tracks before the
    zones, and connect the pad with a track. For the exposed pad of a chip, add a small zone of the
    same net over the pad, with "connection": "solid" and a higher priority.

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
