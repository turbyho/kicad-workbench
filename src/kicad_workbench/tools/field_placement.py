"""The placement of the fields of a placed symbol (position, orientation, justification,
visibility), as KiCad 10 shows them on the sheet.

The rules of KiCad 10.0.8:

- Position: the move of a field (SCH_MOVE_TOOL) sets SCH_FIELD::SetPosition, the point
  on the sheet; the saver writes SCH_FIELD::GetPosition, the same point
  (SCH_IO_KICAD_SEXPR::saveField).
- Orientation: KiCad draws the text of a field of a symbol at 90 or 270 degrees turned
  by 90 degrees (SCH_FIELD::GetDrawRotation); the file has the text angle before that
  turn (0: horizontal, 90: vertical, ANGLE_HORIZONTAL and ANGLE_VERTICAL).
- Justification: the Symbol Properties dialog (FIELDS_GRID_TABLE) and the Properties
  panel show and set the justification as KiCad draws it
  (SCH_FIELD::GetEffectiveHorizJustify, SetEffectiveHorizJustify, and the vertical
  ones): KiCad flips the justification of the file when the box of the text goes to
  the other side of the text position (IsHorizJustifyFlipped, IsVertJustifyFlipped).
  The side of the box comes from the signs of its size only (EDA_TEXT::GetTextBox):
  the width of a text in the stroke font of KiCad is always more than 0 (the box grows
  by 1.5 times the pen width, also for an empty text), and the height too. An empty text
  in an other font (a font face) can have no width: then the side is not known.
- Visibility and the field name: (hide yes) only for a hidden field, (show_name ...)
  (saveField).
- A move, a turn or a mirror of a field in the editor removes the autoplace of the
  fields of the symbol (SetFieldsAutoplaced(AUTOPLACE_NONE): no (fields_autoplaced)).

The effects of a field: EDA_TEXT::Format. saveField writes them for each field of a
symbol (a field is multiline, thus IsDefaultFormatting is false).
"""

import asyncio
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..errors import InputError
from ..parsers.kicad_fields import symbol_field_props
from ..parsers.sch_geometry import (
    Transform,
    iu,
    mm_text,
    placement,
    symbol_transform,
    transform_coordinate,
)
from ..parsers.sexpr import Node, edited, property_atoms
from ..server import mcp
from ..utils.file_versions import with_schematic_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem
from ..utils.kicad_lock import write_schematic, write_with_warning
from ..utils.tool_errors import error_answer
from .schematic_editor import _relayout, _shown
from .symbol_orientation import placed_for_edit, shared_note

_H = ("left", "center", "right")
_V = ("top", "center", "bottom")
_OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


class FieldPlacement(BaseModel):
    """The placement of one field as KiCad shows it. A missing value does not change."""

    model_config = ConfigDict(extra="forbid")

    x: float | None = Field(
        default=None, description="The X of the text position on the sheet, in mm (with y)."
    )
    y: float | None = Field(
        default=None, description="The Y of the text position on the sheet, in mm (with x)."
    )
    orientation: Literal["horizontal", "vertical"] | None = Field(
        default=None,
        description="The direction of the text as KiCad draws it (vertical: from the bottom up).",
    )
    justify_h: Literal["left", "center", "right"] | None = Field(
        default=None,
        description=(
            "The side of the text position along the text as KiCad draws it: left: the "
            "text starts at the position (for a vertical text: the position is at its "
            "bottom end)."
        ),
    )
    justify_v: Literal["top", "center", "bottom"] | None = Field(
        default=None,
        description=(
            "The side of the text position across the text as KiCad draws it: bottom: "
            "the text is above the position (for a vertical text: to the left of it)."
        ),
    )
    visible: bool | None = Field(default=None, description="Show the field on the sheet.")
    show_name: bool | None = Field(default=None, description='Show "<name>: <text>".')


@dataclass(frozen=True)
class _Shown:
    """A field as KiCad shows it."""

    x: int
    y: int
    orientation: str
    justify_h: str
    justify_v: str
    visible: bool
    show_name: bool


def _rotate(x: int, y: int, angle: int) -> tuple[int, int]:
    """RotatePoint of KiCad (Y axis down) for 0, 90, 180 and 270 degrees."""
    return {0: (x, y), 90: (y, -x), 180: (-x, -y), 270: (-y, x)}[angle % 360]


def _drawn_vertical(angle: int, transform: Transform) -> bool:
    """GetDrawRotation: the text angle, turned by 90 degrees when the symbol is at 90 or
    270 degrees (TRANSFORM.y1 != 0)."""
    return (angle % 180 == 90) != (transform[1] != 0)


