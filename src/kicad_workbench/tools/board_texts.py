"""The tools for the texts of a board: their list, their places, new texts and their removal."""

import asyncio
from typing import Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import new_violations, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_picture import read_region
from ..utils.board_reader import number
from ..utils.board_texts import BoardText, TextChange, TextStyle, apply_texts, read_texts
from ..utils.counts import count_of
from ..utils.documents import find_board
from ..utils.drc import check_board
from ..utils.session import open_board
from ..utils.tables import matches, page, table
from ..utils.tool_errors import error_answer


@with_config(ConfigDict(extra="forbid"))
class TextInput(TypedDict, total=False):
    """The new state of a text. A value that is not there does not change."""

    x: float
    y: float
    rotation: float
    size: float
    thickness: float
    align: Literal["left", "center", "right"]
    layer: str
    text: str
    visible: bool


@with_config(ConfigDict(extra="forbid"))
class NewTextInput(TypedDict, total=False):
    """A new free text. A value that is not there gets its default."""

    text: Required[str]
    layer: Required[str]
    x: Required[float]
    y: Required[float]
    rotation: float
    size: float
    thickness: float
    align: Literal["left", "center", "right"]


def _marks(text: BoardText) -> str:
    marks = {"hidden": not text.visible, "locked": text.locked}
    return ", ".join(mark for mark, is_set in marks.items() if is_set)


@mcp.tool()
async def list_board_texts(
    project: str,
    region: list[float] | None = None,
    match: str = "",
    hidden: bool = False,
    start: int = 1,
) -> str:
    """List the texts of a board with their places: the references, the values, the free texts.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info). It does not give text boxes, tables and dimensions.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        region: The part of the board in mm: [left, top, width, height]. A text counts when its box
            touches the region. Empty: the full board.
        match: Only the texts with this key, text or layer ("C1.Reference", "*.Silkscreen"). It must
            match the full text; * is any text and ? is one character. Upper case and lower case are
            equal. Empty: all.
        hidden: Also the hidden texts, for example the fields MPN and Datasheet.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        A table with the key of the text (for change_board_texts), the text, its layer, its place
        (the anchor, in mm), its rotation, its height, the width of its lines, the side of the
        anchor, and its box [left, top, right, bottom] in mm. A line width of 0 is automatic: KiCad
        selects it from the height. A key "library" is a text that the
        footprint has from its library: no tool changes it.
    """

    def read() -> str:
        found = find_board(project)
        part = read_region(region)
        with open_board(found) as opened:
            texts, source = read_texts(opened.api), opened.source.text()
        shown = [
            text
            for text in texts
            if (hidden or text.visible) and (part is None or text.touches(part))
        ]
        rows = [
            [
                text.key or f"{text.owner} (library)",
                text.text,
                text.layer,
                f"{number(text.x)}, {number(text.y)}",
                number(text.rotation),
                number(text.size),
                number(text.thickness),
                text.align,
                ", ".join(number(value) for value in text.box or ()),
                _marks(text),
            ]
            for text in shown
            if matches(match, text.key, text.text, text.layer)
        ]
        titles = ["Key", "Text", "Layer", "Place", "Rotation", "Height", "Line", "Align", "Box"]
        listed = page([*titles, "Marks"], rows, len(shown), "text", start)
        return f"# {found.board.name}\n\n{source}\n\n{listed}"

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the texts")


def _state(text: BoardText | None) -> str:
    if text is None:
        return ""
    parts = [
        f"{number(text.x)}, {number(text.y)}, {number(text.rotation)}°",
        f"height {number(text.size)}",
        text.align,
        text.layer,
        _marks(text),
    ]
    if text.box:
        parts.append(f"box [{', '.join(number(value) for value in text.box)}]")
    return ", ".join(part for part in parts if part)


