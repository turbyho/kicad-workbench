"""The tools that change a board: the placement of the footprints."""

import asyncio
from collections.abc import Callable
from typing import Literal, TypedDict

from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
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
from ..utils.drc import UNCONNECTED, check_board, limited_rules
from ..utils.ratsnest import Ratsnest, read_ratsnest
from ..utils.tables import table
from ..utils.tool_errors import error_answer
from ..utils.violations import CheckResult, Violation, violation_table


@with_config(ConfigDict(extra="forbid"))
class PlacementChange(TypedDict, total=False):
    """The new placement of a footprint. A value that is not there does not change."""

    x: float
    y: float
    rotation: float
    side: Literal["front", "back"]
    locked: bool


def _keys(result: CheckResult) -> dict[tuple, Violation]:
    """The violations without the ratsnest, by their rule and their items."""
    return {
        (violation.rule, frozenset(violation.ids)): violation
        for violation in result.violations
        if violation.rule != UNCONNECTED and violation.severity != "excluded"
    }


def _new_violations(before: CheckResult, after: CheckResult) -> str:
    """The violations that the change made. The fill of a zone is old after a move: the zones
    do not count."""
    old, new = _keys(before), _keys(after)
    made = [
        violation
        for key, violation in new.items()
        if key not in old and not any(item.startswith("Zone") for item in violation.items)
    ]
    gone = sum(key not in new for key in old)
    text = f"{count_of(len(made), 'new violation')} of the DRC, {gone} gone."
    if limited := set(limited_rules(before)) | set(limited_rules(after)):
        text += f" KiCad did not count all violations of {', '.join(sorted(limited))}."
    if not made:
        return text
    return f"⚠️ {text}\n\n{violation_table(made)}"


def _ratsnest_text(before: Ratsnest, after: Ratsnest) -> str:
    rows = [[name, *(_numbers(value))] for name, value in (("Before", before), ("After", after))]
    return table(["Ratsnest", "Missing connections", "Length (mm)", "Crossings"], rows)


def _numbers(ratsnest: Ratsnest) -> list[str]:
    return [
        str(len(ratsnest.connections)),
        f"{ratsnest.length:.1f}",
        str(len(ratsnest.crossings())),
    ]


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
        before = check_board(board)
        old_ratsnest = read_ratsnest(board, before)
        changes = place_footprints(board, new, "Place footprints")
        saved = save_board(found, opened)
        after = check_board(board)
        ratsnest = _ratsnest_text(old_ratsnest, read_ratsnest(board, after))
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
        f"{ratsnest}\n\n{_new_violations(before, after)}"
    )


@mcp.tool(name="place_footprints")
async def place_footprints_tool(project: str, changes: dict[str, PlacementChange]) -> str:
    """Place footprints on a board: the position, the rotation, the side and the lock.

    The placement and the routing are one loop: first the main parts and the connectors, then
    the supplies and the critical signals as a test of the placement, then place again. To move
    a group of parts as one part, use move_footprints. To go back to an earlier placement, call this
    tool with the values of the column "Before".

    The user can keep the window of the board open. When its API is on, the change goes into that
    window as one step of Ctrl+Z (a change of the side is one more step), and the user saves it.
    With no window, the tool saves the board. An error in the input changes nothing.

    - The tracks and the vias do not move with a footprint. The answer gives the violations of
      the DRC that the change made, for example a pad on an old track.
    - "courtyards_overlap" tells that two footprints are too near. KiCad cannot tell this for a
      footprint with no courtyard.
    - The zones keep their old fill until the user fills them (key B). The answer does not count
      violations with a zone.
    - The answer compares the ratsnest: the number of the missing connections, the sum of their
      lengths and the crossings of two nets, as straight lines. A shorter ratsnest with fewer
      crossings is easier to route, but look also at the current loops of the supplies and at the
      critical signals. When nets cross at pins that are equal in the circuit (channels of a level
      shifter, free GPIOs of an MCU), a swap of the pins in the schematic can remove the
      crossing: read the datasheet, and ask the user.

    The tool refuses a locked footprint: the user locked it, or it has a fixed place. Ask the user
    before you unlock it. It also refuses a board in the format of KiCad 10 or older (ask the user
    if the project moves to KiCad 11: convert_project).

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        changes: The new placement for each reference, for example
            {"U1": {"x": 100, "y": 80.5, "rotation": 90}, "C1": {"side": "back"}}. x and y are the
            anchor of the footprint in mm from the top left corner of the page, Y downwards. The
            rotation is in degrees, counterclockwise. A change of the side with no rotation
            mirrors the footprint from left to right, as the key F of KiCad. locked: true protects
            the place.

    Returns:
        The state of the change (saved, or in the window), each footprint before and after, the
        ratsnest before and after, and the new violations of the DRC.
    """
    try:
        if not changes or not all(changes.values()):
            raise InputError("Give a change for each footprint. Nothing changed.")
        new = {reference: Placement(**change) for reference, change in changes.items()}
        return await asyncio.to_thread(_place, project, list(new), lambda _: new)
    except Exception as error:
        return error_answer(error, "Error placing the footprints")


@mcp.tool()
async def move_footprints(
    project: str,
    references: list[str],
    dx: float = 0,
    dy: float = 0,
    rotation: float = 0,
    around: str = "",
) -> str:
    """Move and turn a group of footprints as one part, for example an IC with its capacitors.

    The places of the footprints in the group stay the same relative to each other. All other
    properties are as with place_footprints: the open window, Ctrl+Z, the locked footprints, the
    tracks that do not move, and the answer.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        references: The references of the footprints of the group.
        dx: The move to the right, in mm.
        dy: The move downwards, in mm.
        rotation: The angle in degrees, counterclockwise. The group turns first, then it moves.
        around: The reference of the footprint of the group that is the center of the rotation.
            Empty: the center of the group.

    Returns:
        The same answer as place_footprints.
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