def _center(cx: int, cy: int, angle: int, transform: Transform) -> tuple[int, int]:
    """The direction of the center of the box of the text from the text position
    (SCH_FIELD::GetBoundingBox): turned by the text angle, then by the symbol transform."""
    return transform_coordinate(transform, *_rotate(cx, cy, angle))


def _h_flipped(justify: str, angle: int, transform: Transform) -> bool:
    """SCH_FIELD::IsHorizJustifyFlipped: left puts the box after the position, right
    before it (GetTextBox)."""
    if justify == "center":
        return False
    x, y = _center(1 if justify == "left" else -1, 0, angle, transform)
    vertical = _drawn_vertical(angle, transform)
    if justify == "left":
        return y > 0 if vertical else x < 0
    return y < 0 if vertical else x > 0


def _v_flipped(justify: str, angle: int, transform: Transform) -> bool:
    """SCH_FIELD::IsVertJustifyFlipped: top puts the box below the position, bottom above
    it (GetTextBox)."""
    if justify == "center":
        return False
    x, y = _center(0, 1 if justify == "top" else -1, angle, transform)
    vertical = _drawn_vertical(angle, transform)
    if justify == "top":
        return x < 0 if vertical else y < 0
    return x > 0 if vertical else y > 0


def shown_justify(raw: str, flipped: bool) -> str:
    """GetEffectiveHorizJustify, GetEffectiveVertJustify: the opposite when flipped."""
    return _OPPOSITE[raw] if flipped else raw


@dataclass
class _Field:
    """The parts of a (property ...) of a placed symbol of a KiCad 10 file."""

    node: Node
    atoms: list[str]  # the head, "private" and the name and the text, as in the file
    x: int
    y: int
    angle: int
    hidden: bool
    show_name: bool
    no_autoplace: bool
    text: str  # the text token as in the file ('""' with no text)
    font: str  # the (font ...) text
    face: bool
    justify_h: str
    justify_v: str
    mirror: bool
    href: str
    others: list[str]  # the other lists of the property, as they are


def _yes(node: Node | None, default: bool) -> bool:
    """A boolean token of KiCad: (token yes|no), or (token) for yes."""
    if node is None:
        return default
    return node.value(0, "yes") == "yes"


def _read_field(prop: Node) -> _Field:
    """Read a property as the parser of KiCad 10 reads it (parseSchField, parseEDA_TEXT).

    Raises:
        InputError: The (at ...) is not a number, or the angle is not a multiple of 90.
    """
    at = prop.first("at")
    angle = int(at.number(2, 0.0)) if at is not None else 0
    if angle % 90:
        raise InputError(f"the field angle {angle} is not a multiple of 90")
    effects = prop.first("effects")
    font = effects.first("font") if effects is not None else None
    justify = effects.first("justify") if effects is not None else None
    tokens = {atom.text for atom in justify.atoms()} if justify is not None else set()
    href = effects.first("href") if effects is not None else None
    hide = prop.first("hide")
    # An older file has (hide yes) in (effects ...): the parser of KiCad 10 reads it too.
    effects_hide = effects.first("hide") if effects is not None else None
    known = {"at", "hide", "show_name", "do_not_autoplace", "effects"}
    return _Field(
        node=prop,
        atoms=[item.text for item in prop.items if not isinstance(item, Node)],
        x=iu(at.number(0, 0.0)) if at is not None else 0,
        y=iu(at.number(1, 0.0)) if at is not None else 0,
        angle=angle % 360,
        hidden=_yes(hide, False) or _yes(effects_hide, False),
        show_name=_yes(prop.first("show_name"), False),
        no_autoplace=_yes(prop.first("do_not_autoplace"), False),
        text=texts[1].text if len(texts := property_atoms(prop)) > 1 else '""',
        font=prop.source[font.start : font.end] if font is not None else "(font (size 1.27 1.27))",
        face=font is not None and font.first("face") is not None,
        justify_h="left" if "left" in tokens else "right" if "right" in tokens else "center",
        justify_v="top" if "top" in tokens else "bottom" if "bottom" in tokens else "center",
        mirror="mirror" in tokens,
        href=prop.source[href.start : href.end] if href is not None else "",
        others=[prop.source[c.start : c.end] for c in prop.children() if c.head not in known],
    )


