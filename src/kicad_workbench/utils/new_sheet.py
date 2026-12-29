"""A new sheet of the hierarchy with its pins, and new pins of a sheet that is there.

KiCad makes the file of a new sheet at the save. When a file with this name is there already, KiCad
takes its content into the design and writes over the file. Thus the name must be free.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import InputError
from .block_move import overlap, parts_of
from .component_edit import placed_symbols
from .connection_drawing import label_shape
from .documents import Project
from .schematic_edit import sheet_files
from .schematic_reader import Netlist
from .sheet_change import change_sheet, check_one_use, find_sheet, net_names, sheet_names
from .sheet_items import Point, SheetItems, is_on, path_of, point_of
from .sheet_page import page_of
from .symbol_placement import GRID, NM, Box, shown

STEP = 2 * GRID  # From one pin to the next one, and from a corner to the first pin.
LETTER = 1_270_000  # The width of a letter of a pin, with some reserve.
TEXT_GAP = 762_000  # From the edge of the sheet symbol to its name and to its file name.
SIDES = ("left", "right", "top", "bottom")


@dataclass(frozen=True)
class NewPin:
    """A pin of a sheet symbol. It connects to the hierarchical label with its name."""

    name: str
    side: str = "left"
    shape: str = "passive"


@dataclass(frozen=True)
class NewSheet:
    """A sheet to add. A size of 0: from its pins. No file: from its name."""

    name: str
    x: float
    y: float
    width: float = 0
    height: float = 0
    file: str = ""
    pins: list[NewPin] = field(default_factory=list)


@dataclass(frozen=True)
class SheetPlace:
    """A sheet symbol on its parent sheet, with the places of its pins."""

    path: str
    file: str
    box: Box
    pins: list[tuple[str, str, Point]]  # The name, the side and the place.


def sheet_places(schematic: Any, sheet: Any) -> list[SheetPlace]:
    """The sheet symbols on a sheet."""
    parent = _path(schematic, sheet)
    return [_place_of(parent, symbol) for symbol in schematic.get_sheet_symbols(sheet_path=sheet)]


def add_sheet(project: Project, opened: Any, parent: Any, new: NewSheet) -> SheetPlace:
    """Add a sheet to a parent sheet, as one step of Ctrl+Z.

    Raises:
        InputError: The name or the file is in use, the place is not free, or a pin is not correct.
            Nothing changed.
        KicadError: KiCad refuses a request.
    """
    from kipy.geometry import Vector2
    from kipy.schematic_types import SheetSymbol

    schematic = opened.api
    check_one_use(schematic, parent)
    _check_name(parent, new.name)
    file = _free_file(project, opened, new)
    _check_pins(new.pins, [])
    box = _box(new)
    page = page_of(schematic, parent)
    if box[0] < 0 or box[1] < 0 or box[2] > page.width * NM or box[3] > page.height * NM:
        raise InputError(
            f"The sheet {_text(box)} is not fully on the page ({page.text()}). Nothing changed."
        )
    parts = parts_of(opened.kicad, schematic, parent)
    if found := [part.name for part in parts if any(overlap(box, area) for area in part.boxes)]:
        raise InputError(
            f"The place {_text(box)} is not free: {', '.join(found[:10])}. Nothing changed."
        )
    symbol = SheetSymbol()
    symbol.position = Vector2.from_xy(*box[:2])
    symbol.size = Vector2.from_xy(box[2] - box[0], box[3] - box[1])
    _write_field(symbol.proto.name_field, new.name, (box[0], box[1] - TEXT_GAP), "VA_BOTTOM")
    _write_field(symbol.proto.filename_field, file, (box[0], box[3] + TEXT_GAP), "VA_TOP")
    _add_pins(schematic, parent, symbol, new.pins)
    _change(schematic, parent, "Add a sheet", lambda editor: editor.create_items([symbol]))
    path = f"{_path(schematic, parent)}{new.name}/"
    return next(place for place in sheet_places(schematic, parent) if place.path == path)


def add_pins(schematic: Any, name: str, pins: list[NewPin]) -> SheetPlace:
    """Add pins to the symbol of a sheet, at the first free places of their sides.

    Raises:
        InputError: The sheet has no symbol, a pin is there already, or a side has no free place.
            Nothing changed.
        KicadError: KiCad refuses a request.
    """
    if not pins:
        raise InputError("Give one or more pins.")
    sheet = find_sheet(schematic, name)
    path = _path(schematic, sheet)
    for parent in sheet_names(schematic).values():
        names = [place.path for place in sheet_places(schematic, parent)]
        if path in names:
            break
    else:
        raise InputError(f"The sheet {path} is a root sheet: it has no pins. Nothing changed.")
    check_one_use(schematic, parent)
    symbol = schematic.get_sheet_symbols(sheet_path=parent)[names.index(path)]
    if symbol.locked:
        raise InputError(f"The user locked the sheet {path}. Nothing changed.")
    _check_pins(pins, [pin.text.value for pin in symbol.pins])
    _add_pins(schematic, parent, symbol, pins)
    _change(schematic, parent, "Add sheet pins", lambda editor: editor.update_items([symbol]))
    return next(place for place in sheet_places(schematic, parent) if place.path == path)


def _change(schematic: Any, parent: Any, title: str, change: Any) -> None:
    def check(before: Netlist, after: Netlist) -> str:
        return "" if net_names(before) == net_names(after) else "The change would change nets."

    change_sheet(schematic, parent, {title: change}, check)


def _path(schematic: Any, sheet: Any) -> str:
    names = sheet_names(schematic).items()
    return next(name for name, item in names if path_of(item) == path_of(sheet))


def _place_of(parent: str, symbol: Any) -> SheetPlace:
    from kipy.proto.schematic.schematic_types_pb2 import SheetSide

    x, y = point_of(symbol.position)
    size = symbol.proto.size
    pins = [
        (
            pin.text.value,
            SheetSide.Name(pin.side).removeprefix("SHS_").lower(),
            point_of(pin.position),
        )
        for pin in symbol.pins
    ]
    return SheetPlace(
        f"{parent}{symbol.proto.name_field.text.text}/",
        symbol.proto.filename_field.text.text,
        (x, y, x + size.x_nm, y + size.y_nm),
        pins,
    )


def _check_name(parent: Any, name: str) -> None:
    if not name.strip() or name != name.strip() or re.search(r"[/\n\r\t]", name):
        raise InputError(
            f"{name!r} is no name for a sheet: give a text on one line with no '/'. Nothing changed."
        )
    # KiCad accepts two sheets with one name, but the path of a net is then not clear.
    if name.casefold() in [child.name.casefold() for child in parent.children]:
        raise InputError(f"The parent sheet has a sheet {name!r} already. Nothing changed.")


def _free_file(project: Project, opened: Any, new: NewSheet) -> str:
    """The name of the file of a new sheet.

    Raises:
        InputError: It is no file name of a schematic, or the file is there already.
    """
    file = new.file or re.sub(r"[^\w-]+", "_", new.name.lower()).strip("_") + ".kicad_sch"
    if not re.fullmatch(r"[^/\\:*?\"<>|\n\r\t]+\.kicad_sch", file) or file.startswith("."):
        raise InputError(
            f"{file!r} is no file name for a sheet: give a name with the extension .kicad_sch and "
            "no folder. Nothing changed."
        )
    names = sheet_names(opened.api).values()
    root = next(iter(opened.api.iter_sheets()))
    folders = {item.parent for item in sheet_files(project, root, new_sheets=True)}
    if any(Path(sheet.filename).name.casefold() == file.casefold() for sheet in names) or any(
        (folder / file).exists() for folder in folders
    ):
        raise InputError(
            f"The file {file} is there already. KiCad would take its content into the design and "
            "write over it. Give an other file name. Nothing changed."
        )
    return file


def _check_pins(pins: list[NewPin], old: list[str]) -> None:
    names = list(old)
    for pin in pins:
        if not pin.name.strip() or "\n" in pin.name:
            raise InputError("A sheet pin needs a name on one line. Nothing changed.")
        if pin.side not in SIDES:
            raise InputError(f"{pin.side!r} is no side: {', '.join(SIDES)}. Nothing changed.")
        if pin.name in names:
            raise InputError(f"The sheet would have two pins {pin.name}. Nothing changed.")
        names.append(pin.name)


def _box(new: NewSheet) -> Box:
    """The area of a new sheet symbol, with room for the names of its pins."""
    count = {side: sum(pin.side == side for pin in new.pins) for side in SIDES}
    length = {side: _room(pin.name for pin in new.pins if pin.side == side) for side in SIDES}
    columns, lines = max(count["top"], count["bottom"]), max(count["left"], count["right"])
    width = max(
        length["left"] + length["right"] + (columns + 1) * STEP if columns else 0,
        length["left"] + length["right"],
        len(new.name) * LETTER,
        8 * STEP,
    )
    height = max((lines + 1) * STEP, length["top"] + length["bottom"], 4 * STEP)
    x, y = round(new.x * NM), round(new.y * NM)
    size = [
        round(given * NM) if given else -(-needed // STEP) * STEP
        for given, needed in ((new.width, width), (new.height, height))
    ]
    if any(value % GRID for value in (x, y, *size)) or min(size) <= 0:
        raise InputError(
            "The position and the size of a sheet must be on the grid of 1.27 mm, because its pins "
            "are on its edges. Nothing changed."
        )
    return x, y, x + size[0], y + size[1]


def _room(names: Iterable[str]) -> int:
    """The length of the longest name with its pin, in full steps."""
    longest = max((len(name) + 2 for name in names), default=0)
    return -(-longest * LETTER // STEP) * STEP


def _add_pins(schematic: Any, parent: Any, symbol: Any, pins: list[NewPin]) -> None:
    """Put pins at the first free places of the sides of a sheet symbol.

    Raises:
        InputError: A side has no free place, or a pin would touch an item of the parent sheet.
    """
    from kipy.proto.schematic.schematic_types_pb2 import SchematicLabelSpinStyle as Spin
    from kipy.proto.schematic.schematic_types_pb2 import SheetSide

    # The name of a pin goes from the edge to the inside of the symbol.
    inside = {
        "left": Spin.SLSS_RIGHT,
        "right": Spin.SLSS_LEFT,
        "top": Spin.SLSS_BOTTOM,
        "bottom": Spin.SLSS_UP,
    }
    x, y = point_of(symbol.position)
    right, bottom = x + symbol.proto.size.x_nm, y + symbol.proto.size.y_nm
    items = SheetItems(schematic, parent, placed_symbols(schematic))
    used = {point_of(pin.position) for pin in symbol.pins}
    # The names at the top and the bottom go up and down: they start after the names at the left.
    left = [pin.text.value for pin in symbol.pins if pin.side == SheetSide.SHS_LEFT]
    start = x + STEP + _room([*left, *(pin.name for pin in pins if pin.side == "left")])
    for pin in pins:
        if pin.side in ("left", "right"):
            edge = x if pin.side == "left" else right
            places = [(edge, at) for at in range(y + STEP, bottom, STEP)]
        else:
            edge = y if pin.side == "top" else bottom
            places = [(at, edge) for at in range(start, right, STEP)]
        place = next((place for place in places if place not in used), None)
        if place is None:
            raise InputError(
                f"The {pin.side} side of the sheet has no place for the pin {pin.name}: it has room "
                f"for {len(places)}. Use an other side or a larger sheet. Nothing changed."
            )
        used.add(place)
        _check_free(items, place, pin.name)
        item = symbol.proto.pins.add()
        item.text.text = pin.name
        item.position.x_nm, item.position.y_nm = place
        item.side = SheetSide.Value(f"SHS_{pin.side.upper()}")
        item.spin_style = inside[pin.side]
        item.shape = label_shape(pin.shape)


def _check_free(items: SheetItems, place: Point, name: str) -> None:
    here = [*items.others.get(place, [])]
    here += [f"the label {item.text.value}" for item, at in items.labels if at == place]
    here += ["a no-connect flag"] if place in items.flags else []
    here += ["a wire"] if any(is_on(place, *ends) for _, *ends in items.wires) else []
    if here:
        raise InputError(
            f"The pin {name} would touch {here[0]} at {shown(place)}, and this connects them. "
            "Nothing changed."
        )


def _write_field(message: Any, text: str, place: Point, align: str) -> None:
    from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment

    message.text.text = text
    message.text.position.x_nm, message.text.position.y_nm = place
    attributes = message.text.attributes
    attributes.horizontal_alignment = HorizontalAlignment.HA_LEFT
    attributes.vertical_alignment = VerticalAlignment.Value(align)
    attributes.size.x_nm = attributes.size.y_nm = GRID
    attributes.visible = message.visible = message.allow_auto_place = True


def _text(box: Box) -> str:
    return f"[{shown(box[:2])} to {shown(box[2:])}]"
