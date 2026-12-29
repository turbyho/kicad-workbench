"""The symbols and the footprints of the libraries, read through KiCad with no window.

A window gives only the items of its own kind, and it can still load its libraries. Thus the tools
always read the files, through a server that opens the project.
"""

import re
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..errors import InputError
from .board_outline import box_of, places_of
from .board_picture import svg_to_png
from .board_reader import number
from .documents import Project
from .kicad_cli import find_kicad_cli
from .schematic_reader import natural_key
from .session import KicadError, open_server

Kind = Literal["symbol", "footprint"]
SUFFIX = {"symbol": ".kicad_sym", "footprint": ".pretty"}
BATCH = 500
LOAD_LIMIT = 60.0
DRAW_LIMIT = 60
_RANGE = re.compile(r"([A-Za-z]*)(\d+)-([A-Za-z]*)(\d+)")
PICTURE_SIDE = 1000  # Pixels.
# The names of the file format for the types of the API that have an other name.
PIN_TYPES = {"tristate": "tri_state", "power_input": "power_in", "power_output": "power_out"}

_SIZE = re.compile(
    r'width="[\d.]+mm" height="[\d.]+mm" viewBox="([-\d.]+) ([-\d.]+) (\S+) ([\d.]+)"'
)


@dataclass(frozen=True)
class Pin:
    """A pin of a symbol. The unit 0 is common to all units. x and y are in mm, Y upwards."""

    number: str
    name: str
    type: str
    unit: int = 0
    x: float = 0
    y: float = 0
    visible: bool = True
    alternates: tuple[str, ...] = ()


@dataclass(frozen=True)
class Symbol:
    """A symbol of a library. A derived symbol has the pins of its parent."""

    lib_id: str
    description: str
    keywords: str
    fields: dict[str, str]
    filters: list[str]
    units: int
    parent: str
    pins: list[Pin]


@dataclass(frozen=True)
class Pad:
    """A pad of a footprint, in mm, Y downwards. The drill is empty for an SMD pad."""

    number: str
    type: str
    shape: str
    x: float
    y: float
    width: float
    height: float
    rotation: float
    drill: str
    layers: tuple[str, ...]


@dataclass(frozen=True)
class LibraryFootprint:
    """A footprint of a library."""

    lib_id: str
    description: str
    keywords: str
    pads: list[Pad]
    models: list[str]
    layers: set[str] = field(default_factory=set)
    courtyard: tuple[float, float, float, float] | None = None


def split_id(lib_id: str) -> tuple[str, str]:
    """The library and the name of an ID "Library:Name"."""
    library, _, name = lib_id.partition(":")
    if not library or not name:
        raise InputError(f"{lib_id!r} is not a library ID. Give Library:Name.")
    return library, name


def library_type(kind: Kind) -> Any:
    """The type of a library in the API."""
    from kipy.proto.common.types.library_types_pb2 import LibraryType

    return LibraryType.LT_SYMBOL if kind == "symbol" else LibraryType.LT_FOOTPRINT


def project_file(project: Project) -> Path:
    """The project file. The library tables of a project need it."""
    file = project.folder / f"{project.name}.kicad_pro"
    if not file.is_file():
        raise InputError(f"The project {project.name} has no project file {file}.")
    return file


@contextmanager
def open_libraries(file: Path, *kinds: Kind) -> Iterator[Any]:
    """Give a KiCad with no window that has the libraries of a project and the global ones."""
    with open_server(file) as kicad:
        load_libraries(kicad, *kinds)
        yield kicad


def load_libraries(kicad: Any, *kinds: Kind) -> None:
    """Load all libraries of the tables."""
    types = [library_type(kind) for kind in kinds]
    kicad.load_all_libraries(types)
    kicad.wait_for_libraries(types, interval_ms=100, timeout_s=LOAD_LIMIT)


def table_rows(kicad: Any, kind: Kind, project_only: bool = False) -> list[Any]:
    """The rows of the library tables, with the full paths."""
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope as Scope

    scope = Scope.LTS_PROJECT if project_only else Scope.LTS_BOTH
    return list(kicad.get_library_table(library_type(kind), scope, substituted=True).rows)


def read_items(kicad: Any, kind: Kind, names: Iterable[str] = ()) -> Iterator[tuple[str, Any]]:
    """The library ID and the content (a message of the API) of each item of the libraries.

    Args:
        kicad: A KiCad from open_libraries.
        kind: "symbol" or "footprint".
        names: The libraries. Empty: all.
    """
    ids = [item.proto for item in kicad.get_library_items(library_type(kind), list(names))]
    yield from _content(kicad, kind, ids)


