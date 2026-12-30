"""New symbols on a sheet: KiCad takes them from the library, the tool gives them their references,
their values and the places of their texts.

KiCad cannot change a new symbol before the end of its step. Thus the tool places the symbols two
times: in a step that it drops, to check their places, and then for the user. A second step gives
them their values and texts. A symbol that a client creates from its data gets an own copy of the
library symbol in the schematic, thus the tool does not do that.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from ..errors import InputError
from .component_edit import Placed, placed_symbols, update_symbol
from .counts import count_of
from .schematic_reader import Netlist, natural_key
from .sheet_change import change_sheet, check_one_use, groups, on_sheet
from .sheet_items import Point, SheetItems, is_on, outside_of, pins_of, point_of
from .sheet_page import Page, page_of

NM = 1_000_000
GRID = 1_270_000  # The pins of the libraries and the wires are on this grid.
GAP = 1_270_000  # From the body of a symbol to its texts.
LINE = 2_540_000  # From one text to the next one.

Box = tuple[int, int, int, int]  # left, top, right, bottom


@dataclass(frozen=True)
class NewSymbol:
    """A symbol to place. The position is in mm, an empty text keeps the value of the library."""

    lib_id: str
    x: float
    y: float
    reference: str = ""
    value: str = ""
    footprint: str = ""
    rotation: int = 0
    mirror: str = ""
    unit: int = 1


@dataclass(frozen=True)
class PlacedPin:
    """A pin on the sheet: its place, and the side of the symbol where it is."""

    number: str
    name: str
    type: str
    place: Point
    side: str


@dataclass(frozen=True)
class NewPart:
    """A symbol on the sheet."""

    reference: str
    unit: int
    symbol: str
    value: str
    place: Point
    pins: tuple[PlacedPin, ...]


def add_symbols(
    schematic: Any, sheet: Any, new: list[NewSymbol]
) -> tuple[list[NewPart], list[str]]:
    """Place symbols on a sheet, as two steps of Ctrl+Z.

    Returns:
        The new symbols, and the warnings.

    Raises:
        InputError: A symbol is not in a library, a reference is not free, or a pin is not on the
            grid or touches an other item.
        KicadError: KiCad refuses a request.
    """
    check_one_use(schematic, sheet)
    placed = placed_symbols(schematic)
    with dropped_step(schematic):
        trial = from_libraries(schematic.for_sheet(sheet), new)
    used = [(item.symbol.reference, item.symbol.unit, name_of(item.symbol)) for item in placed]
    here = [item.reference for item in on_sheet(placed, sheet)]
    names = []
    for item, symbol in zip(new, trial, strict=True):
        names.append(_reference(item, symbol, used, here))
        used.append((names[-1], symbol.unit, item.lib_id))
        symbol.reference = names[-1]
    _check_page(trial, page_of(schematic, sheet))
    _check_places(SheetItems(schematic, sheet, placed), trial)
    new = [replace(item, reference=name) for item, name in zip(new, names, strict=True)]
    symbols: list[Any] = []

    def place(editor: Any) -> None:
        symbols.extend(from_libraries(editor, new))

    def complete(editor: Any) -> None:
        units = {item.symbol.reference: item.symbol for item in placed}
        for item, symbol in zip(new, symbols, strict=True):
            symbol.reference = item.reference
            if other := units.get(item.reference):
                _take_values(symbol, other)
            if item.value:
                symbol.value = item.value
            if item.footprint:
                symbol.footprint_field.text.value = item.footprint
            arrange_texts(symbol)
            update_symbol(editor, symbol)
            units[item.reference] = symbol

    references = set(names)

    def check(before: Netlist, after: Netlist) -> str:
        """The old pins must have the same connections as before."""
        old = {frozenset(pin for pin in g if pin[0] not in references) for g in groups(before)}
        now = {frozenset(pin for pin in g if pin[0] not in references) for g in groups(after)}
        if old - {frozenset()} != now - {frozenset()}:
            return "The new symbols change the connections of other components."
        return ""

    change_sheet(schematic, sheet, {"Place symbols": place, "Values and texts": complete}, check)
    parts = [part_of(symbol) for symbol in symbols]
    now = [part_of(symbol) for symbol in schematic.get_symbols(sheet_path=sheet)]
    copies: dict[str, list[str]] = {}
    missing = []
    for part in parts:
        same = next((p for p in now if replace(p, symbol=part.symbol) == part), None)
        if same is None or not is_from(same.symbol, part.symbol):
            missing.append(part.reference)
        elif same.symbol != part.symbol:
            copies.setdefault(part.symbol, []).append(part.reference)
    if missing:
        raise InputError(
            f"KiCad did not place {', '.join(missing)} as given. Tell the user to examine the "
            "sheet, and to remove the last two steps (Ctrl+Z) when the schematic is open."
        )
    warnings = [
        f"The schematic has an other version of {lib_id} than the library. KiCad gave "
        f"{', '.join(references)} the version of the library, and the old components keep theirs. "
        "update_symbols_from_library brings them to the library."
        for lib_id, references in copies.items()
    ]
    return parts, warnings + _overlaps(on_sheet(placed, sheet), symbols)


def _take_values(symbol: Any, other: Any) -> None:
    """Give a new unit the fields, the attributes and the variants of an other unit of its component."""
    new, old = symbol.proto, other.proto
    for name in ("value_field", "footprint_field", "datasheet_field", "description_field"):
        getattr(new, name).text.text = getattr(old, name).text.text
    new.attributes.CopyFrom(old.attributes)
    new.variants.CopyFrom(old.variants)
    del new.user_fields[:]
    for field in old.user_fields:
        copy = new.user_fields.add()
        copy.CopyFrom(field)
        copy.text.position.x_nm += new.position.x_nm - old.position.x_nm
        copy.text.position.y_nm += new.position.y_nm - old.position.y_nm


def part_of(symbol: Any) -> NewPart:
    """The data of a placed symbol."""
    from kipy.proto.common.types.base_types_pb2 import ElectricalPinType

    pins = [
        PlacedPin(
            number=pin.number,
            name=pin.name,
            type=ElectricalPinType.Name(pin.proto.electrical_type)
            .removeprefix("EPT_")
            .lower()
            .replace("_", " "),
            place=point_of(symbol.pin_position(pin)),
            side=side_of(outside_of(symbol, pin)),
        )
        for pin in pins_of(symbol)
    ]
    return NewPart(
        reference=symbol.reference,
        unit=symbol.unit,
        symbol=name_of(symbol),
        value=symbol.value,
        place=point_of(symbol.position),
        pins=tuple(sorted(pins, key=lambda pin: natural_key(pin.number))),
    )


def side_of(direction: Point) -> str:
    """The name of a direction on the sheet."""
    return {(-1, 0): "left", (1, 0): "right", (0, -1): "top", (0, 1): "bottom"}[direction]


def name_of(symbol: Any) -> str:
    lib_id = symbol.definition.id
    return f"{lib_id.library}:{lib_id.name}" if lib_id.library else lib_id.name


def is_from(name: str, lib_id: str) -> bool:
    """If the name of a placed symbol is a library symbol, or a copy of it in the schematic.

    A schematic can have an other version of the library symbol. KiCad then names the new version
    "R_1", and the API gives no library for it.
    """
    return name == lib_id or bool(re.fullmatch(rf"{re.escape(lib_id.partition(':')[2])}_\d+", name))


@contextmanager
def dropped_step(schematic: Any) -> Iterator[None]:
    """A step that changes nothing in the schematic."""
    step = schematic.begin_commit()
    try:
        yield
    finally:
        schematic.drop_commit(step)


def from_libraries(editor: Any, new: list[NewSymbol]) -> list[Any]:
    """Let KiCad place the symbols."""
    from kipy.errors import ApiError
    from kipy.geometry import Vector2
    from kipy.proto.schematic.schematic_types_pb2 import SchematicSymbolOrientation as Turn

    turns = {0: Turn.SSO_0, 90: Turn.SSO_90, 180: Turn.SSO_180, 270: Turn.SSO_270}
    symbols = []
    for item in new:
        if ":" not in item.lib_id:
            raise InputError(
                f"{item.lib_id!r} is not a symbol of a library. Give library:name, for "
                "example Device:R. Nothing changed."
            )
        try:
            symbol = editor.place_symbol_from_library(
                item.lib_id,
                Vector2.from_xy(round(item.x * NM), round(item.y * NM)),
                orientation=turns[item.rotation],
                unit=item.unit,
                reference=item.reference or None,
                mirror_x=item.mirror == "x",
                mirror_y=item.mirror == "y",
            )
        except ApiError as error:
            raise InputError(
                f"KiCad cannot place {item.lib_id}: {error}. Nothing changed. search_library "
                "finds the symbols."
            ) from error
        units = symbol.definition.unit_count or 1
        if not 1 <= item.unit <= units:
            raise InputError(
                f"{item.lib_id} has {count_of(units, 'unit')}, not a unit {item.unit}. Nothing "
                "changed."
            )
        # KiCad gives the style 0, and then it draws all body styles of a gate over each other.
        symbol.proto.body_style.style = symbol.proto.body_style.style or 1
        symbols.append(symbol)
    return symbols


def _reference(
    new: NewSymbol, symbol: Any, used: list[tuple[str, int, str]], here: list[str]
) -> str:
    """The reference of a new symbol: the given one, or the first free number.

    here: the references on the sheet. A design can have an own range of numbers on each sheet
    (R201, R202): the first free number is thus not below the lowest one of the sheet.
    """
    prefix = re.sub(r"[0-9?]+$", "", symbol.reference)
    if not new.reference:
        numbers = {reference for reference, *_ in used}
        # KiCad numbers the power symbols #PWR01, #PWR02, #PWR010.
        zero = "0" if prefix.startswith("#") else ""
        same = [re.fullmatch(rf"{re.escape(prefix)}0*([1-9][0-9]*)", name) for name in here]
        number = min((int(found[1]) for found in same if found), default=1)
        while f"{prefix}{zero}{number}" in numbers:
            number += 1
        return f"{prefix}{zero}{number}"
    if not re.fullmatch(r"[^\W\d]\w*[0-9]+|#\w*[0-9]+", new.reference):
        raise InputError(
            f"{new.reference!r} is not a reference: give letters and a number, for example "
            f"{prefix or 'U'}1. Nothing changed."
        )
    for unit, name in [
        (unit, name) for reference, unit, name in used if reference == new.reference
    ]:
        if not is_from(name, new.lib_id):
            raise InputError(
                f"{new.reference} is in use: it is {name}. Give no reference to get the next free "
                "one. Nothing changed."
            )
        if unit == new.unit:
            raise InputError(
                f"{new.reference} has its unit {unit} on a sheet already. Give no reference to "
                "get the next free one, or an other unit. Nothing changed."
            )
    return new.reference


def shapes_of(symbol: Any) -> list[Box]:
    """The box of each graphic shape of a placed symbol, with no pins."""
    from kipy.geometry import Vector2
    from kipy.schematic_types import SchematicGraphicShape

    unit, style = symbol.unit or 1, symbol.proto.body_style.style or 1
    boxes = []
    for child in symbol.definition.items:
        if (
            isinstance(child.item, SchematicGraphicShape)
            and child.proto.unit.unit in (0, unit)
            and child.proto.body_style.style in (0, style)
            and (box := child.item.shape.bounding_box()) is not None
        ):
            x, y = box.pos.x, box.pos.y
            ends = (x, y), (x + box.size.x, y + box.size.y)
            xs, ys = zip(
                *(point_of(symbol.transform_point(Vector2.from_xy(*end))) for end in ends),
                strict=True,
            )
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return boxes


def body_of(symbol: Any) -> Box:
    """The box of the graphics of a placed symbol, with no pins. The origin when it has none."""
    x, y = point_of(symbol.position)
    lefts, tops, rights, bottoms = zip(*(shapes_of(symbol) or [(x, y, x, y)]), strict=True)
    return min(lefts), min(tops), max(rights), max(bottoms)


def pin_line(pin: PlacedPin, place: Point, box: Box) -> tuple[Point, Point]:
    """The line of a pin as the sheet shows it: from its end to the body."""
    left, top, right, bottom = box
    x, y = place
    return place, {
        "left": (max(x, left), y),
        "right": (min(x, right), y),
        "top": (x, max(y, top)),
        "bottom": (x, min(y, bottom)),
    }[pin.side]


def arrange_texts(symbol: Any) -> bool:
    """Put the reference and the value next to the body, on a side with no pin.

    A power symbol, and a symbol with pins on all sides, keeps its places: the answer is False.
    """
    from kipy.proto.schematic.schematic_types_pb2 import SchematicSymbolType

    if symbol.definition.proto.type != SchematicSymbolType.SST_NORMAL:
        return False
    sides = {side_of(outside_of(symbol, pin)) for pin in pins_of(symbol)}
    left, top, right, bottom = body_of(symbol)
    x, y = (left + right) // 2, (top + bottom) // 2
    texts = [symbol.reference_field, symbol.value_field]
    if "right" not in sides:
        places = [(right + GAP, y - LINE // 2), (right + GAP, y + LINE // 2)]
        align = "left"
    elif not {"top", "bottom"} & sides:
        places = [(x, top - GAP), (x, bottom + GAP)]
        align = "center"
    elif "top" not in sides:
        places = [(x, top - GAP - LINE), (x, top - GAP)]
        align = "center"
    elif "bottom" not in sides:
        places = [(x, bottom + GAP), (x, bottom + GAP + LINE)]
        align = "center"
    elif "left" not in sides:
        places = [(left - GAP, y - LINE // 2), (left - GAP, y + LINE // 2)]
        align = "right"
    else:
        return False
    for text, place in zip(texts, places, strict=True):
        _place_text(symbol, text, place, align)
    return True


def _place_text(symbol: Any, field: Any, place: Point, align: str) -> None:
    """Put a horizontal text of a symbol at a place of the sheet.

    KiCad turns the direction of the text and its alignment together with the symbol.
    """
    from kipy.geometry import Vector2
    from kipy.proto.common.types.enums_pb2 import HorizontalAlignment as Side
    from kipy.proto.common.types.enums_pb2 import VerticalAlignment

    is_turned = point_of(symbol.transform.apply(Vector2.from_xy(1, 0)))[0] == 0
    # The direction of the text in the symbol, then on the sheet.
    direction = Vector2.from_xy(0, -1) if is_turned else Vector2.from_xy(1, 0)
    if point_of(symbol.transform.apply(direction))[0] < 0:
        align = {"left": "right", "right": "left"}.get(align, align)
    text = field.text
    text.position = Vector2.from_xy(*place)
    text.attributes.angle = 90 if is_turned else 0
    text.attributes.horizontal_alignment = {
        "left": Side.HA_LEFT,
        "center": Side.HA_CENTER,
        "right": Side.HA_RIGHT,
    }[align]
    text.attributes.vertical_alignment = VerticalAlignment.VA_CENTER


def _check_page(symbols: list[Any], page: Page) -> None:
    """Refuse a symbol outside of the page."""
    for symbol in symbols:
        x, y = point_of(symbol.position)
        if not (0 <= x <= page.width * NM and 0 <= y <= page.height * NM):
            raise InputError(
                f"{symbol.reference} at {shown((x, y))} is outside of the page ({page.name}, "
                f"{page.width:g} x {page.height:g} mm). Nothing changed."
            )


def _check_places(items: SheetItems, symbols: list[Any]) -> None:
    """Refuse a pin that is not on the grid, or that touches an other item."""
    here = dict(items.others)
    for symbol in symbols:
        own = {}
        for pin in pins_of(symbol):
            place = point_of(symbol.pin_position(pin))
            name = f"{symbol.reference}.{pin.number}"
            if place[0] % GRID or place[1] % GRID:
                raise InputError(
                    f"The pin {name} would be at {shown(place)}, not on the grid of 1.27 mm: a "
                    "wire cannot reach it. Give a position on the grid. Nothing changed."
                )
            touched = list(here.get(place, []))
            touched += ["a wire" for _, *ends in items.wires if is_on(place, *ends)][:1]
            touched += [f"the label {i.text.value}" for i, at in items.labels if at == place]
            touched += ["a no-connect flag"] * (place in items.flags)
            if touched:
                raise InputError(
                    f"The pin {name} would touch {', '.join(touched)} at {shown(place)}. "
                    "Give an other position, and connect the pins with connect_pins. Nothing "
                    "changed."
                )
            own.setdefault(place, []).append(name)
        here |= own


def _overlaps(old: list[Any], new: list[Any]) -> list[str]:
    """A text for each new symbol whose body is above the body of an other symbol."""
    boxes = [(symbol.reference, body_of(symbol)) for symbol in (*old, *new)]
    result = []
    for index in range(len(old), len(boxes)):
        name, (left, top, right, bottom) = boxes[index]
        others = [
            other
            for other, box in boxes[:index]
            if left < box[2] and box[0] < right and top < box[3] and box[1] < bottom
        ]
        if others:
            result.append(f"The body of {name} is above the body of {', '.join(others)}.")
    return result


def shown(place: Point) -> str:
    """A place in mm."""
    return f"({place[0] / NM:g}, {place[1] / NM:g})"


def find_placed(placed: list[Placed], sheet: Any, reference: str) -> list[Any]:
    """The units of a component on a sheet.

    Raises:
        InputError: The sheet does not have the component.
    """
    symbols = [symbol for symbol in on_sheet(placed, sheet) if symbol.reference == reference]
    if not symbols:
        raise InputError(f"The sheet has no component {reference!r}. Nothing changed.")
    return symbols
