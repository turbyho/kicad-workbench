"""The tools that change a board: the placement of the footprints."""

import asyncio
from collections.abc import Callable
from typing import Literal, TypedDict

from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import new_violations, ratsnest_text, violations_text
from ..utils.board_edit import (
    Placement,
    edit_board,
    find_footprints,
    place_footprints,
    save_board,
    turned_group,
)
from ..utils.board_reader import Footprint, number
from ..utils.counts import count_of
from ..utils.documents import find_board
from ..utils.drc import check_copy
from ..utils.ratsnest import read_ratsnest
from ..utils.tables import table
from ..utils.tool_errors import error_answer


@with_config(ConfigDict(extra="forbid"))
class PlacementChange(TypedDict, total=False):
    """The new placement of a footprint. A value that is not there does not change."""

    x: float
    y: float
    rotation: float
    side: Literal["front", "back"]
    locked: bool


def _state(footprint: Footprint) -> str:
    text = f"{number(footprint.x)}, {number(footprint.y)}, {number(footprint.rotation)}°"
    return f"{text}, {footprint.side}{', locked' if footprint.locked else ''}"


def _place(
    project: str,
    references: list[str],
    placements: Callable[[dict[str, Footprint]], dict[str, Placement]],
) -> str:
    found = find_board(project)
    with edit_board(found) as opened:
        board = opened.api
        new = placements(find_footprints(board, references))
        before = check_copy(found, opened)
        old_ratsnest = read_ratsnest(board, before)
        changes = place_footprints(board, new, "Place footprints")
        saved = save_board(found, opened)
        after = check_copy(found, opened)
        ratsnest = ratsnest_text(old_ratsnest, read_ratsnest(board, after))
    made = new_violations(before, after, zones=False)  # A move does not fill the zones.
    placed = count_of(len(changes), "footprint")
    if saved:
        state = f"✅ {placed} placed and saved: `{found.board}`"
    else:
        steps = "one step"
        if any(old.side != now.side for old, now in changes.values()):
            steps = "not more than two steps (the change of the side is a step of its own)"
        state = (
            f"✅ {placed} placed in the open window of KiCad, as {steps} of Ctrl+Z. The change is "
            "not saved: tell the user to save the board."
        )
    rows = [[reference, _state(old), _state(now)] for reference, (old, now) in changes.items()]
    return (
        f"# {found.board.name}\n\n{state}\n\n{table(['Reference', 'Before', 'After'], rows)}\n\n"
        f"{ratsnest}\n\n{violations_text(before, after, made)}"
    )


@mcp.tool(output_schema=None, name="place_footprints")
async def place_footprints_tool(project: str, changes: dict[str, PlacementChange]) -> str:
    """Set the position, the rotation, the side and the lock of footprints.

    Place the main parts and the connectors first, and examine the direction of the connectors with
    view_board_3d before you route. The answer gives the change of the ratsnest and
    the new violations of the DRC. Tracks do not move with a footprint, and zones keep their old
    fill (fill_zones). Ask the user before you unlock a footprint.

    Args:
        project: The project folder, or a file of the project.
        changes: For each reference, for example {"U1": {"x": 100, "y": 80.5, "rotation":
            90}, "C1": {"side": "back"}}. x and y are the anchor of the footprint.
    """
    try:
        if not changes or not all(changes.values()):
            raise InputError("Give a change for each footprint. Nothing changed.")
        new = {reference: Placement(**change) for reference, change in changes.items()}
        return await asyncio.to_thread(_place, project, list(new), lambda _: new)
    except Exception as error:
        return error_answer(error, "Error placing the footprints")


@mcp.tool(output_schema=None)
async def move_footprints(
    project: str,
    references: list[str],
    dx: float = 0,
    dy: float = 0,
    rotation: float = 0,
    around: str = "",
) -> str:
    """Move and turn a group of footprints as one part, for example an IC with its capacitors.

    The answer and the limits are as with place_footprints.

    Args:
        project: The project folder, or a file of the project.
        references: The footprints of the group.
        dx: The move to the right in mm.
        dy: The move downwards in mm.
        rotation: The angle; the group turns before it moves.
        around: The reference of the center of the rotation. Default: the center of the
            group.
    """
    try:
        group = list(dict.fromkeys(references))
        if not group or not (dx or dy or rotation):
            raise InputError("Give the footprints, and a move or a rotation. Nothing changed.")
        if around and around not in group:
            raise InputError(f"{around} is not in the group. Nothing changed.")
        return await asyncio.to_thread(
            _place, project, group, lambda now: turned_group(now, dx, dy, rotation, around)
        )
    except Exception as error:
        return error_answer(error, "Error moving the footprints")
