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
from ..utils.symbol_texts import FieldStyle, FieldText, change_fields, covered, read_fields
from ..utils.tables import page, table
from ..utils.tool_errors import error_answer
from ..utils.tool_inputs import RegionInput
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
    region: RegionInput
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


@mcp.tool(output_schema=None)
async def list_schematic_texts(project: str, sheet: str = "/", start: int = 1) -> str:
    """List the free texts, the text boxes and the frames of a sheet, and the free area of its
    page.

    Args:
        project: The project folder, or a file of the project.
        sheet: The path of the sheet, for example "/Power/".
        start: The first row; one answer has up to 200.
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


@mcp.tool(output_schema=None)
async def change_schematic_texts(
    project: str,
    frames: list[NewFrameInput] | None = None,
    texts: list[NewNoteInput] | None = None,
    change: dict[str, NoteInput] | None = None,
    remove: list[str] | None = None,
    sheet: str = "/",
) -> str:
    """Add, change and remove the frames and the texts of a sheet of the schematic.

    After the drawing of a block, put a frame with a title around it, and texts for notes. Good:
    frames in rows with equal edges and gaps on the grid of 2.54 mm, and a free title block
    (list_schematic_texts). A frame does not move its content: use move_schematic_blocks.

    Args:
        project: The project folder, or a file of the project.
        frames: For example {"x": 25.4, "y": 25.4, "width": 76.2, "height": 50.8, "title":
            "Power supply"}. title_size: default 1.27. line: "default", "solid", "dash",
            "dot", "dash-dot".
        texts: For example {"text": "C3: low ESR", "x": 30, "y": 60}. The default anchor is
            the top left corner. size: default 1.27. vertical: from the bottom to the top.
        change: For each ID of list_schematic_texts, for example {"1c01a00e": {"x": 50.8}}.
        remove: The IDs of items.
        sheet: The path of the sheet, for example "/Power/".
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


@with_config(ConfigDict(extra="forbid"))
class FieldInput(TypedDict, total=False):
    """The new look of a field. A value that is not there does not change."""

    x: float
    y: float
    size: float
    align: Align
    valign: VerticalAlign
    vertical: bool
    visible: bool


FIELD_TITLES = ["Field", "Text", "Place", "Height", "Style", "Box", "Covers"]


def _field_row(field: FieldText, over: dict[str, list[str]]) -> list[str]:
    vertical, align, valign = field.look
    return [
        field.key,
        field.text,
        f"{number(field.x)}, {number(field.y)}",
        number(field.size),
        f"{align} {valign}" + ", vertical" * vertical if field.visible else "hidden",
        ", ".join(f"{value:.1f}" for value in field.box or ()),
        ", ".join(over.get(field.key, []))
        or ("not known: a text variable" if field.visible and not field.box else ""),
    ]


@mcp.tool(output_schema=None)
async def list_symbol_texts(
    project: str, sheet: str = "/", match: str = "", only_covering: bool = False, start: int = 1
) -> str:
    """List the visible fields of the symbols of a sheet (reference, value and others), and what
    each one covers: texts, symbols, pins, wires, labels.

    Args:
        project: The project folder, or a file of the project.
        sheet: The path of the sheet, for example "/Power/".
        match: A part of the key or the text, for example "U3." or ".Footprint".
        only_covering: Only the fields that cover something.
        start: The first row; one answer has up to 200.
    """

    def read() -> str:
        found = find_project(project)
        with open_schematic(found) as opened:
            target = find_sheet(opened.api, sheet)
            fields = [f for f in read_fields(opened.kicad, opened.api, target) if f.visible]
            over = covered(opened.kicad, opened.api, target, fields)
            source = opened.source.text()
        word = match.casefold()
        rows = [
            _field_row(field, over)
            for field in fields
            if word in f"{field.key} {field.text}".casefold()
            and (field.key in over or not only_covering)
        ]
        count = f"{count_of(len(fields), 'visible field')}, {len(over)} of them cover something."
        return f"# {found.name}\n\n{source}\n\n{count}\n\n" + page(
            FIELD_TITLES, rows, len(rows), "field", start
        )

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the texts of the symbols")


@mcp.tool(output_schema=None)
async def change_symbol_texts(
    project: str,
    changes: dict[str, FieldInput] | None = None,
    arrange: list[str] | None = None,
    sheet: str = "/",
) -> str:
    """Move, turn, size, show or hide the fields of symbols on a sheet of the schematic.

    A schematic usually shows the reference and the value; hide the others. The texts themselves
    change with set_symbol_fields.

    Args:
        project: The project folder, or a file of the project.
        changes: For each key of list_symbol_texts ("C8" is "C8.Reference", "U2B.Value" is that
            of unit B), for example {"C8.Footprint": {"visible": false}, "R4.Value": {"x": 50.8,
            "y": 63.5, "align": "left"}}. x and y are the anchor on the sheet. vertical: from the
            bottom to the top.
        arrange: Components whose reference and value go next to the body, on a side with no pin.
        sheet: The path of the sheet, for example "/Power/".
    """

    def apply(opened: OpenDocument, target: Any) -> str:
        wanted = {key: FieldStyle(**style) for key, style in (changes or {}).items()}
        if not (wanted or arrange) or FieldStyle() in wanted.values():
            raise InputError("Give a field to change, or a component to arrange.")
        keys = change_fields(opened.api, target, wanted, tuple(arrange or ()))
        fields = read_fields(opened.kicad, opened.api, target)
        over = covered(opened.kicad, opened.api, target, fields)
        rows = [_field_row(field, over) for field in fields if field.key in keys]
        return f"{count_of(len(keys), 'changed field')}.\n\n{table(FIELD_TITLES, rows)}"

    return await answer_change(project, sheet, apply)


@mcp.tool(output_schema=None)
async def move_schematic_blocks(project: str, blocks: list[BlockInput], sheet: str = "/") -> str:
    """Move blocks of the schematic on the sheet with all that is in them, and keep the
    connections.

    The tool refuses a wire or a symbol over the edge of a block: connect blocks with labels. To
    exchange two blocks, give them in one call.

    Args:
        project: The project folder, or a file of the project.
        blocks: For example [{"frame": "1c01a00e", "dx": 25.4}, {"region": [100, 50, 40,
            30], "dx": -12.7, "dy": 2.54}]. frame: an ID of list_schematic_texts. dx, dy: to
            the right and down, on the grid of 1.27 mm.
        sheet: The path of the sheet, for example "/Power/".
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
