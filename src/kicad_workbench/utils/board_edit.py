"""The change of a board: the checks before the first write, the placement of the footprints,
and the save.

A change of a board that a window has open goes into that window and is not saved. With no
window, the server saves the file.
"""

import math
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from ..errors import InputError
from .board_reader import Footprint, read_footprints
from .documents import Project, one_change
from .schematic_edit import check_format, check_lock
from .session import KicadError, OpenDocument, open_board

NM = 1_000_000
LIMIT = 2000  # The largest place and size in mm.


def to_nm(value: float) -> int:
    """A place or a size in the unit of KiCad.

    KiCad has 32 bits for it (2147 mm) and tells nothing about a larger one: a footprint for
    x = 5000 went to x = 705.

    Raises:
        InputError: The value is too large.
    """
    if not abs(value) <= LIMIT:
        raise InputError(f"{value:g} mm is too far or too large for KiCad. Nothing changed.")
    return round(value * NM)


@dataclass(frozen=True)
class Placement:
    """The new state of a footprint. None: no change."""

    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    side: str | None = None
    locked: bool | None = None


@contextmanager
def edit_board(project: Project) -> Iterator[OpenDocument]:
    """Give the board of a project for a change: from its window, else from the file.

    Raises:
        InputError: The board has an older format, or a window has it open and its API does not
            answer.
        KicadError: KiCad refuses a request, or it does not answer.
    """
    with one_change(project), open_board(project) as opened:
        if not opened.source.in_window:
            check_lock(project.board)
        check_format([project.board], "board")
        yield opened


def save_board(project: Project, opened: OpenDocument) -> bool:
    """Save the changed board when no window has it open. Return True after a save."""
    if opened.source.in_window:
        return False
    check_lock(project.board)
    opened.api.save()
    return True


def find_footprints(board: Any, references: list[str]) -> dict[str, Footprint]:
    """The footprints with these references.

    Raises:
        InputError: A reference is not on the board, or more than one footprint has it.
    """
    footprints = read_footprints(board)
    counts = Counter(footprint.reference for footprint in footprints)
    if missing := [name for name in references if not counts[name]]:
        raise InputError(f"The board has no footprint {', '.join(missing)}. Nothing changed.")
    if several := [name for name in references if counts[name] > 1]:
        raise InputError(
            f"More than one footprint has the reference {', '.join(map(repr, several))}. Nothing changed."
        )
    return {item.reference: item for item in footprints if item.reference in references}


def turned_group(
    footprints: dict[str, Footprint], dx: float, dy: float, turn: float, around: str = ""
) -> dict[str, Placement]:
    """The placements of a group that moves and turns as one part.

    Args:
        footprints: The footprints of the group, by reference.
        dx: The move to the right, in mm.
        dy: The move downwards, in mm.
        turn: The angle in degrees, counterclockwise.
        around: The footprint of the group that is the center of the turn. Empty: the center of
            the positions.
    """
    if around:
        center = footprints[around].x, footprints[around].y
    else:
        xs, ys = [f.x for f in footprints.values()], [f.y for f in footprints.values()]
        center = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    sin, cos = math.sin(math.radians(turn)), math.cos(math.radians(turn))
    result = {}
    for reference, footprint in footprints.items():
        x, y = footprint.x - center[0], footprint.y - center[1]
        result[reference] = Placement(  # Y increases downwards.
            x=center[0] + x * cos + y * sin + dx,
            y=center[1] - x * sin + y * cos + dy,
            rotation=footprint.rotation + turn,
        )
    return result