def _change(project: str, change: TextChange) -> str:
    found = find_board(project)
    with edit_board(found) as opened:
        board = opened.api
        old = {text.key: text for text in read_texts(board) if text.key}
        before = check_board(board)
        made = apply_texts(board, change)
        saved = save_board(found, opened)
        after = check_board(board)
        new = {text.key: text for text in read_texts(board) if text.key}
    keys = [
        key if key in old else f"{key}.Reference" for key in (*change.changes, *change.removals)
    ]
    keys += [key for key in new if key not in old and any(name.startswith(key) for name in made)]
    done = ", ".join(
        [
            f"{count_of(len(change.changes), 'text')} changed",
            f"{len(change.new)} added",
            f"{len(change.removals)} removed",
        ]
    )
    if saved:
        state = f"✅ {done}. Saved: `{found.board}`"
    else:
        state = (
            f"✅ {done}, in the open window of KiCad, as one step of Ctrl+Z. The change is not "
            "saved: tell the user to save the board."
        )
    rows = [
        [key, (new.get(key) or old[key]).text, _state(old.get(key)), _state(new.get(key))]
        for key in keys
    ]
    violations = violations_text(before, after, new_violations(before, after, zones=False))
    return (
        f"# {found.board.name}\n\n{state}\n\n{table(['Key', 'Text', 'Before', 'After'], rows)}\n\n"
        f"{violations}"
    )


@mcp.tool()
async def change_board_texts(
    project: str,
    change: dict[str, TextInput] | None = None,
    add: list[NewTextInput] | None = None,
    remove: list[str] | None = None,
) -> str:
    """Place the references of the footprints, and add, change or remove free texts of a board.

    Do this after the routing: then the pads, the vias and the openings of the solder mask have
    their last places. Look at the board (view_board), get the boxes (list_board_texts), and move
    each reference to a free place near its part. The DRC tells when a text is over a solder mask
    opening (silk_over_copper) or over an other text or line (silk_overlap): these are warnings,
    and the text then has gaps on the manufactured board.

    - Useful free texts: the signals at a connector, the polarity, the name and the version of the
      board.
    - Usual sizes for the silkscreen: a height of 0.8 to 1 mm with lines of 0.12 to 0.15 mm. Use the
      limits of the manufacturer.
    - When there is no place for a reference, hide it (visible: false). The assembly drawing has it
      on the fabrication layer.
    - A window that has the board open gets the change as one step of Ctrl+Z, and the user saves it.
      With no window, the tool saves the board. An error in the input changes nothing.
    - The text of a field comes from the schematic (set_symbol_fields). The tool
      does not make or change a text on copper.
    - A move of a footprint moves its texts too.

    The tool refuses a locked text, and a board in the format of KiCad 10 or older.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        change: The new state for each key of list_board_texts. "C1" is the short form of
            "C1.Reference". Example: {"C1": {"x": 118, "y": 63.5, "rotation": 0}, "C2": {"visible":
            false}}. x and y are the anchor of the text in mm from the top left corner of the page,
            Y downwards. The rotation is the angle on the board in degrees, counterclockwise (not
            relative to the footprint). A new size keeps the ratio of the line width. A layer of the
            other side mirrors the text.
        add: The new free texts, for example {"text": "3V3", "layer": "F.Silkscreen", "x": 105,
            "y": 76.4, "align": "left", "size": 0.8}. The default anchor is the center of the text, the default height the one of the
            board, and the default line 0.15 of the height.
        remove: The keys of the free texts to remove.

    Returns:
        The state of the change, each text before and after with its box, and the new violations
        of the DRC.
    """
    try:
        wanted = TextChange(
            {key: TextStyle(**style) for key, style in (change or {}).items()},
            tuple(TextStyle(**style) for style in add or []),
            tuple(dict.fromkeys(remove or ())),
        )
        if not (wanted.changes or wanted.new or wanted.removals) or TextStyle() in (
            *wanted.changes.values(),
            *wanted.new,
        ):
            raise InputError("Give a text to change, to add or to remove. Nothing changed.")
        return await asyncio.to_thread(_change, project, wanted)
    except Exception as error:
        return error_answer(error, "Error changing the texts")
