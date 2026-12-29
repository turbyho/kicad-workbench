"""The visible fields of the symbols of a sheet: their places, their boxes, and what they cover.

KiCad stores the angle and the alignment of a field in the direction of its symbol: they turn and
mirror together with it. This module gives and takes them as the sheet shows them.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import commit
from .component_edit import check_one_component, placed_symbols, update_symbols
from .schematic_texts import TEXT, alignment_names, box_of, boxes_touch, name_of, read_notes
from .sheet_change import check_one_use, on_sheet
from .sheet_items import SheetItems
from .sheet_page import page_of
from .symbol_placement import NM, arrange_texts, body_of, part_of, pin_line, shapes_of

ALIGN = {"left": (0.0, 1.0), "center": (-0.5, 0.5), "right": (-1.0, 0.0)}
VALIGN = {"top": (0.0, 1.0), "center": (-0.5, 0.5), "bottom": (-1.0, 0.0)}
MARGIN = 0.15  # Boxes that touch less than this in mm are not a problem.
Box = tuple[float, float, float, float]
Look = tuple[bool, str, str]  # Vertical, the alignment, the vertical alignment.


def _pattern(look: Look) -> Box:
    """The box of a text with a length of 4 and a height of 2 around its anchor."""
    vertical, align, valign = look
    (a, b), (c, d) = ALIGN[align], VALIGN[valign]
    if vertical:
        return c * 2, -b * 4, d * 2, -a * 4
    return a * 4, c * 2, b * 4, d * 2


LOOKS = {
    _pattern(look): look
    for look in ((v, a, w) for v in (False, True) for a in ALIGN for w in VALIGN)
}


def turned(box: Box, transform: Any, back: bool = False) -> Box:
    """A box around the origin, turned and mirrored as a symbol."""
    from kipy.geometry import Vector2

    def point(x: float, y: float) -> tuple[float, float]:
        place = transform.apply(Vector2.from_xy(round(x), round(y)))
        return place.x, place.y

    left, top, right, bottom = box
    xs, ys = zip(point(left, top), point(right, bottom), strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def shown_look(transform: Any, stored: Look) -> Look:
    """How the sheet shows a field with stored values."""
    return LOOKS[turned(_pattern(stored), transform)]


def stored_look(transform: Any, shown: Look) -> Look:
    """The values to store, thus the sheet shows a field like this."""
    return next(look for look in LOOKS.values() if shown_look(transform, look) == shown)


@dataclass(frozen=True)
class FieldText:
    """A field of a symbol on the sheet, in mm."""

    key: str
    text: str
    x: float
    y: float
    size: float
    look: Look
    visible: bool
    box: Box | None


def unit_letter(unit: int) -> str:
    text = ""
    while unit > 0:
        unit, rest = divmod(unit - 1, 26)
        text = chr(65 + rest) + text
    return text


def fields_of(symbol: Any) -> Iterator[Any]:
    """The messages of all fields of a placed symbol."""
    proto = symbol.proto
    yield from (
        proto.reference_field,
        proto.value_field,
        proto.footprint_field,
        proto.datasheet_field,
        proto.description_field,
    )
    yield from proto.user_fields


def shown_reference(symbol: Any) -> str:
    """The reference with the letter of the unit, as the sheet shows it."""
    several = symbol.definition.unit_count > 1
    return symbol.reference + (unit_letter(symbol.unit or 1) if several else "")


def stored_of(field: Any) -> Look:
    horizontal, vertical, _ = alignment_names()
    attributes = field.text.attributes
    return (
        attributes.angle.value_degrees % 180 == 90,
        name_of(horizontal, attributes.horizontal_alignment) or "center",
        name_of(vertical, attributes.vertical_alignment) or "center",
    )


def _moved_mm(box: Box, place: tuple[int, int]) -> Box:
    (left, top, right, bottom), (x, y) = box, place
    return (left + x) / NM, (top + y) / NM, (right + x) / NM, (bottom + y) / NM


def _has_box(field: Any) -> bool:
    """The API does not give the text for a variable (${SIM.PARAMS}), thus its box is not known."""
    return field.visible and "${" not in field.text.text


def read_fields(kicad: Any, schematic: Any, sheet: Any) -> list[FieldText]:
    """The fields with a text of all symbols of a sheet. A hidden field and a
    text variable have no box."""
    from kipy.common_types import Text

    found, words = [], []
    for symbol in on_sheet(placed_symbols(schematic), sheet):
        name = shown_reference(symbol)
        for field in fields_of(symbol):
            if not field.text.text:
                continue
            found.append((symbol, name, field))
            if _has_box(field):
                message = type(field.text)()
                message.CopyFrom(field.text)
                if field.name == "Reference":
                    message.text = name
                if field.show_name:
                    message.text = f"{field.name}: {message.text}"
                words.append(Text(message))
    shapes = iter(kicad.get_text_as_shapes(words) if words else [])
    result = []
    for symbol, name, field in found:
        place = field.text.position.x_nm, field.text.position.y_nm
        box = None
        if _has_box(field) and (raw := box_of(next(shapes))):
            left, top, right, bottom = (value * NM for value in raw)
            around = left - place[0], top - place[1], right - place[0], bottom - place[1]
            left, top, right, bottom = turned(around, symbol.transform)
            box = _moved_mm((left, top, right, bottom), place)
        result.append(
            FieldText(
                f"{name}.{field.name}",
                field.text.text,
                place[0] / NM,
                place[1] / NM,
                field.text.attributes.size.y_nm / NM,
                shown_look(symbol.transform, stored_of(field)),
                field.visible,
                box,
            )
        )
    return result


@dataclass(frozen=True)
class FieldStyle:
    """The new state of a field, in mm. None: no change."""

    x: float | None = None
    y: float | None = None
    size: float | None = None
    align: str | None = None
    valign: str | None = None
    vertical: bool | None = None
    visible: bool | None = None


def change_fields(
    schematic: Any, sheet: Any, changes: dict[str, FieldStyle], arrange: tuple[str, ...]
) -> list[str]:
    """Change the look of fields, as one step of Ctrl+Z. The texts and the nets stay.

    Args:
        schematic: The schematic of kicad-python.
        sheet: The sheet.
        changes: The new state for each field ("C8.Footprint").
        arrange: The components whose reference and value go next to the body.

    Returns:
        The keys of the changed fields.

    Raises:
        InputError: A field is not there, or a value is not possible.
        KicadError: KiCad refuses a request.
    """
    check_one_use(schematic, sheet)
    here = on_sheet(placed_symbols(schematic), sheet)
    symbols = {shown_reference(symbol): symbol for symbol in here}
    for name in {*arrange, *(key.partition(".")[0] for key in changes)}:
        check_one_component(name, [symbol for symbol in here if shown_reference(symbol) == name])
    page, changed, keys = page_of(schematic, sheet), {}, []
    for name in arrange:
        symbol = _symbol(symbols, name)
        if not arrange_texts(symbol):
            raise InputError(
                f"{name} has pins on all sides, or it is a power symbol: give the places of its "
                "texts with changes. Nothing changed."
            )
        changed[name] = symbol
        keys += [f"{name}.Reference", f"{name}.Value"]
    for key, style in changes.items():
        name, _, title = key.partition(".")
        title = title or "Reference"
        symbol = _symbol(symbols, name)
        field = next((f for f in fields_of(symbol) if f.name == title), None)
        if field is None:
            names = ", ".join(f.name for f in fields_of(symbol))
            raise InputError(f"{name} has no field {title!r}. It has: {names}. Nothing changed.")
        if style.visible and not field.text.text:
            raise InputError(f"The field {key} is empty: there is nothing to show.")
        _set(symbol, field, style)
        place = field.text.position
        moved = style.x is not None or style.y is not None
        if moved and not (
            0 <= place.x_nm <= page.width * NM and 0 <= place.y_nm <= page.height * NM
        ):
            raise InputError(
                f"The place of {key} is outside of the page ({page.width:g} x {page.height:g} mm). "
                "Nothing changed."
            )
        changed[name] = symbol
        keys.append(f"{name}.{title}")
    if locked := [name for name, symbol in changed.items() if symbol.locked]:
        raise InputError(f"The user locked {', '.join(locked)}. Nothing changed.")
    for symbol in changed.values():
        # Else KiCad puts the fields at its own places when the user moves the symbol.
        symbol.proto.fields_autoplaced = False
    with commit(schematic, "Change the texts of symbols"):
        update_symbols(schematic.for_sheet(sheet), list(changed.values()))
    return list(dict.fromkeys(keys))


def _symbol(symbols: dict[str, Any], name: str) -> Any:
    if name not in symbols:
        units = [other for other in symbols if other[:-1] == name]
        more = f" It has units: {', '.join(units)}." if units else ""
        raise InputError(f"The sheet has no component {name!r}.{more} Nothing changed.")
    return symbols[name]


def _set(symbol: Any, field: Any, style: FieldStyle) -> None:
    text = field.text
    if style.x is not None:
        text.position.x_nm = round(style.x * NM)
    if style.y is not None:
        text.position.y_nm = round(style.y * NM)
    if style.size is not None:
        if not 0.2 <= style.size <= 25:
            raise InputError("The size of a text is 0.2 to 25 mm. Nothing changed.")
        text.attributes.size.x_nm = text.attributes.size.y_nm = round(style.size * NM)
    if style.visible is not None:
        field.visible = style.visible
    if any(value is not None for value in (style.align, style.valign, style.vertical)):
        now = shown_look(symbol.transform, stored_of(field))
        new = (style.vertical, style.align, style.valign)
        look = tuple(old if value is None else value for old, value in zip(now, new, strict=True))
        vertical, align, valign = stored_look(symbol.transform, look)
        horizontals, verticals, _ = alignment_names()
        text.attributes.angle.value_degrees = 90 if vertical else 0
        text.attributes.horizontal_alignment = horizontals[align]
        text.attributes.vertical_alignment = verticals[valign]


def covered(
    kicad: Any, schematic: Any, sheet: Any, fields: list[FieldText]
) -> dict[str, list[str]]:
    """What each visible field covers: other texts, symbols, pins, wires and labels.

    A text that is fully in a shape of its symbol is good, for example the value in a resistor.
    """
    placed = placed_symbols(schematic)
    items = SheetItems(schematic, sheet, placed)
    texts = [(field.key, field.box) for field in fields if field.box]
    others = [
        (f"the text {_short(note.style.text)}", note.box)
        for note in read_notes(kicad, schematic, sheet)
        if note.kind == TEXT and note.box
    ]
    labels = [item for item, _ in items.labels]
    shapes = kicad.get_text_as_shapes([item.text for item in labels]) if labels else []
    others += [
        (f"the label {_short(item.text.value)}", box)
        for item, shape in zip(labels, shapes, strict=True)
        if (box := box_of(shape))
    ]
    bodies, lines = [], []
    for symbol in on_sheet(placed, sheet):
        name, box = shown_reference(symbol), body_of(symbol)
        bodies.append((name, [_mm(shape) for shape in shapes_of(symbol)]))
        for pin in part_of(symbol).pins:
            lines.append((f"the pin {name}.{pin.number}", _line_mm(pin_line(pin, pin.place, box))))
    lines += [("a wire", _line_mm(ends)) for _, *ends in (*items.wires, *items.buses)]
    result = {}
    for key, box in texts:
        small = box[0] + MARGIN, box[1] + MARGIN, box[2] - MARGIN, box[3] - MARGIN
        found = [
            name for name, other in (*texts, *others) if name != key and boxes_touch(small, other)
        ]
        own = key.partition(".")[0]
        found += [
            "its body" if name == own else f"the body of {name}"
            for name, shapes in bodies
            if any(boxes_touch(small, shape) for shape in shapes)
            and not (name == own and any(_inside(small, shape) for shape in shapes))
        ]
        found += [name for name, line in lines if boxes_touch(small, line)]
        if found:
            result[key] = list(dict.fromkeys(found))
    return result


def _short(text: str) -> str:
    text = " ".join(text.split())
    return repr(text[:30] + "…" if len(text) > 30 else text)


def _mm(box: Any) -> Box:
    return tuple(value / NM for value in box)


def _line_mm(ends: Any) -> Box:
    """The box of a horizontal or a vertical line. It has no area, but a text can touch it."""
    xs, ys = zip(*ends, strict=True)
    return _mm((min(xs), min(ys), max(xs), max(ys)))


def _inside(box: Box, body: Box) -> bool:
    return body[0] <= box[0] and body[1] <= box[1] and box[2] <= body[2] and box[3] <= body[3]
