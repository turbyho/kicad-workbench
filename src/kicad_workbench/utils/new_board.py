"""A new board of a project: an empty board with its layers and its outline."""

import math
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM, commit
from .documents import Project
from .session import open_server

COPPER_LAYERS = range(2, 33, 2)
OUTLINE_WIDTH = 0.05  # The line width of the outline in the board editor, in mm.


@dataclass(frozen=True)
class Outline:
    """A rectangle in mm, from the top left corner of the page. The radius rounds its corners."""

    left: float
    top: float
    width: float
    height: float
    radius: float = 0


def create_board(project: Project, outline: Outline, copper_layers: int) -> None:
    """Make the board of a project that has only a schematic, and save it.

    KiCad also adds the settings of a board to the project file.

    Raises:
        InputError: The project has a board, or a value is not possible.
        KicadError: KiCad refuses a request.
    """
    from kipy.proto.common.types import DocumentType

    if project.board.exists():
        raise InputError(f"The project has a board already: {project.board}. Nothing changed.")
    if copper_layers not in COPPER_LAYERS:
        raise InputError("The number of the copper layers is even, from 2 to 32. Nothing changed.")
    check_outline(outline)
    with open_server(project.schematic) as kicad:
        kicad.create_document(str(project.board), DocumentType.DOCTYPE_PCB)
        board = kicad.get_board()
        if copper_layers != board.get_copper_layer_count():
            _set_copper_layers(board, copper_layers)
        with commit(board, "Board outline"):
            board.create_items([outline_item(outline)])
        board.save()


def _set_copper_layers(board: Any, count: int) -> None:
    from kipy.util.board_layer import is_copper_layer

    others = [layer for layer in board.get_enabled_layers() if not is_copper_layer(layer)]
    board.set_enabled_layers(count, others)


def check_outline(outline: Outline) -> None:
    """Raise an InputError when a value of an outline is not possible."""
    if not all(math.isfinite(value) and value < 2000 for value in vars(outline).values()):
        raise InputError("A value of the outline is not possible (mm). Nothing changed.")
    if min(outline.width, outline.height) <= 0 or outline.left < 0 or outline.top < 0:
        raise InputError("The outline needs a size, and a place on the page. Nothing changed.")
    if not 0 <= outline.radius <= min(outline.width, outline.height) / 2:
        raise InputError("The corner radius is 0 to one half of the short side. Nothing changed.")


def outline_item(outline: Outline, item: Any = None) -> Any:
    """The rectangle (kipy.board_types.BoardRectangle) of an outline: a new one, or "item" with
    the new values."""
    from kipy.board_types import BoardRectangle
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    if item is None:
        item = BoardRectangle()
        item.layer = BoardLayer.BL_Edge_Cuts
        item.attributes.stroke.width = round(OUTLINE_WIDTH * NM)
    item.top_left = Vector2.from_xy(round(outline.left * NM), round(outline.top * NM))
    item.bottom_right = Vector2.from_xy(
        round((outline.left + outline.width) * NM), round((outline.top + outline.height) * NM)
    )
    item.proto.shape.rectangle.corner_radius.value_nm = round(outline.radius * NM)
    return item
