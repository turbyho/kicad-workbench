"""The tools for the texts and the frames of a schematic, and for the move of its blocks."""

import asyncio
from typing import Any, Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.block_move import BlockMove, move_blocks
from ..utils.board_reader import number
from ..utils.counts import count_of
from ..utils.documents import find_project
from ..utils.drawing_sheet import drawing_sheet_of
from ..utils.schematic_texts import (
    Note,
    NoteChange,
    NoteStyle,
    apply_notes,
    overlaps,
    read_notes,
)
from ..utils.session import OpenDocument, open_schematic
from ..utils.sheet_change import find_sheet
from ..utils.sheet_page import page_of
from ..utils.symbol_placement import NM
from ..utils.tables import page, table
from ..utils.tool_errors import error_answer
from .schematic_drawing import answer_change

Align = Literal["left", "center", "right"]
VerticalAlign = Literal["top", "center", "bottom"]
Line = Literal["default", "solid", "dash", "dot", "dash-dot"]


@with_config(ConfigDict(extra="forbid"))
class NewNoteInput(TypedDict, total=False):
    """A new text. A value that is not there gets its default."""

    text: Required[str]
    x: Required[float]
    y: Required[float]
    size: float
    bold: bool
    align: Align
    valign: VerticalAlign
    vertical: bool


@with_config(ConfigDict(extra="forbid"))
class NewFrameInput(TypedDict, total=False):
    """A new frame. x and y are its top left corner."""

    x: Required[float]
    y: Required[float]
    width: Required[float]
    height: Required[float]
    title: str
    title_size: float
    line: Line


@with_config(ConfigDict(extra="forbid"))
class NoteInput(TypedDict, total=False):
    """The new state of a text or a frame. A value that is not there does not change."""

    x: float
    y: float
    text: str
    size: float
    bold: bool
    align: Align
    valign: VerticalAlign
    vertical: bool
    width: float
    height: float
    line: Line


@with_config(ConfigDict(extra="forbid"))
class BlockInput(TypedDict, total=False):
    """A block to move: a frame or a region, and the distance."""

    frame: str
    region: list[float]
    dx: float
    dy: float


_PLURALS = {"bus entry": "bus entries", "text box": "text boxes"}
TITLES = ["ID", "Kind", "Text", "Place", "Height", "Style", "Box"]


def _row(note: Note) -> list[str]:
    style = note.style
    marks = [
        " ".join(filter(None, (style.align, style.valign))) if style.text is not None else "",
        "bold" if style.bold else "",
        "vertical" if style.vertical else "",
        f"line {style.line}" if style.line else "",
        "locked" if note.locked else "",
    ]
    return [
        note.key,
        note.kind,
        (style.text or "").replace("\n", " / "),
        f"{number(style.x)}, {number(style.y)}" if style.x is not None else "",
        number(style.size) if style.size else "",
        ", ".join(filter(None, marks)),
        ", ".join(f"{value:.1f}" for value in note.box or ()),
    ]


@mcp.tool()
async def list_schematic_texts(project: str, sheet: str = "/", start: int = 1) -> str:
    """List the free texts, the text boxes and the frames of a sheet of the schematic.

    The list also has the other shapes (circles, arcs, lines of a polygon), with no place. It has no
    fields of symbols, no labels and no tables. The tool changes nothing (the source of the data: see
    get_schematic_info).

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        sheet: The path of the sheet, for example "/Power/". get_schematic_info gives the paths.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        The size of the page with the places of its frame and its title block, and a table with the ID (for
        change_schematic_texts), the kind, the text ("/" is a new line), the place (the anchor of a
        text, the top left corner of a frame), the height of the letters, the style, and the box
        [left, top, right, bottom] in mm. KiCad draws a text with a height up to 2.54 mm at most 0.6
        mm from its box. The box of a text with a variable of KiCad ("${TITLE}") is the one of the
        name.
    """

    def read() -> str:
        found = find_project(project)
        with open_schematic(found) as opened:
            target = find_sheet(opened.api, sheet)
            notes = read_notes(opened.kicad, opened.api, target)
            source = opened.source.text()
            places = drawing_sheet_of(opened.api, target)
            page_text = f"{page_of(opened.api, target).text()}. {places.text()}"
        rows = page(TITLES, [_row(note) for note in notes], len(notes), "item", start)
        return f"# {found.name}\n\n{source}\n\n{page_text}\n\n{rows}"

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the texts")