def _saved_field(field: _Field) -> str:
    """The (property ...) as saveField of KiCad 10.0.8 writes it."""
    parts = [*field.atoms, f"(at {mm_text(field.x)} {mm_text(field.y)} {field.angle})"]
    if field.hidden:
        parts.append("(hide yes)")
    parts.append(f"(show_name {'yes' if field.show_name else 'no'})")
    parts.append(f"(do_not_autoplace {'yes' if field.no_autoplace else 'no'})")
    # saveField writes the effects when the formatting is not the default: a field is
    # always multiline (TEXT_ATTRIBUTES has m_Multiline true, and SCH_FIELD does not
    # change it), thus EDA_TEXT::IsDefaultFormatting is false and the effects are always
    # there.
    effects = ["(effects", field.font]
    tokens = [t for t in (field.justify_h, field.justify_v) if t != "center"]
    if field.mirror:
        tokens.append("mirror")
    if tokens:
        effects.append(f"(justify {' '.join(tokens)})")
    if field.href:
        effects.append(field.href)
    parts.append(" ".join(effects) + ")")
    parts += field.others
    # The atoms start with the head "property".
    return "(" + " ".join(parts) + ")"


def _view(field: _Field, transform: Transform) -> _Shown:
    return _Shown(
        field.x,
        field.y,
        "vertical" if _drawn_vertical(field.angle, transform) else "horizontal",
        shown_justify(field.justify_h, _h_flipped(field.justify_h, field.angle, transform)),
        shown_justify(field.justify_v, _v_flipped(field.justify_v, field.angle, transform)),
        not field.hidden,
        field.show_name,
    )


def _apply(field: _Field, change: FieldPlacement, transform: Transform, name: str) -> bool:
    """Set the placement of a field as KiCad shows it; True when the position, the
    orientation or the justification changed (the editor then removes the autoplace).

    Raises:
        InputError: Only one of x and y, or a justification of an empty text in a font
            face (KiCad decides its side from a width that the tool cannot know).
    """
    if (change.x is None) != (change.y is None):
        raise InputError(f"The field {name}: give x and y together.")
    before = _view(field, transform)
    if change.x is not None and change.y is not None:
        field.x, field.y = iu(change.x), iu(change.y)
    orientation = change.orientation or before.orientation
    want_h = change.justify_h or before.justify_h
    want_v = change.justify_v or before.justify_v
    # The text angle of the file: 0 or 90 (ANGLE_HORIZONTAL, ANGLE_VERTICAL), drawn
    # turned by 90 degrees on a symbol at 90 or 270 degrees.
    vertical_file = (orientation == "vertical") != (transform[1] != 0)
    if vertical_file != (field.angle % 180 == 90):
        field.angle = 90 if vertical_file else 0
    # The shown text of a field can be empty: no text, or a text variable (${...}) that
    # KiCad replaces when it draws the field.
    if (
        field.face
        and (field.text == '""' or "${" in field.text)
        and (change.justify_h or change.justify_v or change.orientation)
    ):
        raise InputError(
            f"The field {name} can show an empty text in a font face: KiCad decides the side "
            "of its justification from the width of the text, which the tool cannot know. "
            "Set it in KiCad."
        )
    # SetEffectiveHorizJustify, SetEffectiveVertJustify: the justification of the file
    # that KiCad shows as the wanted one.
    field.justify_h = shown_justify(want_h, _h_flipped(want_h, field.angle, transform))
    field.justify_v = shown_justify(want_v, _v_flipped(want_v, field.angle, transform))
    if change.visible is not None:
        field.hidden = not change.visible
    if change.show_name is not None:
        field.show_name = change.show_name
    after = _view(field, transform)
    return (before.x, before.y, before.orientation, before.justify_h, before.justify_v) != (
        after.x,
        after.y,
        after.orientation,
        after.justify_h,
        after.justify_v,
    )


def _row(shown: _Shown) -> str:
    return (
        f"{_shown((shown.x, shown.y))}, {shown.orientation}, {shown.justify_h} {shown.justify_v}, "
        f"{'visible' if shown.visible else 'hidden'}"
        f"{', name shown' if shown.show_name else ''}"
    )


