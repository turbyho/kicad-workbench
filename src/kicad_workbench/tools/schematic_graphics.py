"""The graphic items of a schematic sheet: a rectangle and a text, as the schematic editor
of KiCad 10 draws them.

A rectangle (SCH_DRAWING_TOOLS::DrawShape): the first click is the start, the second
click the end (EDA_SHAPE::beginEdit, calcEdit). After the drawing, the point editor of
the new rectangle makes the start the top left corner and the end the bottom right
corner (SCH_POINT_EDITOR, RECTANGLE_POINT_EDIT_BEHAVIOR::MakePoints: SCH_SHAPE::Normalize).
The new rectangle has the stroke and the fill of the drawing tool: after a start of
the editor the width 0 (the default line width of the schematic), the style "default",
no color, no fill (the constructor of SCH_DRAWING_TOOLS). The Shape Properties dialog
(DIALOG_SHAPE_PROPERTIES::TransferDataFromWindow) then sets the border (a width of 0 or
more, or no border: the width -1), the line style of its list (the list has no
"default": the dialog shows the default style as "Solid", thus an OK saves "solid"), the
line color, and the fill of the sheet (EDA_SHAPE::SetFillModeProp: "none", a solid fill
in a color, or a hatch) with its color.

A text (SCH_DRAWING_TOOLS::createNewText): the default text size of the schematic, then
the Text Properties dialog (DIALOG_TEXT_PROPERTIES::TransferDataFromWindow): the text
with each reference to a field of an other symbol as the KIID path of that symbol
(SCHEMATIC::ConvertRefsToKIIDs), the size (0.01 to 1000 mm), bold and italic (a bold
text of the KiCad font gets the pen width size / 5: EDA_TEXT::SetBold,
GetPenSizeForBold), the color, the justification, and the angle 0 or 90.

The file format is SCH_IO_KICAD_SEXPR::saveShape (formatRect, STROKE_PARAMS::Format,
formatFill) and saveText (EDA_TEXT::Format). A graphic item is not connectable: the
commit of KiCad runs no CleanUp for it (SCH_COMMIT::pushSchEdit), thus no other item of
the sheet changes.
"""

import asyncio
import math
import os
import threading
import uuid
from pathlib import Path
from typing import Literal

from ..errors import InputError
from ..parsers.kicad_versions import release_of_schematic
from ..parsers.sch_geometry import iu, kiround, mm_text
from ..parsers.sexpr import quote
from ..server import mcp
from ..utils.file_stamp import read_for_write_stamped
from ..utils.file_versions import with_schematic_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem
from ..utils.kicad_lock import writable_schematic_version
from ..utils.tool_errors import error_answer
from .schematic_editor import (
    _default_text_size,
    _dialog_text,
    _insert_in_save_order,
    _save,
)

LineStyle = Literal["solid", "dash", "dot", "dash_dot", "dash_dot_dot"]
Fill = Literal["none", "solid", "hatch", "reverse_hatch", "cross_hatch"]
# The fill token of each fill of the dialog (a solid fill of a sheet item is
# FILLED_WITH_COLOR: SCH_SHAPE::SetFilled).
_FILL_TOKENS = {
    "none": "none",
    "solid": "color",
    "hatch": "hatch",
    "reverse_hatch": "reverse_hatch",
    "cross_hatch": "cross_hatch",
}
# COLOR4D::UNSPECIFIED: formatFill writes it as (color 0 0 0 0).
_UNSPECIFIED = (0, 0, 0, 0.0)
# The text size limits of DIALOG_TEXT_PROPERTIES (m_textSize.Validate), in mm.
_TEXT_SIZE_LIMITS = (0.01, 1000.0)


def _double(value: float) -> str:
    """FormatDouble2Str: 10 significant digits, or the fixed form for a small value."""
    if value != 0 and abs(value) <= 0.0001:
        text = f"{value:.16f}".rstrip("0")
        return text.rstrip(".")
    return f"{value:.10g}"


def _color(name: str, values: list[float] | None) -> tuple[int, int, int, float] | None:
    """Return a color of the input (red, green, blue 0 to 255, alpha 0 to 1, default 1),
    or None.

    Raises:
        InputError: The color is not 3 or 4 numbers in the ranges.
    """
    if values is None:
        return None
    if len(values) not in (3, 4):
        raise InputError(
            f"{name} must have 3 or 4 numbers (red, green, blue, alpha), not {values}."
        )
    red, green, blue = values[:3]
    alpha = values[3] if len(values) == 4 else 1.0
    for part in (red, green, blue):
        if not math.isfinite(part) or part != int(part) or not 0 <= part <= 255:
            raise InputError(
                f"{name}: red, green and blue must be integers 0 to 255, not {values}."
            )
    if not 0 <= alpha <= 1:
        raise InputError(f"{name}: the alpha must be 0 to 1, not {alpha}.")
    return int(red), int(green), int(blue), float(alpha)