def place_footprints(
    board: Any, placements: dict[str, Placement], title: str
) -> dict[str, tuple[Footprint, Footprint]]:
    """Place footprints: one step of Ctrl+Z, and one more step when a side changes.

    A commit of KiCad 11 must change an item only one time. With two changes of an item in one
    commit, a window gets the item two times, or its Ctrl+Z does not bring back the old state.
    Thus the flip is a commit of its own.

    Args:
        board: The board of kicad-python.
        placements: The new placements, by reference.
        title: The name of the step in the undo list of KiCad.

    Returns:
        Each footprint before and after the change, by reference.

    Raises:
        InputError: A footprint is not there or is not unique, or it is locked.
    """
    before = find_footprints(board, list(placements))
    locked = [
        reference
        for reference, new in placements.items()
        if before[reference].locked
        and new.locked is not False
        and replace(new, locked=None) != Placement()
    ]
    if locked:
        raise InputError(
            f"Locked: {', '.join(locked)}. Nothing changed. The user locked these footprints, or "
            "they have a fixed place. Ask the user before you unlock them (locked: false)."
        )
    for place in placements.values():  # Before the flip: it is a step of its own.
        for value in (place.x, place.y):
            to_nm(value or 0)
    new = {before[reference].id: placement for reference, placement in placements.items()}
    items = {item.id.value: item for item in board.get_footprints() if item.id.value in new}
    sides = {footprint.id: footprint.side for footprint in before.values()}
    if flipped := [items[key] for key in new if new[key].side not in (None, sides[key])]:
        with commit(board, f"{title}: flip"):
            if len(board.flip_items(flipped)) != len(flipped):
                raise KicadError("KiCad did not flip all footprints. Nothing changed.")
    if changed := [items[key] for key in new if _place(items[key], new[key])]:
        with commit(board, title):
            board.update_items(changed)
    after = find_footprints(board, list(placements))
    return {reference: (before[reference], after[reference]) for reference in placements}


@contextmanager
def commit(board: Any, title: str) -> Iterator[None]:
    """One step of Ctrl+Z. An error in the block changes nothing."""
    token = board.begin_commit()
    try:
        yield
    except BaseException:
        board.drop_commit(token)
        raise
    board.push_commit(token, title)


def _place(item: Any, new: Placement) -> bool:
    """Change the position, the rotation and the lock of a footprint of kicad-python.

    Return True when the new placement has one of them.
    """
    from kipy.geometry import Angle, Vector2

    x, y = item.position.x, item.position.y
    item.position = Vector2.from_xy(
        x if new.x is None else to_nm(new.x), y if new.y is None else to_nm(new.y)
    )
    if new.rotation is not None:
        item.orientation = Angle.from_degrees(new.rotation)
        _keep_upright(item)
    if new.locked is not None:
        item.locked = new.locked
    return replace(new, side=None) != Placement()


def _keep_upright(footprint: Any) -> None:
    """Turn the texts that are upside down.

    The editor does this when it turns a footprint, for the texts with "Keep upright". The API
    turns the texts with the footprint. The angle of a text is relative to its footprint.
    """
    from kipy import board_types as types
    from kipy.proto.common.types.enums_pb2 import HorizontalAlignment as Horizontal
    from kipy.proto.common.types.enums_pb2 import VerticalAlignment as Vertical

    # The text stays at its place when the anchor goes to the opposite side of the text.
    opposite = {
        "horizontal_alignment": {
            Horizontal.HA_LEFT: Horizontal.HA_RIGHT,
            Horizontal.HA_RIGHT: Horizontal.HA_LEFT,
        },
        "vertical_alignment": {
            Vertical.VA_TOP: Vertical.VA_BOTTOM,
            Vertical.VA_BOTTOM: Vertical.VA_TOP,
        },
    }
    for item in footprint.texts_and_fields:
        text = item.text if isinstance(item, types.Field) else item
        if not isinstance(text, types.BoardText) or not text.attributes.keep_upright:
            continue
        angle = (text.attributes.angle + footprint.orientation.degrees) % 360
        if round(angle, 3) % 360 < 180:
            continue
        text.attributes.angle = (text.attributes.angle + 180) % 360
        for name, sides in opposite.items():
            value = getattr(text.attributes, name)
            setattr(text.attributes, name, sides.get(value, value))
