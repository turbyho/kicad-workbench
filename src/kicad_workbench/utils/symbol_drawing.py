"""A new symbol: a rectangle with the pins on its four sides, on the grid of the schematic."""

import math
from collections import Counter
from dataclasses import dataclass

from ..errors import InputError
from .board_reader import number
from .library_reader import pad_numbers
from .library_text import GENERATOR, SYMBOL_FORMAT, effects, quoted

GRID = 2.54
TEXT = 1.27
CHARACTER = 1.1  # The width of a character with the size TEXT, with its space.
LINE = 0.254
LONGEST = 7.62  # The longest pin.
SIDES = {"left": 0, "right": 180, "top": 270, "bottom": 90}


@dataclass(frozen=True)
class NewPin:
    """A pin of a new symbol. gap leaves one place free before the pin."""

    number: str
    name: str
    type: str
    side: str
    unit: int = 1
    shape: str = "line"
    hidden: bool = False
    gap: bool = False


@dataclass(frozen=True)
class NewSymbol:
    """The data of a new symbol."""

    name: str
    reference: str
    pins: list[NewPin]
    description: str
    datasheet: str = ""
    footprint: str = ""
    keywords: str = ""
    filters: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Box:
    """The body of a unit: its half width, its top and its bottom. Y goes upwards."""

    half: float
    top: float
    bottom: float


def check_symbol(symbol: NewSymbol) -> None:
    """Refuse the data that make no correct symbol.

    Raises:
        InputError: A number is there two times or is empty, or a unit is missing.
    """
    if not symbol.pins:
        raise InputError("Give the pins of the symbol.")
    if not symbol.reference.isalpha():
        raise InputError(
            f"The reference {symbol.reference!r} must have only letters, for example U."
        )
    if any(not pin.number for pin in symbol.pins):
        raise InputError("Each pin needs a number.")
    numbers = Counter(number for pin in symbol.pins for number in pad_numbers(pin.number))
    twice = [number for number, count in numbers.items() if count > 1]
    if twice:
        raise InputError(f"More than one pin has the number {', '.join(twice)}.")
    units = {pin.unit for pin in symbol.pins}
    if units != set(range(1, len(units) + 1)):
        raise InputError(
            f"The units must be 1, 2, 3 and so on, with no gap. Given: {sorted(units)}"
        )


def symbol_text(symbol: NewSymbol) -> str:
    """The text of a library with only the new symbol."""
    units = sorted({pin.unit for pin in symbol.pins})
    parts = {unit: [pin for pin in symbol.pins if pin.unit == unit] for unit in units}
    # KiCad writes the numbers of a pin for more than one pad below each other.
    characters = max(
        len(part.strip("[] ")) for pin in symbol.pins for part in pin.number.split(",")
    )
    length = min(max(characters, 2) * TEXT, LONGEST)
    boxes = {unit: _box(pins, length) for unit, pins in parts.items()}
    # All units have the texts at the same place: above each body, and to the right of the top pins.
    above = max(box.top for box in boxes.values())
    top = [x for pins in parts.values() for x in _places([p for p in pins if p.side == "top"])]
    left = max(top) + TEXT if top else -boxes[1].half
    properties = [
        _property("Reference", symbol.reference, left, above + 3 * TEXT),
        _property("Value", symbol.name, left, above + TEXT),
        _property("Footprint", symbol.footprint),
        _property("Datasheet", symbol.datasheet),
        _property("Description", symbol.description),
        _property("ki_keywords", symbol.keywords),
        _property("ki_fp_filters", " ".join(symbol.filters)),
    ]
    bodies = []
    for unit in units:
        lines = [_rectangle(boxes[unit])]
        for side in SIDES:
            pins = [pin for pin in parts[unit] if pin.side == side]
            for pin, place in zip(pins, _places(pins), strict=True):
                lines.append(_pin(pin, place, boxes[unit], length))
        bodies.append(f"(symbol {quoted(f'{symbol.name}_{unit}_1')} {' '.join(lines)})")
    return (
        f'(kicad_symbol_lib (version {SYMBOL_FORMAT}) (generator "{GENERATOR}")\n'
        f"(symbol {quoted(symbol.name)} (exclude_from_sim no) (in_bom yes) (on_board yes)\n"
        + "\n".join([*properties, *bodies])
        + "))\n"
    )


def _places(pins: list[NewPin]) -> list[float]:
    """The positions of the pins of one side, around 0 and on the grid."""
    slots, slot = [], -1
    for index, pin in enumerate(pins):
        slot += 2 if pin.gap and index else 1
        slots.append(slot)
    middle = (slot + 1) // 2
    return [(slot - middle) * GRID for slot in slots]


def _box(pins: list[NewPin], length: float) -> _Box:
    """The body of a unit. The outer ends of all pins are on the grid."""
    sides = {side: [pin for pin in pins if pin.side == side] for side in SIDES}
    names = {
        side: max((len(pin.name) for pin in group if not pin.hidden), default=0) * CHARACTER
        for side, group in sides.items()
    }
    columns = [abs(x) for side in ("top", "bottom") for x in _places(sides[side])]
    rows = [-y for side in ("left", "right") for y in _places(sides[side])] or [0]
    half = max(max(names["left"], names["right"]) + GRID, max(columns, default=0) + GRID, 2 * GRID)
    top, bottom = max(rows) + GRID, min(rows) - GRID
    # The names of the pins at the top and at the bottom are vertical, in the body.
    top += _up(names["top"])
    bottom -= _up(names["bottom"])
    return _Box(
        _up(half + length) - length, _up(top + length) - length, length - _up(length - bottom)
    )


def _up(value: float) -> float:
    return math.ceil(value / GRID - 1e-9) * GRID


def _property(name: str, value: str, x: float | None = None, y: float = 0) -> str:
    if x is None:
        return f"(property {quoted(name)} {quoted(value)} (at 0 0 0) (hide yes) {effects(TEXT)})"
    place = f"(at {number(x)} {number(y)} 0)"
    return f"(property {quoted(name)} {quoted(value)} {place} {effects(TEXT, justify='left')})"


def _rectangle(box: _Box) -> str:
    return (
        f"(rectangle (start {number(-box.half)} {number(box.top)}) "
        f"(end {number(box.half)} {number(box.bottom)}) "
        f"(stroke (width {LINE}) (type default)) (fill (type background)))"
    )


def _pin(pin: NewPin, place: float, box: _Box, length: float) -> str:
    x, y = {
        "left": (-box.half - length, -place),
        "right": (box.half + length, -place),
        "top": (place, box.top + length),
        "bottom": (place, box.bottom - length),
    }[pin.side]
    return (
        f"(pin {pin.type} {pin.shape} (at {number(x)} {number(y)} {SIDES[pin.side]}) "
        f"(length {number(length)}){' (hide yes)' if pin.hidden else ''} "
        f"(name {quoted(pin.name)} {effects(TEXT)}) "
        f"(number {quoted(pin.number)} {effects(TEXT)}))"
    )