def _set_placement_sync(
    cancelled: threading.Event,
    path: Path,
    reference: str,
    fields: dict[str, FieldPlacement],
    unit: int,
    kicad: str,
) -> str:
    """The work of set_symbol_field_placement (blocks: run it off the event loop)."""
    found = placed_for_edit(path, reference, unit, kicad, "the placement of the fields")
    if isinstance(found, str):
        return found
    instance, screen = found.instance, found.screen
    symbol, label = instance.symbol, f"{found.name}{found.unit_text}"
    transform = symbol_transform(placement(symbol))
    edits: list[tuple[int, int, str]] = []
    rows = []
    moved = False
    for requested, change in fields.items():
        name, props = symbol_field_props(symbol, requested, screen.rules)
        if not props:
            raise InputError(f"{label} has no field {requested!r}.")
        if len(props) > 1:
            raise InputError(
                f"{label} has the field {name!r} more than one time. Correct it in KiCad first."
            )
        field = _read_field(props[0])
        before = _view(field, transform)
        moved |= _apply(field, change, transform, name)
        after = _view(field, transform)
        rows.append(f"| {name} | {_row(before)} | {_row(after)} |")
        if after != before:
            edits.append((field.node.start, field.node.end, _saved_field(field)))
    autoplaced = symbol.first("fields_autoplaced")
    removed_autoplace = moved and autoplaced is not None and _yes(autoplaced, True)
    if removed_autoplace:
        edits.append((autoplaced.start, autoplaced.end, ""))
    table = "| Field | Before | After |\n|---|---|---|\n" + "\n".join(rows) + "\n"
    if not edits:
        return f"✅ No change: the fields of {label} have this placement already.\n\n{table}"
    content = screen.root.source
    text = edited(symbol, edits)
    content = content[: symbol.start] + _relayout(content, symbol, text) + content[symbol.end :]
    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file."
    open_error, saved = write_with_warning(write_schematic, screen.file, content, screen.stamp)
    if open_error:
        return open_error
    answer = (
        f"✅ Fields of {label} placed (as KiCad shows them)\n\n**File:** {instance.file}\n\n"
        + table
    )
    if removed_autoplace:
        answer += (
            f"\n**Note:** {label} had autoplaced fields: the tool removed (fields_autoplaced), "
            "as a move of a field in KiCad does. Thus KiCad does not place the fields again "
            "after a rotation or an edit of the symbol.\n"
        )
    return answer + shared_note(found, "field placement") + saved


@mcp.tool()
@with_schematic_versions("schematic_path", write=True)
async def set_symbol_field_placement(
    schematic_path: str, reference: str, fields: dict[str, FieldPlacement], unit: int = 0
) -> str:
    """Set the position, the orientation, the justification and the visibility of the
    fields of one unit of a placed symbol, as KiCad shows them on the sheet.

    Each value is what KiCad draws, not the value of the file: the position is the text
    position on the sheet (as the move of a field sets it), the orientation is the
    direction of the drawn text, and the justification is the side of the text position
    as KiCad draws the text (as the Symbol Properties dialog and the Properties panel
    show it). The tool writes the values of the file that give this view: on a symbol
    at 90 or 270 degrees KiCad draws a field text turned by 90 degrees, and on a rotated
    or mirrored symbol it changes the side of the justification; the file can thus have
    an other angle and justification than the drawn ones. This is correct, not a defect.
    A missing value does not change, and the others keep their drawn state (for example a
    new orientation keeps the drawn justification).

    Justification: horizontal text: left (the text starts at the position), center,
    right; top (the text is below the position), center, bottom (the text is above it).
    Vertical text (from the bottom up): left (the position is at the bottom end of the
    text), right (at the top end); top (the text is to the right of the position),
    bottom (to the left).

    A change of the position, the orientation or the justification removes the
    autoplace of the fields of the symbol, as a move of a field in KiCad does (the
    output tells it). The tool changes one unit: give the unit when the reference has
    more than one unit (each unit has its own fields). A symbol in a sheet that the
    hierarchy uses more than one time has one set of fields for all its references (the
    output tells the other references). The field names are the names that KiCad 10 gives
    the fields when it loads the symbol (get_symbol_details): a second field "MPN" is
    "MPN_1".

    The tool refuses a field that the symbol does not have, a field of one name that the
    symbol has more than one time, x without y, a justification of an empty text in a
    font face (KiCad decides its side from the text width), a reference that is not in
    the project, a duplicate reference, and a file of KiCad 8 or 9. The installed KiCad
    must be KiCad 10.0. KiCad must not have the schematic open, and the tool refuses the
    write when the file changed after the tool read it.

    Args:
        schematic_path: A .kicad_sch file of the project. The tool finds the reference
            in the full project.
        reference: The reference of the symbol, for example "R1".
        fields: The placement of each field by name, for example {"Reference": {"x":
            105.41, "y": 99.06, "orientation": "horizontal", "justify_h": "left"},
            "Footprint": {"visible": false}}.
        unit: The unit (1 for unit A). 0: the only unit of the reference.

    Returns:
        A table of each field before and after (position, orientation, justification,
        visibility), and the notes.
    """
    if not fields:
        return "❌ fields is empty. Give the placement of at least one field."
    if unit < 0:
        return f"❌ The unit {unit} is not a unit (0: the only unit, 1: unit A)."
    path = Path(os.path.abspath(os.path.expanduser(schematic_path)))
    if path.suffix != ".kicad_sch" or not path.is_file():
        return f"❌ The schematic {path} does not exist or is not a .kicad_sch file."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "set_symbol_field_placement has"):
        return f"❌ {kicad_problem}"
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(
            _set_placement_sync, cancelled, path, reference, fields, unit, kicad
        )
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except Exception as e:
        return error_answer(e, "Error")
