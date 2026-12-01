"""The orientation and the fields of a schematic label, as the Label Properties dialog of
the schematic editor of KiCad 10.0.8 changes them (DIALOG_LABEL_PROPERTIES).

- The spin style of a label (SCH_LABEL_BASE::SetSpinStyle and GetSpinStyle, the angle
  of SCH_IO_KICAD_SEXPR::saveText).
- The orientation for a point ("Auto-rotate on placement": SCH_EDIT_FRAME::AutoRotateItem,
  SCH_SCREEN::GetLabelOrientationForPoint, GetPinSpinStyle).
- The positions of the fields (SCH_LABEL_BASE::AutoplaceFields), with the length of the
  body of a global label (GetBodyBoundingBox) from its outline points.

The positions are in IU (100 nm), as the other parsers of the schematic.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from ..errors import WorkbenchError
from .sch_geometry import (
    SYM_MIRROR_X,
    SYM_MIRROR_Y,
    SYM_ORIENT_90,
    SYM_ORIENT_180,
    SYM_ORIENT_270,
    SYM_ROTATE_CLOCKWISE,
    SYM_ROTATE_COUNTERCLOCKWISE,
    kiround,
)

Point = tuple[int, int]

# The spin styles of KiCad (SPIN_STYLE::RIGHT, UP, LEFT, BOTTOM) with the names of the
# tool. KiCad saves the angle of the spin style (saveText): 0, 90, 180 and 270.
RIGHT, UP, LEFT, DOWN = "right", "up", "left", "down"
SPINS = (RIGHT, UP, LEFT, DOWN)
SPIN_ANGLES = {RIGHT: 0, UP: 90, LEFT: 180, DOWN: 270}


class UnknownLabelError(WorkbenchError):
    """A rule of KiCad for the label uses data that is not in the file."""


# SCH_FIELD::IsNetclassLabelFieldName: the names of the Netclass field of a label in the
# languages of KiCad 10.0.8. parseSchField reads each of them as "Netclass".
_NETCLASS_NAMES = frozenset(
    {
        "Netclass",
        "Net Class",
        "صنف الشبكة",
        "Верига Клас",
        "Classe de xarxa",
        "Třídy spojů",
        "Netklasse",
        "Netzklasse",
        "Κλάση Δικτύου",
        "Clase de red",
        "Ühendusniidiklass",
        "Verkkoluokka",
        "Classe d'Equipot",
        "מחלקת רשת",
        "नेट क्लास",
        "Hálózatosztály",
        "Kelas Net",
        "ネットクラス",
        "ქსელის კლასი",
        "네트 클래스",
        "Grandinių klasė",
        "Tīklu klase",
        "Nettklasse",
        "Klasy sieci",
        "Classes da rede",
        "Classe de Rede",
        "Класс цепей",
        "Triedy spojov",
        "Razred vozlišča",
        "Класа везе",
        "Nätklass",
        "நிகர வகுப்பு",
        "నెట్ క్లాస్",
        "เน็ตคลาส",
        "Ağ Sınıfı",
        "Клас зв'язків",
        "Lớp mạng",
        "网络类",
        "網路類",
    }
)


def netclass_name(name: str) -> str:
    """The name of a field of a label as parseSchField reads it: "Netclass" for a name of
    the Netclass field in a language of KiCad, else the name."""
    return "Netclass" if name in _NETCLASS_NAMES else name


def spin_of(angle: float, horizontal_justify: str) -> str:
    """SCH_LABEL_BASE::GetSpinStyle of a label that the parser reads: the angle of the
    (at ...) after EDA_ANGLE::KeepUpright (0 or 90), and the horizontal justify of the
    (effects ...) ("right": LEFT or BOTTOM)."""
    degrees = angle % 360
    upright = 0 if degrees <= 45 or degrees >= 315 or 135 < degrees <= 225 else 90
    if upright == 90:
        return DOWN if horizontal_justify == "right" else UP
    return LEFT if horizontal_justify == "right" else RIGHT


def spin_horizontal_justify(spin: str) -> str:
    """The horizontal justify of SetSpinStyle: left for RIGHT and UP, right for LEFT and
    BOTTOM (the text goes away from the point of the label)."""
    return "left" if spin in (RIGHT, UP) else "right"


# GetPinSpinStyle: the spin style of the orientation of the library pin
# (SCH_PIN::GetOrientation: the angle of the (at ...) of the pin, parseSymbolPin).
_PIN_SPINS = {0: LEFT, 180: RIGHT, 90: DOWN, 270: UP}
_TURN_90 = {UP: LEFT, DOWN: RIGHT, LEFT: DOWN, RIGHT: UP}
_TURN_270 = {UP: RIGHT, DOWN: LEFT, LEFT: UP, RIGHT: DOWN}
_TURN_180 = {UP: DOWN, DOWN: UP, LEFT: RIGHT, RIGHT: LEFT}


def pin_spin(pin_angle: int, orientation: int) -> str:
    """GetPinSpinStyle: the spin style of a label on a pin of a symbol.

    Args:
        pin_angle: The angle of the library pin (0, 90, 180 or 270).
        orientation: SCH_SYMBOL::GetOrientation (sch_geometry.symbol_orientation).
    """
    spin = _PIN_SPINS.get(pin_angle, UP)
    rotation = orientation & ~(SYM_MIRROR_X | SYM_MIRROR_Y)
    if rotation in (SYM_ROTATE_CLOCKWISE, SYM_ORIENT_90):
        spin = _TURN_90[spin]
    elif rotation in (SYM_ROTATE_COUNTERCLOCKWISE, SYM_ORIENT_270):
        spin = _TURN_270[spin]
    elif rotation == SYM_ORIENT_180:
        spin = _TURN_180[spin]
    if orientation & SYM_MIRROR_X and spin in (UP, DOWN):
        spin = UP if spin == DOWN else DOWN
    if orientation & SYM_MIRROR_Y and spin in (LEFT, RIGHT):
        spin = LEFT if spin == RIGHT else RIGHT
    return spin


def _vector_degrees(dx: int, dy: int) -> float:
    """EDA_ANGLE( VECTOR2D ): the exact angles of the axes and the diagonals, else atan2."""
    if dx == 0 and dy == 0:
        return 0.0
    if dy == 0:
        return 0.0 if dx >= 0 else -180.0
    if dx == 0:
        return 90.0 if dy >= 0 else -90.0
    if dx == dy:
        return 45.0 if dx >= 0 else -135.0
    if dx == -dy:
        return -45.0 if dx >= 0 else 135.0
    return math.atan2(dy, dx) / (math.pi / 180.0)


def line_spin(start: Point, end: Point, point: Point) -> str:
    """The orientation that a line at the point gives (GetLabelOrientationForPoint):
    from SCH_LINE::Angle, normalized to [-90, 90]. A horizontal line (-45 < angle <= 45)
    gives RIGHT at its end and LEFT at each other point, for a line from the left to the
    right (the opposite for the other direction); a vertical line gives BOTTOM or UP in
    the same way."""
    degrees = _vector_degrees(end[0] - start[0], end[1] - start[1])
    while degrees < -90.0:
        degrees += 180.0
    while degrees > 90.0:
        degrees -= 180.0
    at_end = end == point
    if -45 < degrees <= 45:
        if start[0] <= end[0]:
            return RIGHT if at_end else LEFT
        return LEFT if at_end else RIGHT
    if start[1] <= end[1]:
        return DOWN if at_end else UP
    return UP if at_end else DOWN


def line_box_holds(start: Point, end: Point, width: int, point: Point) -> bool:
    """SCH_LINE::GetBoundingBox (half the pen width at each side, and 1 IU more at the
    right and the bottom) holds the point: EE_RTREE::Overlapping finds the line."""
    half = width // 2
    xmin, xmax = sorted((start[0], end[0]))
    ymin, ymax = sorted((start[1], end[1]))
    x, y = point
    return xmin - half <= x <= xmax + half + 1 and ymin - half <= y <= ymax + half + 1


@dataclass(frozen=True)
class PointItem:
    """An item that EE_RTREE::Overlapping can find at the point of the label.

    found: True when KiCad finds it for sure, None when the file does not tell (for
    example a pen width of the net class, or a hidden pin outside the box of the
    symbol). spins: the orientations that the item can give (more than one: for example
    a symbol that shows an other unit in each sheet path)."""

    what: str
    spins: frozenset[str]
    found: bool | None


def orientation_for_point(default: str, items: Iterable[PointItem]) -> str:
    """SCH_SCREEN::GetLabelOrientationForPoint: the orientation of the last item at the
    point that gives one, in the order of the R-tree, else the default (the current
    orientation of the label).

    Raises:
        UnknownLabelError: The result depends on data that is not in the file: the
            order of the R-tree when the items give different orientations, an item
            that KiCad can find or not and that changes the result, or an item with an
            orientation from data that is not in the file (no spins).
    """
    items = list(items)
    unknown = [item for item in items if item.found is None and not item.spins]
    if unknown:
        raise UnknownLabelError(
            f"the orientation that {unknown[0].what} gives at the point of the label comes from "
            "data that is not in the file."
        )
    possible = {spin for item in items for spin in item.spins}
    if not any(item.found for item in items):
        possible.add(default)
    if len(possible) > 1:
        what = ", ".join(item.what for item in items)
        raise UnknownLabelError(
            f"the items at the point of the label can give different orientations ({what}): "
            "KiCad uses the last one that it finds in the order of its R-tree, and the file "
            "gives neither that order nor if KiCad finds each item."
        )
    return possible.pop()


def text_offset(text_height: int, ratio: float) -> int:
    """SCH_TEXT::GetTextOffset: the text offset ratio of the schematic times the text
    height."""
    return kiround(ratio * text_height)


def text_pen_width(text_width: int, text_height: int, thickness: int, bold: bool) -> int:
    """EDA_TEXT::GetEffectiveTextPenWidth with no default pen width (SCH_TEXT::GetPenWidth):
    the thickness of the font, else the pen of a bold or a normal text (GetPenSizeForBold:
    1/5, GetPenSizeForNormal: 1/8 of the text width), clamped to 1/4 of the lower size
    (ClampTextPenSize)."""
    pen = thickness
    if pen <= 1:
        pen = kiround(text_width / 5.0) if bold else kiround(text_width / 8.0)
    return min(pen, kiround(min(abs(text_width), abs(text_height)) * 0.25))


def body_length(outline: Iterable[Point], pen_width: int) -> int:
    """SCH_LABEL_BASE::GetBodyBoundingBox( nullptr ).GetSizeMax(): the box of the outline
    points (CreateGraphicShape), inflated by half the text pen width at each side, then
    its larger size."""
    points = list(outline)
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    grow = 2 * (pen_width // 2)
    return max(max(xs) - min(xs) + grow, max(ys) - min(ys) + grow)


@dataclass(frozen=True)
class FieldPlace:
    """The position, the text angle and the horizontal justify of a field."""

    position: Point
    angle: int
    justify: str


def autoplace_fields(
    spin: str,
    global_label: bool,
    text_position: Point,
    text_height: int,
    margin: int,
    pen_width: int,
    label_length: int,
    fields: list[tuple[bool, int]],
) -> list[FieldPlace]:
    """SCH_LABEL_BASE::AutoplaceFields: the place of each field of a label.

    Args:
        spin: The spin style of the label.
        global_label: A global label (its fields start after the outline).
        text_position: The text position of the label (its point).
        text_height: The text height of the label.
        margin: Two times the text offset (GetTextOffset).
        pen_width: The text pen width of the label (GetPenWidth).
        label_length: The body length (body_length). Only the intersheet references
            field uses it: give 0 for a label with no such field.
        fields: For each field in its order: (it is the intersheet references field,
            the text height of the field).
    """
    accumulated = text_height // 2
    if global_label:
        accumulated += margin + pen_width + margin
    places = []
    for is_refs, height in fields:
        along = label_length + margin
        across = accumulated + height // 2
        if spin == LEFT:
            angle, justify = 0, "right"
            offset = (-along, 0) if is_refs else (0, across)
        elif spin == UP:
            angle, justify = 90, "left"
            offset = (0, -along) if is_refs else (across, 0)
        elif spin == RIGHT:
            angle, justify = 0, "left"
            offset = (along, 0) if is_refs else (0, across)
        else:
            angle, justify = 90, "right"
            offset = (0, along) if is_refs else (across, 0)
        places.append(
            FieldPlace((text_position[0] + offset[0], text_position[1] + offset[1]), angle, justify)
        )
        if is_refs:
            accumulated += height + margin
    return places