def _color_text(color: tuple[int, int, int, float]) -> str:
    """(color r g b a) as KiCad writes it (KiROUND of each part x 255, FormatDouble2Str)."""
    red, green, blue, alpha = color
    return f"(color {red} {green} {blue} {_double(alpha)})"


def _point(name: str, values: list[float]) -> tuple[int, int]:
    if len(values) != 2:
        raise InputError(f"{name} must be [x, y] in mm, not {values}.")
    return iu(values[0]), iu(values[1])


def _xy(point: tuple[int, int]) -> str:
    return f"{mm_text(point[0])} {mm_text(point[1])}"


def _shown(point: tuple[int, int]) -> str:
    return f"({mm_text(point[0])}, {mm_text(point[1])})"


def rectangle_item(
    start: tuple[int, int],
    end: tuple[int, int],
    line_width: float | None,
    line_style: str | None,
    line_color: tuple[int, int, int, float] | None,
    border: bool,
    fill: str | None,
    fill_color: tuple[int, int, int, float] | None,
) -> tuple[str, str]:
    """Return the text of a new rectangle (saveShape) with a random UUID, and the
    description of its stroke and fill for the output.

    Raises:
        InputError: A combination that the dialog cannot give.
    """
    dialog = not border or any(
        value is not None for value in (line_width, line_style, line_color, fill, fill_color)
    )
    if not dialog:
        stroke, fill_text = "(stroke (width 0) (type default))", "(fill (type none))"
        shown = (
            "the stroke and the fill of the drawing tool: width 0 (the default line width), "
            'style "default", no fill'
        )
    else:
        if not border and line_width is not None:
            raise InputError("line_width needs a border: give border=True, or no line_width.")
        if line_width is not None and line_width < 0:
            raise InputError(
                f"line_width must be 0 or more, not {line_width} (no border: border=False)."
            )
        width = -1 if not border else iu(line_width or 0)
        style = line_style or "solid"
        color = f" {_color_text(line_color)}" if line_color is not None else ""
        stroke = f"(stroke (width {mm_text(width)}) (type {style}){color})"
        fill = fill or "none"
        if fill == "none" and fill_color is not None:
            raise InputError('fill_color needs a fill: give fill "solid" or a hatch.')
        token = _FILL_TOKENS[fill]
        if token == "none":
            fill_text = "(fill (type none))"
        else:
            fill_text = f"(fill (type {token}) {_color_text(fill_color or _UNSPECIFIED)})"
        shown = (
            "the stroke and the fill of the Shape Properties dialog: "
            + (f"width {mm_text(width)} mm" if border else "no border (width -1)")
            + f', style "{style}"'
            + (f", color {_color_text(line_color)}" if line_color is not None else "")
            + f", fill {fill_text}"
        )
    item = (
        f"(rectangle (start {_xy(start)}) (end {_xy(end)}) {stroke} {fill_text} "
        f'(uuid "{uuid.uuid4()}"))'
    )
    return item, shown


def text_item(
    text: str,
    point: tuple[int, int],
    size: str,
    bold: bool,
    italic: bool,
    justify_h: str,
    justify_v: str,
    vertical: bool,
    color: tuple[int, int, int, float] | None,
    exclude_from_sim: bool,
) -> str:
    """Return the text of a new text item (saveText, EDA_TEXT::Format) with a random UUID.

    size is the text size in mm as the file has it.
    """
    size_iu = iu(float(size))
    font = f"(size {size} {size})"
    if bold:
        # EDA_TEXT::SetBold of the KiCad font (a stroke font): the pen width of a bold
        # text, thus the thickness is not automatic.
        font += f" (thickness {mm_text(kiround(size_iu / 5))}) (bold yes)"
    if italic:
        font += " (italic yes)"
    if color is not None:
        font += f" {_color_text(color)}"
    justify = [word for word in (justify_h, justify_v) if word != "center"]
    justify_text = f" (justify {' '.join(justify)})" if justify else ""
    return (
        f"(text {quote(text)} (exclude_from_sim {'yes' if exclude_from_sim else 'no'}) "
        f"(at {_xy(point)} {90 if vertical else 0}) (effects (font {font}){justify_text}) "
        f'(uuid "{uuid.uuid4()}"))'
    )