@mcp.tool()
async def change_schematic_texts(
    project: str,
    frames: list[NewFrameInput] | None = None,
    texts: list[NewNoteInput] | None = None,
    change: dict[str, NoteInput] | None = None,
    remove: list[str] | None = None,
    sheet: str = "/",
) -> str:
    """Add frames with titles and texts to a sheet of the schematic, change them and remove them.

    Use a frame for each function block of the circuit (supply, controller, sensor, connector), with
    its title, and texts for notes: why a part has this value, a limit, a setting. They connect to
    nothing: the name of a net is a label (connect_pins).

    Do this after the drawing of a block: then the size of the block is known (view_schematic). An
    orderly sheet has the frames in rows, with the same top and bottom edges in a row, equal gaps
    (for example 2.54 mm) and all edges on the grid of 2.54 mm. Stay inside of the frame of the
    page, and leave its title block free (list_schematic_texts and view_schematic give the two
    places).

    - The box of each text is in the answer. The tool warns when a text is over an other text or over
      the line of a frame. It does not examine symbols, wires and labels: look at the picture.
    - A change of a frame does not move its title and the items in it: use move_schematic_blocks.
    - Keep the texts of the user. Ask before you change or remove an item that you did not draw.
    - The path of the change (an open window, the save, an older format) is as in place_symbols, with
      one step of Ctrl+Z.

    The tool refuses a locked item, and a place outside of the page. It does not change circles, arcs
    and polygons, but it can remove them.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        frames: The new frames, for example {"x": 25.4, "y": 25.4, "width": 76.2, "height": 50.8,
            "title": "Power supply"}. All sizes are in mm, from the top left corner of the page, with
            y downwards. The title is in the top left corner of the frame. title_size: the height
            of its letters, default 1.27.
            line: "default", "solid", "dash", "dot" or "dash-dot".
        texts: The new texts, for example {"text": "C3: low ESR\\nsee the datasheet", "x": 30, "y":
            60}. Without align and valign, x and y are the top left corner of the text. size: the
            height of the letters, default 1.27. vertical: the text reads from the bottom to the top.
        change: The new state for each ID of list_schematic_texts, for example {"1c01a00e": {"x":
            50.8}}. A text has x, y, text, size, bold, align, valign and vertical, a frame x, y,
            width, height and line, and a text box all of them.
        remove: The IDs of the items to remove.
        sheet: The path of the sheet, for example "/Power/".

    Returns:
        The state of the change, the new and the changed items with their boxes, and the texts that
        are over an other text or a line.
    """

    def apply(opened: OpenDocument, target: Any) -> str:
        wanted = NoteChange(
            {key: NoteStyle(**style) for key, style in (change or {}).items()},
            tuple(NoteStyle(**text) for text in texts or []),
            tuple(_frame(frame) for frame in frames or []),
            tuple(remove or ()),
        )
        if not (wanted.changes or wanted.texts or wanted.frames or wanted.removals) or (
            NoteStyle() in wanted.changes.values()
        ):
            raise InputError("Give a text or a frame to add, to change or to remove.")
        made = apply_notes(opened.api, target, wanted)
        notes = read_notes(opened.kicad, opened.api, target)
        keys = {
            note.key
            for note in notes
            if note.key in wanted.changes or any(name.startswith(note.key) for name in made)
        }
        done = (
            f"{count_of(len(made), 'new item')}, {len(wanted.changes)} changed, "
            f"{len(set(wanted.removals))} removed."
        )
        parts = [done]
        if keys:
            parts.append(table(TITLES, [_row(note) for note in notes if note.key in keys]))
        parts += [f"⚠️ {text}." for text in overlaps(notes, keys)]
        return "\n\n".join(parts)

    return await answer_change(project, sheet, apply)


def _frame(frame: NewFrameInput) -> NoteStyle:
    names = {"title": "text", "title_size": "size"}
    return NoteStyle(**{names.get(name, name): value for name, value in frame.items()})


@mcp.tool()
async def move_schematic_blocks(project: str, blocks: list[BlockInput], sheet: str = "/") -> str:
    """Move blocks of the schematic to other places on the sheet, with all that is in them: symbols
    with their texts, wires, labels, texts, frames.

    Use it to put the blocks into orderly rows after the drawing: the frames of a row with the same top
    edge, equal gaps, the title block free. Get the frames and the places of the page with
    list_schematic_texts. The tool does not refuse a place over the title block. To exchange two
    blocks, or to move a full row, give all of them in one call: only the last places must be free.

    A block has the items whose points (the pins of a symbol, the ends of a wire, the anchor of a
    text) are all in it. The connections stay: the tool compares the nets of KiCad before and after,
    and brings back the old state when one is different.

    The tool refuses the move, and changes nothing, when:

    - a wire, a symbol or an other item goes over the edge of a block. Blocks are connected with
      labels, not with wires (remove_schematic_items, connect_pins).
    - the new place is not free, or it is over an edge of the page.
    - the distance is not on the grid of 1.27 mm, or the user locked an item.
    - the design uses the sheet file more than one time.

    KiCad gives the hierarchical labels of a sheet with an equal name the same shape when one of them
    moves.

    The path of the change (an open window, the save, an older format) is as in place_symbols, with
    one step of Ctrl+Z.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        blocks: The blocks, for example [{"frame": "1c01a00e", "dx": 25.4}, {"region": [100, 50,
            40, 30], "dx": -12.7, "dy": 2.54}]. frame: the ID of a frame. region: [left, top, width,
            height] in mm, for a block with no frame. dx, dy: the distance in mm, to the right and
            down.
        sheet: The path of the sheet, for example "/Power/".

    Returns:
        The state of the change, and for each block its old and its new place [left, top, right,
        bottom] with its items.
    """

    def change(opened: OpenDocument, target: Any) -> str:
        if not blocks:
            raise InputError("Give one or more blocks. Nothing changed.")
        if any(len(block.get("region", [0] * 4)) != 4 for block in blocks):
            raise InputError("A region has 4 numbers: left, top, width, height. Nothing changed.")
        moves = [
            BlockMove(
                block.get("dx", 0),
                block.get("dy", 0),
                block.get("frame", ""),
                tuple(block["region"]) if "region" in block else None,
            )
            for block in blocks
        ]
        rows = [
            [
                *(", ".join(number(value / NM) for value in box) for box in (block.old, block.new)),
                ", ".join(
                    count_of(n, kind, _PLURALS.get(kind, "")) for kind, n in block.counts.items()
                ),
            ]
            for block in move_blocks(opened.kicad, opened.api, target, moves)
        ]
        return f"The nets did not change.\n\n{table(['Old place', 'New place', 'Items'], rows)}"

    return await answer_change(project, sheet, change)
