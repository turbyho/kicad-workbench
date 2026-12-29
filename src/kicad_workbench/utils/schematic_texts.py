"""The texts and the frames of a sheet: their list, their sizes, new ones, changes and the removal.

They are graphic items: they connect to nothing. The API gives no box of an item of a schematic, thus
the box of a text comes from the outlines of its letters (get_text_as_shapes).
"""

import math
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM, commit, to_nm
from .board_reader import number
from .session import KicadError
from .sheet_change import check_one_use
from .sheet_page import Page, page_of
from .zones import short_keys

SIZE = 1.27  # The height of a new text in mm, as in the schematic editor.
TITLE_X, TITLE_Y = 1.27, 2.54  # The place of the title of a frame, from its top left corner.
TEXT, BOX, FRAME = "text", "text box", "frame"

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class NoteStyle:
    """The state of a text or a frame, in mm. None: no change, or for a new item the default."""

    x: float | None = None
    y: float | None = None
    text: str | None = None
    size: float | None = None
    bold: bool | None = None
    align: str | None = None
    valign: str | None = None
    vertical: bool | None = None
    width: float | None = None
    height: float | None = None
    line: str | None = None


# The values that each kind of item has.
_OF_TEXT = {"text", "size", "bold", "align", "valign", "vertical"}
_OF_FRAME = {"width", "height", "line"}
USABLE = {TEXT: _OF_TEXT, BOX: _OF_TEXT | _OF_FRAME, FRAME: _OF_FRAME}


@dataclass(frozen=True)
class NoteChange:
    changes: dict[str, NoteStyle]
    texts: tuple[NoteStyle, ...] = ()
    frames: tuple[NoteStyle, ...] = ()
    removals: tuple[str, ...] = ()


@dataclass(frozen=True)
class Note:
    """A text, a text box, a frame or an other shape. The box is [left, top, right, bottom] in mm.

    The box of an other shape is empty.
    """

    key: str
    kind: str
    style: NoteStyle
    box: Box | None
    locked: bool
    id: str = ""


def _items(schematic: Any, sheet: Any) -> list[Any]:
    return [*schematic.get_shapes(sheet_path=sheet), *schematic.get_text(sheet_path=sheet)]


def _kind(item: Any) -> str:
    from kipy.schematic_types import SchematicText, SchematicTextBox

    if isinstance(item, SchematicText):
        return TEXT
    if isinstance(item, SchematicTextBox):
        return BOX
    geometry = item.proto.shape.WhichOneof("geometry")
    return FRAME if geometry == "rectangle" else geometry or "shape"


def _words(item: Any) -> Any:
    """The message with the text and its attributes."""
    return item.proto.text if _kind(item) == TEXT else item.proto.textbox


def _corners(item: Any) -> Any:
    """The message with the two corners."""
    return item.proto.textbox if _kind(item) == BOX else item.proto.shape.rectangle


def _graphic(item: Any) -> Any:
    return item.proto.graphic_attributes if _kind(item) == BOX else item.proto.shape.attributes