def _sheet_for_edit(path: Path) -> tuple[str, object, int]:
    """Read a sheet file for an edit: the content, its stamp and its file version.

    Raises:
        InputError: The file is not a schematic of KiCad 10 or later.
    """
    content, stamp = read_for_write_stamped(path)
    version = writable_schematic_version(path, content)
    if isinstance(version, str):
        raise InputError(version.removeprefix("❌ "))
    if release_of_schematic(version).series < 10:
        raise InputError(
            f"{path.name} is a schematic of KiCad 8 or 9: the tool writes only a file of "
            "KiCad 10 or later. Open and save the schematic in KiCad 10 first."
        )
    return content, stamp, version


def _add_item(cancelled: threading.Event, path: Path, content, stamp, version, item: str) -> str:
    """Insert the item at its place in the save order and save the file. Return the text
    after the save (the warnings of the write).

    Raises:
        InputError: The tool cannot write the file (KiCad has it open, it changed after
            the read, or the call was cancelled).
    """
    content = _insert_in_save_order(content, item, version)
    open_error, written = _save(cancelled, path, content, stamp)
    if open_error:
        raise InputError(open_error.removeprefix("❌ "))
    return written


def _schematic_path(file_path: str) -> Path:
    path = Path(os.path.abspath(os.path.expanduser(file_path)))
    if path.suffix != ".kicad_sch" or not path.is_file():
        raise InputError(f"The schematic {path} does not exist or is not a .kicad_sch file.")
    return path


async def _run(work, *args) -> str:
    """Run the work off the event loop; a cancel before the save stops it (_save)."""
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(work, cancelled, *args)
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except Exception as e:
        return error_answer(e, "Error")


def normalized(start: tuple[int, int], end: tuple[int, int]) -> tuple[tuple[int, int], ...]:
    """The corners of a rectangle as SCH_SHAPE::Normalize gives them: the top left corner
    (the lowest x and y), then the bottom right corner."""
    return (min(start[0], end[0]), min(start[1], end[1])), (
        max(start[0], end[0]),
        max(start[1], end[1]),
    )


def _add_rectangle_sync(cancelled: threading.Event, path: Path, start, end, style_args) -> str:
    start, end = normalized(start, end)
    item, shown = rectangle_item(start, end, *style_args)
    content, stamp, version = _sheet_for_edit(path)
    written = _add_item(cancelled, path, content, stamp, version, item)
    return (
        f"✅ Rectangle added from {_shown(start)} to {_shown(end)}\n\n"
        f"**File:** {path}\n\n**Stroke and fill:** {shown}.{written}"
    )


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_schematic_rectangle(
    file_path: str,
    start: list[float],
    end: list[float],
    line_width: float | None = None,
    line_style: LineStyle | None = None,
    line_color: list[float] | None = None,
    border: bool = True,
    fill: Fill | None = None,
    fill_color: list[float] | None = None,
) -> str:
    """Add a rectangle to a schematic sheet (a frame of a block), as the schematic
    editor of KiCad 10 draws it.

    Give two opposite corners in any order. The file gets the top left corner as the
    start and the bottom right corner as the end, as KiCad saves a rectangle that the
    user draws (the point editor of KiCad normalizes it). The tool does not move the
    corners to a grid. A rectangle is a graphic item: it connects to nothing, and no other item of the
    sheet changes.

    With no style argument, the rectangle has the stroke and the fill of the drawing tool
    of KiCad: width 0 (KiCad draws the default line width of the schematic), the style
    "default" (solid), no color, no fill. With a style argument, the tool sets the
    stroke and the fill as the Shape Properties dialog of KiCad does after the drawing:
    a value that is not given is the value of the dialog: width 0, the style "solid"
    (the dialog shows the default style as "Solid", thus the file gets "solid"), no
    color, no fill. border=False gives no border (KiCad writes the width -0.0001).

    The tool refuses a file of KiCad 8 or 9; the installed KiCad must be KiCad 10.0.
    KiCad must not have the schematic open (the lock file of KiCad), and the tool
    refuses the write when the file changed after the tool read it.

    Args:
        file_path: The .kicad_sch file of the sheet.
        start: A corner [x, y] in mm.
        end: The opposite corner [x, y] in mm.
        line_width: The line width in mm (0: the default line width of the schematic).
        line_style: "solid", "dash", "dot", "dash_dot" or "dash_dot_dot".
        line_color: The line color [red, green, blue] (0 to 255) or [red, green, blue,
            alpha] (alpha 0 to 1). No color: the color of the theme.
        border: False: no border line.
        fill: "none", "solid" (in fill_color), "hatch", "reverse_hatch" or
            "cross_hatch".
        fill_color: The fill color, as line_color. A fill with no fill_color has the
            color (0, 0, 0, 0) of KiCad (not specified).

    Returns:
        The corners (top left, bottom right) and the stroke and fill that the file gets.
    """
    try:
        path = _schematic_path(file_path)
        a, b = _point("start", start), _point("end", end)
        style_args = (
            line_width,
            line_style,
            _color("line_color", line_color),
            border,
            fill,
            _color("fill_color", fill_color),
        )
        # The check of the arguments before the file (rectangle_item raises InputError).
        rectangle_item(a, b, *style_args)
    except InputError as e:
        return f"❌ {e}"
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "add_schematic_rectangle has"):
        return f"❌ {kicad_problem}"
    return await _run(_add_rectangle_sync, path, a, b, style_args)