def read_item(kicad: Any, kind: Kind, lib_id: str) -> Any:
    """The content of one item.

    Raises:
        InputError: The libraries do not have the item.
    """
    from kipy.proto.common.types.base_types_pb2 import LibraryIdentifier

    library, name = split_id(lib_id)
    rows = {row.nickname for row in table_rows(kicad, kind)}
    if library not in rows:
        raise InputError(
            f"The library tables have no {kind} library {library!r}. Find the {kind} with "
            f"search_library."
        )
    known = {item.name for item in kicad.get_library_items(library_type(kind), [library])}
    if name not in known:
        raise InputError(
            f"The library {library} has no {kind} {name!r}. Find the {kind} with search_library."
        )
    wanted = LibraryIdentifier(library_nickname=library, entry_name=name)
    return next(_content(kicad, kind, [wanted]))[1]


def _content(kicad: Any, kind: Kind, ids: list[Any]) -> Iterator[tuple[str, Any]]:
    from kipy.proto.board.board_types_pb2 import Footprint
    from kipy.proto.common.commands.editor_commands_pb2 import GetItemsResponse
    from kipy.proto.common.commands.library_commands_pb2 import GetItemsFromLibrary
    from kipy.proto.schematic.schematic_types_pb2 import SchematicSymbol

    for first in range(0, len(ids), BATCH):
        command = GetItemsFromLibrary(type=library_type(kind))
        command.item_ids.extend(ids[first : first + BATCH])
        # kicad-python has a method for one item only: too slow for all libraries.
        for packed in kicad._client.send(command, GetItemsResponse).items:
            item = SchematicSymbol() if kind == "symbol" else Footprint()
            if not packed.Unpack(item):
                raise KicadError(f"KiCad gave an item of an unknown type: {packed.type_url}")
            yield f"{item.id.library_nickname}:{item.id.entry_name}", item


def orphans(items: Iterable[tuple[str, Any]]) -> dict[str, str]:
    """The derived symbols whose parent is not in their library, with the name of the parent.

    kicad-cli cannot load a library with such a symbol, and KiCad refuses each write to it through
    the API.
    """
    items = list(items)
    names = {name for name, _ in items}
    result = {}
    for lib_id, item in items:
        if item.HasField("extends"):
            library, name = split_id(lib_id)
            if f"{library}:{item.extends.entry_name}" not in names:
                result[name] = item.extends.entry_name
    return result


def _enum(message: Any, name: str) -> str:
    """The name of an enum value of a message, for example EPT_POWER_IN as "power_in"."""
    value = message.DESCRIPTOR.fields_by_name[name].enum_type.values_by_number[
        getattr(message, name)
    ]
    return value.name.partition("_")[2].lower()


def _text(field: Any) -> str:
    return field.text.text


def symbol_of(lib_id: str, item: Any) -> Symbol:
    """A symbol from its message."""
    from kipy.proto.schematic.schematic_types_pb2 import SchematicField, SchematicPin

    fields = {
        "Reference": _text(item.reference_field),
        "Value": _text(item.value_field),
        "Footprint": _text(item.footprint_field),
        "Datasheet": _text(item.datasheet_field),
    }
    pins = []
    for child in item.items:
        if child.HasField("body_style") and child.body_style.style > 1:
            continue  # The same pins in the second style of the body.
        pin, extra = SchematicPin(), SchematicField()
        if child.item.Unpack(pin):
            pins.append(
                Pin(
                    number=pin.number,
                    name=pin.name,
                    type=PIN_TYPES.get(kind := _enum(pin, "electrical_type"), kind),
                    unit=child.unit.unit if child.HasField("unit") else 0,
                    x=pin.position.x_nm / 1e6,
                    y=-pin.position.y_nm / 1e6,
                    visible=pin.visible,
                    alternates=tuple(alternate.name for alternate in pin.alternates),
                )
            )
        elif child.item.Unpack(extra):
            fields.setdefault(extra.name, _text(extra))
    return Symbol(
        lib_id=lib_id,
        description=_text(item.description_field),
        keywords=item.keywords,
        fields=fields,
        filters=list(item.footprint_filters),
        units=item.unit_count or 1,
        parent=item.extends.entry_name if item.HasField("extends") else "",
        pins=pins,
    )


def _box(shapes: list[Any]) -> tuple[float, float, float, float] | None:
    """The box around shapes, or None when there is no shape or a Bezier curve."""
    from kipy.board_types import BoardBezier

    if not shapes or any(isinstance(shape, BoardBezier) for shape in shapes):
        return None
    return box_of([place for shape in shapes for place in places_of(shape)])


