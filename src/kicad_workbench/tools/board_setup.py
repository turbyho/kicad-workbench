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
from ..utils.documents import find_board, find_project, one_change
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
from ..utils.tool_inputs import Corner, Point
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
    outline: list[Point]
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

    outline: Required[list[Point]]
    layers: list[str]
    forbid: list[Literal["tracks", "vias", "pads", "zones", "footprints"]]
    name: str


@with_config(ConfigDict(extra="forbid"))
class ShapeInput(TypedDict, total=False):
    """A closed form in mm: corners [x, y] or [x, y, radius], or a circle with its center."""

    corners: list[Corner]
    x: float
    y: float
    diameter: float


@mcp.tool(output_schema=None)
async def create_board(
    project: str,
    width: float,
    height: float,
    corner_radius: float = 0,
    copper_layers: int = 2,
    left: float = 100,
    top: float = 50,
) -> str:
    """Make the board of a project that has only a schematic: the layers and a rectangular outline.

    The next step is update_board_from_schematic. change_board_shape gives other forms.

    Args:
        project: The project folder, or a file of the project.
        width: In mm.
        height: In mm.
        corner_radius: In mm.
        copper_layers: 2, 4, 6 and so on to 32.
        left: The left edge of the board on the page, in mm.
        top: The top edge of the board on the page, in mm.
    """

    def make() -> str:
        found = find_project(project)
        check_format([found.schematic], "schematic")
        outline = Outline(left, top, width, height, corner_radius)
        with one_change(found):
            make_board(found, outline, copper_layers)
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

    Zones over the full board follow the outline. Footprints, tracks and texts do not move. KiCad
    examines the change on a copy first: a new error of the DRC refuses it.

    Args:
        project: The project folder, or a file of the project.
        left: The new left edge in mm. Default for all sizes: no change.
        top: The new top edge in mm.
        width: The new width in mm.
        height: The new height in mm.
        corner_radius: The new radius in mm.
        test_only: Examine the change, and do not make it.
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
    """Give a board an outline of any form, and add or remove cutouts.

    get_board_info gives the present shape in the same form. A shape is a list of corners [x, y] or
    [x, y, radius] in their sequence, or a circle. A notch at the edge is a part of the outline,
    not a cutout. A mounting hole is a component (Mechanical:MountingHole), not a cutout. KiCad
    examines the change on a copy first: a new error of the DRC refuses it.

    Args:
        project: The project folder, or a file of the project.
        outline: The full new outline, for example {"corners": [[100, 50, 2], [140, 50, 2],
            [140, 80], [100, 80]]} or {"x": 120, "y": 70, "diameter": 40}. Default: no
            change.
        add_cutouts: New cutouts, in the form of the outline.
        remove_cutouts: The IDs of cutouts (get_board_info).
        test_only: Examine the change, and do not make it.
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


@mcp.tool(output_schema=None)
async def list_zones(project: str) -> str:
    """List the copper zones of a board with their fill, and the keepout areas.

    Args:
        project: The project folder, or a file of the project.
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


@mcp.tool(output_schema=None)
async def fill_zones(project: str) -> str:
    """Fill all copper zones of a board again, as the key B of the board editor.

    Use it after place_footprints, move_footprints and update_board_from_schematic. The tools that
    add tracks, zones or vias fill the zones themselves.

    Args:
        project: The project folder, or a file of the project.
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
    """Add copper zones, for example a ground plane, and remove zones.

    Route the tracks first: with no track, a pad can have no room for its spokes
    ("starved_thermal"). For an exposed pad, add a small zone over it with "connection": "solid"
    and a higher priority. To change a zone, remove it and add it in one call. KiCad examines the
    change on a copy first: a new error of the DRC refuses it.

    Args:
        project: The project folder, or a file of the project.
        add: For example {"net": "GND", "layers": ["F.Cu", "B.Cu"]}. outline: corners [x, y]
            in mm, default the full board. connection: thermal (default), solid or none.
            Defaults in mm: clearance 0.5, min_width 0.25, thermal_gap 0.5, spoke_width 0.5.
        remove: The IDs of zones (list_zones).
        test_only: Examine the change, and do not make it.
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
    """Add areas with no copper to a board, for example below an antenna, and remove them.

    Take the size from the datasheet. The area must be free of the items that it forbids. Do not
    forbid pads and footprints around an antenna: its own pads are there. KiCad examines the change
    on a copy first: a new error of the DRC refuses it.

    Args:
        project: The project folder, or a file of the project.
        add: For example {"outline": [[100, 50], [110, 50], [110, 58], [100, 58]], "name":
            "antenna"}. layers: default all copper layers. forbid: some of tracks, vias,
            pads, zones, footprints; default tracks, vias, zones.
        remove: The IDs of areas (list_zones).
        test_only: Examine the change, and do not make it.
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