def _add_text_sync(
    cancelled: threading.Event, path: Path, text: str, point, size: float | None, style
) -> str:
    content, stamp, version = _sheet_for_edit(path)
    saved = _dialog_text(path, text)
    size_text = _default_text_size(path) if size is None else mm_text(iu(size))
    item = text_item(saved, point, size_text, *style)
    written = _add_item(cancelled, path, content, stamp, version, item)
    note = ""
    if saved != text:
        note = (
            f"\n\nThe file has the text {saved!r}: the text dialog of KiCad saves a reference "
            "to a field of an other symbol with the KIID path of that symbol (KiCad shows "
            "the given text)."
        )
    origin = "the default text size of the schematic" if size is None else "given"
    return (
        f"✅ Text added at {_shown(point)}\n\n**File:** {path}\n\n"
        f"**Size:** {size_text} mm ({origin}){note}{written}"
    )


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_schematic_text(
    file_path: str,
    text: str,
    x: float,
    y: float,
    size: float | None = None,
    bold: bool = False,
    italic: bool = False,
    justify_h: Literal["left", "center", "right"] = "center",
    justify_v: Literal["top", "center", "bottom"] = "center",
    vertical: bool = False,
    color: list[float] | None = None,
    exclude_from_sim: bool = False,
) -> str:
    """Add a text (a title of a block, a note) to a schematic sheet, as the Text
    Properties dialog of the schematic editor of KiCad 10 saves it.

    The text is a graphic item: it connects to nothing (a label names a net, a text
    does not), and no other item of the sheet changes. The point is the anchor of the
    text: with the default justification (center, center) the text is centered on the
    point. The tool does not move the point to a grid. A text can have more than one
    line ("\\n").

    The file gets the text as the dialog saves it: a reference to a field of an other
    symbol ("${R1:VALUE}", the reference with the unit letter for a symbol of more than
    one unit: "${U1A:VALUE}") gets the KIID path of that symbol, thus it stays correct
    when the symbols get new references. KiCad shows the given text: this is correct,
    not a defect (the output gives the text of the file). The tool refuses a reference
    that more than one symbol has, and a reference when it cannot read the full sheet
    hierarchy. A bold text gets the pen width size / 5 ("(thickness ...)"), as KiCad
    makes it. The tool has no hyperlink and no font face: the text has the KiCad font.

    The tool refuses a file of KiCad 8 or 9; the installed KiCad must be KiCad 10.0.
    KiCad must not have the schematic open (the lock file of KiCad), and the tool
    refuses the write when the file changed after the tool read it.

    Args:
        file_path: The .kicad_sch file of the sheet.
        text: The text.
        x, y: The anchor point in mm.
        size: The text size in mm (0.01 to 1000). No size: the default text size of
            the schematic (the project setting, default 1.27 mm).
        bold, italic: The style of the text.
        justify_h: The horizontal justification at the point: "left" (the text starts
            at the point), "center" or "right".
        justify_v: The vertical justification: "top", "center" or "bottom".
        vertical: True: the text reads from the bottom to the top (90 degrees).
        color: The text color [red, green, blue] (0 to 255) or [red, green, blue, alpha]
            (alpha 0 to 1). No color: the color of the theme.
        exclude_from_sim: True: the simulator ignores the text (a text can hold SPICE
            directives).

    Returns:
        The position and the size of the text, and the text of the file when it is not
        the given text.
    """
    try:
        path = _schematic_path(file_path)
        point = (iu(x), iu(y))
        low, high = _TEXT_SIZE_LIMITS
        if size is not None and not low <= size <= high:
            raise InputError(f"The text size {size} mm is not {low} to {high:g} mm.")
        style = (
            bold,
            italic,
            justify_h,
            justify_v,
            vertical,
            _color("color", color),
            exclude_from_sim,
        )
    except InputError as e:
        return f"❌ {e}"
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "add_schematic_text has"):
        return f"❌ {kicad_problem}"
    return await _run(_add_text_sync, path, text, point, size, style)