def pad_order(pad: Pad) -> tuple[Any, ...]:
    return natural_key(pad.number), pad.x, pad.y


def footprint_of(lib_id: str, item: Any) -> LibraryFootprint:
    """A footprint from its message."""
    from kipy.board_types import BoardShape, to_concrete_board_shape
    from kipy.proto.board import board_types_pb2 as board
    from kipy.util.board_layer import canonical_name

    pads, models, layers, courtyard = [], [], set(), []
    for packed in item.items:
        pad, model, shape = board.Pad(), board.Footprint3DModel(), board.BoardGraphicShape()
        if packed.Unpack(pad):
            copper = pad.pad_stack.copper_layers[0] if pad.pad_stack.copper_layers else None
            hole = pad.pad_stack.drill.diameter
            sizes = [number(value / 1e6) for value in (hole.x_nm, hole.y_nm) if value]
            pads.append(
                Pad(
                    number=pad.number,
                    type=_enum(pad, "type"),
                    shape=_enum(copper, "shape") if copper else "",
                    x=pad.position.x_nm / 1e6,
                    y=pad.position.y_nm / 1e6,
                    width=copper.size.x_nm / 1e6 if copper else 0,
                    height=copper.size.y_nm / 1e6 if copper else 0,
                    rotation=pad.pad_stack.angle.value_degrees,
                    drill=" x ".join(dict.fromkeys(sizes)),
                    layers=tuple(canonical_name(layer) for layer in pad.pad_stack.layers),
                )
            )
        elif packed.Unpack(model):
            models.append(model.filename)
        elif packed.Unpack(shape):
            layer = canonical_name(shape.layer)
            layers.add(layer)
            if layer in ("F.CrtYd", "B.CrtYd"):
                courtyard.append(to_concrete_board_shape(BoardShape(shape)))
    return LibraryFootprint(
        lib_id=lib_id,
        description=item.attributes.description,
        keywords=item.attributes.keywords,
        # KiCad changes the order of the pads when it saves a footprint.
        pads=sorted(pads, key=pad_order),
        models=models,
        layers=layers,
        courtyard=_box(courtyard),
    )


def pad_numbers(number: str) -> list[str]:
    """The pads of the number of a pin. A pin for more than one pad has the number "[1,4-6]"."""
    if not (number.startswith("[") and number.endswith("]")):
        return [number]
    result = []
    for part in number[1:-1].split(","):
        ends = _RANGE.fullmatch(part.strip())
        if ends and ends[1] == ends[3]:
            result += [f"{ends[1]}{index}" for index in range(int(ends[2]), int(ends[4]) + 1)]
        else:
            result.append(part.strip())
    return result


def differences(symbol: Symbol, footprint: LibraryFootprint) -> tuple[list[str], list[str]]:
    """The numbers of the pins with no pad, and the numbers of the pads with no pin."""
    pins = {number for pin in symbol.pins for number in pad_numbers(pin.number)}
    pads = {pad.number for pad in footprint.pads if pad.number}
    return sorted(pins - pads, key=natural_key), sorted(pads - pins, key=natural_key)


def draw_item(kind: Kind, library: Path, name: str, unit: int = 1) -> bytes | None:
    """Draw an item as a PNG image, or None when KiCad gives no picture of it."""
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        if kind == "symbol":
            command = ["sym", "export", "svg", "--symbol", name, "--output", folder]
        else:
            command = ["fp", "export", "svg", "--footprint", name, "--output", folder]
            command += ["--layers", "F.Cu,B.Cu,F.Mask,F.SilkS,F.Fab,F.CrtYd"]
            command += ["--sketch-pads-on-fab-layers", "--sketch-pad-numbers"]
        try:
            subprocess.run(
                [find_kicad_cli(), *command, str(library)],
                capture_output=True,
                timeout=DRAW_LIMIT,
                check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return None
        files = sorted(Path(folder).glob("*.svg"), key=lambda file: natural_key(file.stem))
        if kind == "symbol":
            files = [file for file in files if file.stem.endswith(f"_unit{unit}")] or files
        if not files:
            return None
        svg = files[0].read_text(encoding="utf-8")
    size = _SIZE.search(svg)
    if not size:
        return None
    width, height = float(size[3]), float(size[4])
    scale = PICTURE_SIDE / max(width, height)
    root = f'width="{round(width * scale)}" height="{round(height * scale)}" '
    svg = _SIZE.sub(f'{root}viewBox="{size[1]} {size[2]} {size[3]} {size[4]}"', svg, count=1)
    return svg_to_png(svg, "#ffffff") if kind == "symbol" else svg_to_png(svg)