def alignment_names() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The names of the alignments and of the lines, with the values of the API."""
    from kipy.proto.common.types.enums_pb2 import HorizontalAlignment as Horizontal
    from kipy.proto.common.types.enums_pb2 import StrokeLineStyle as Line
    from kipy.proto.common.types.enums_pb2 import VerticalAlignment as Vertical

    return (
        {"left": Horizontal.HA_LEFT, "center": Horizontal.HA_CENTER, "right": Horizontal.HA_RIGHT},
        {"top": Vertical.VA_TOP, "center": Vertical.VA_CENTER, "bottom": Vertical.VA_BOTTOM},
        {
            "default": Line.SLS_DEFAULT,
            "solid": Line.SLS_SOLID,
            "dash": Line.SLS_DASH,
            "dot": Line.SLS_DOT,
            "dash-dot": Line.SLS_DASHDOT,
        },
    )


def name_of(names: dict[str, Any], value: Any) -> str:
    return next((name for name, other in names.items() if other == value), "")


def read_notes(kicad: Any, schematic: Any, sheet: Any) -> list[Note]:
    """The texts, the text boxes, the frames and the other shapes of a sheet."""
    items = _items(schematic, sheet)
    texts = [item for item in items if _kind(item) == TEXT]
    shapes = kicad.get_text_as_shapes([item.text for item in texts]) if texts else []
    boxes = {item.id.value: box_of(shape) for item, shape in zip(texts, shapes, strict=True)}
    return [
        _read(key, item, boxes.get(item.id.value))
        for key, item in zip(short_keys(items), items, strict=True)
    ]


def box_of(compound: Any) -> Box | None:
    """The box of the outlines of a text, with the width of their lines. A text of only spaces has
    none."""
    corners = []
    for shape in compound.shapes:
        box, half = shape.bounding_box(), shape.attributes.stroke.width / 2
        left, top = box.pos.x - half, box.pos.y - half
        corners.append((left, top, box.pos.x + box.size.x + half, box.pos.y + box.size.y + half))
    if not corners:
        return None
    lefts, tops, rights, bottoms = zip(*corners, strict=True)
    return min(lefts) / NM, min(tops) / NM, max(rights) / NM, max(bottoms) / NM


def _read(key: str, item: Any, box: Box | None) -> Note:
    kind, style = _kind(item), {}
    horizontal, vertical, lines = alignment_names()
    if kind in (TEXT, BOX):
        words = _words(item)
        style |= {
            "text": words.text,
            "size": words.attributes.size.y_nm / NM,
            "bold": words.attributes.bold,
            "align": name_of(horizontal, words.attributes.horizontal_alignment),
            "valign": name_of(vertical, words.attributes.vertical_alignment),
            "vertical": words.attributes.angle.value_degrees % 180 == 90,
        }
    if kind == TEXT:
        style |= {"x": words.position.x_nm / NM, "y": words.position.y_nm / NM}
    elif kind in (BOX, FRAME):
        start, end = _corners(item).top_left, _corners(item).bottom_right
        left, right = sorted((start.x_nm / NM, end.x_nm / NM))
        top, bottom = sorted((start.y_nm / NM, end.y_nm / NM))
        box = left, top, right, bottom
        line = name_of(lines, _graphic(item).stroke.style)
        style |= {"x": left, "y": top, "width": right - left, "height": bottom - top, "line": line}
    return Note(key, kind, NoteStyle(**style), box, item.locked, item.id.value)


def apply_notes(schematic: Any, sheet: Any, change: NoteChange) -> list[str]:
    """Change, add and remove texts and frames as one step of Ctrl+Z. Return the IDs of the new
    items.

    Raises:
        InputError: An item is not there, a value is not possible, or an item is locked.
        KicadError: KiCad refuses a request.
    """
    check_one_use(schematic, sheet)
    items = _items(schematic, sheet)
    by_key = dict(zip(short_keys(items), items, strict=True))
    if both := set(change.changes) & set(change.removals):
        raise InputError(
            f"Change or remove {', '.join(sorted(both))}, not the two together. Nothing changed."
        )
    for key in (*change.changes, *change.removals):
        if key not in by_key:
            raise InputError(
                f"The sheet has no text and no frame {key!r} (list_schematic_texts). Nothing "
                "changed."
            )
        if by_key[key].locked:
            raise InputError(f"The item {key} is locked. Nothing changed. Ask the user first.")
    changed, page = [], page_of(schematic, sheet)
    for key, style in change.changes.items():
        _set(by_key[key], style, key)
        if any(value is not None for value in (style.x, style.y, style.width, style.height)):
            _check_page(by_key[key], key, page)
        changed.append(by_key[key])
    removed = [by_key[key] for key in dict.fromkeys(change.removals)]
    new = [item for frame in change.frames for item in _new_frame(frame)]
    new += [_new_text(text) for text in change.texts]
    for item in new:
        _check_page(item, f"the new {_kind(item)}", page)
    editor = schematic.for_sheet(sheet)
    with commit(schematic, "Change texts and frames"):
        if changed:
            editor.update_items(changed)
        if removed:
            editor.remove_items(removed)
        made = editor.create_items(new) if new else []
        if len(made) != len(new):
            raise KicadError("KiCad did not make all texts and frames. Nothing changed.")
    return [item.id.value for item in made]


def _check_page(item: Any, key: str, page: Page) -> None:
    """Refuse the anchor of a text or a corner of a frame outside of the page."""
    if _kind(item) == TEXT:
        places = [_words(item).position]
    else:
        places = [_corners(item).top_left, _corners(item).bottom_right]
    if any(
        not (0 <= place.x_nm <= page.width * NM and 0 <= place.y_nm <= page.height * NM)
        for place in places
    ):
        raise InputError(
            f"The place of {key} is outside of the page ({page.name}, {page.width:g} x "
            f"{page.height:g} mm). Nothing changed."
        )


def _new_text(style: NoteStyle) -> Any:
    from kipy.schematic_types import SchematicText

    if style.text is None or style.x is None or style.y is None:
        raise InputError("A new text needs text, x and y. Nothing changed.")
    item = SchematicText()
    defaults = NoteStyle(size=SIZE, align="left", valign="top")
    _set(item, defaults, "new text")
    _set(item, style, "new text")
    return item


def _new_frame(style: NoteStyle) -> list[Any]:
    """A frame, and its title when the style has a text."""
    from kipy.schematic_types import SchematicGraphicShape

    if None in (style.x, style.y, style.width, style.height):
        raise InputError("A new frame needs x, y, width and height. Nothing changed.")
    if style.text is None and style.size is not None:
        raise InputError("The title_size of a new frame needs a title. Nothing changed.")
    item = SchematicGraphicShape()
    item.proto.shape.rectangle.SetInParent()
    _set(
        item,
        NoteStyle(x=style.x, y=style.y, width=style.width, height=style.height, line=style.line),
        "new frame",
    )
    if style.text is None:
        return [item]
    title = NoteStyle(
        x=style.x + TITLE_X, y=style.y + TITLE_Y, text=style.text, size=style.size, valign="center"
    )
    return [item, _new_text(title)]


def _set(item: Any, style: NoteStyle, key: str) -> None:
    """Write a style into an item of kicad-python."""
    kind = _kind(item)
    given = {name for name, value in vars(style).items() if value is not None}
    if kind not in USABLE:
        raise InputError(f"{key} is a {kind}: the user changes it in KiCad. Nothing changed.")
    if wrong := given - USABLE[kind] - {"x", "y"}:
        raise InputError(
            f"{key} is a {kind}, and it has no {', '.join(sorted(wrong))}. Nothing changed."
        )
    numbers = [style.x, style.y, style.size, style.width, style.height]
    if not all(value is None or math.isfinite(value) for value in numbers) or any(
        value is not None and value <= 0 for value in numbers[2:]
    ):
        raise InputError(f"A place or a size of {key} is not possible. Nothing changed.")
    if style.text is not None and not style.text.strip():
        raise InputError(f"The text of {key} is empty. Nothing changed.")
    horizontal, vertical, lines = alignment_names()
    if kind in (TEXT, BOX):
        words = _words(item)
        attributes = words.attributes
        if style.text is not None:
            words.text = style.text
        if style.size is not None:
            attributes.size.x_nm = attributes.size.y_nm = to_nm(style.size)
            attributes.stroke_width.value_nm = 0  # KiCad selects the width from the size.
        if style.bold is not None:
            attributes.bold = style.bold
            attributes.stroke_width.value_nm = 0
        if style.align is not None:
            attributes.horizontal_alignment = horizontal[style.align]
        if style.valign is not None:
            attributes.vertical_alignment = vertical[style.valign]
        if style.vertical is not None:
            attributes.angle.value_degrees = 90 if style.vertical else 0
    if kind == TEXT:
        if style.x is not None:
            words.position.x_nm = round(style.x * NM)
        if style.y is not None:
            words.position.y_nm = round(style.y * NM)
        return
    if style.line is not None:
        _graphic(item).stroke.style = lines[style.line]
    corners = _corners(item)
    start, end = corners.top_left, corners.bottom_right
    left, right = sorted((start.x_nm, end.x_nm))
    top, bottom = sorted((start.y_nm, end.y_nm))
    width = right - left if style.width is None else round(style.width * NM)
    height = bottom - top if style.height is None else round(style.height * NM)
    left = left if style.x is None else round(style.x * NM)
    top = top if style.y is None else round(style.y * NM)
    start.x_nm, start.y_nm = left, top
    end.x_nm, end.y_nm = left + width, top + height


def overlaps(notes: list[Note], keys: set[str]) -> list[str]:
    """The texts that are over an other text or over the line of a frame. At least one of the two
    items is in "keys"."""
    texts = [note for note in notes if note.kind == TEXT and note.box]
    result = []
    for index, note in enumerate(texts):
        for other in texts[index + 1 :]:
            if keys & {note.key, other.key} and boxes_touch(note.box, other.box):
                result.append(f"{_short(note)} is over {_short(other)}")
        for frame in notes:
            if frame.kind in (FRAME, BOX) and keys & {note.key, frame.key}:
                left, top, right, bottom = frame.box
                inside = (
                    left < note.box[0]
                    and top < note.box[1]
                    and note.box[2] < right
                    and note.box[3] < bottom
                )
                if boxes_touch(note.box, frame.box) and not inside:
                    result.append(
                        f"{_short(note)} is over the line of the {frame.kind} {frame.key}"
                    )
    return result


def boxes_touch(one: Box, two: Box) -> bool:
    return one[0] < two[2] and two[0] < one[2] and one[1] < two[3] and two[1] < one[3]


def _short(note: Note) -> str:
    text = " ".join((note.style.text or "").split())
    place = f"{number(note.style.x or 0)}, {number(note.style.y or 0)}"
    return f"{text[:30] + '…' if len(text) > 30 else text!r} ({note.key}, at {place})"
