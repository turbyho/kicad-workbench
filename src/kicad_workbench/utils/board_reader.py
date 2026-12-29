"""The footprints, the nets and the general data of a board, through the API of KiCad 11.

All lengths are in millimeters. The positions are those of the board editor with its default
settings: the origin is the top left corner of the page, and Y increases downwards.
"""

import json
import math
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .net_names import shown_name
from .schematic_reader import natural_key
from .session import KicadError
from .variants import variants_of

NM = 1_000_000


FRONT, BACK = "front", "back"


@dataclass(frozen=True)
class Footprint:
    """A footprint on the board, with the attributes of the default variant."""

    id: str
    reference: str
    value: str
    name: str
    side: str
    x: float
    y: float
    rotation: float
    mounting: str
    locked: bool
    dnp: bool
    in_bom: bool
    in_position_files: bool
    in_schematic: bool
    sheet: str
    fields: dict[str, str] = field(default_factory=dict)
    variants: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Pad:
    """A pad of a footprint. The drill is empty for an SMD pad."""

    number: str
    net: str
    x: float
    y: float
    size: str
    drill: str
    layers: list[str]


def touches(box: tuple[float, float, float, float], region: Any) -> bool:
    """True when a box (left, top, right, bottom) has a part in the region."""
    left, top, right, bottom = box
    return (
        left <= region.left + region.width
        and right >= region.left
        and top <= region.top + region.height
        and bottom >= region.top
    )


@dataclass(frozen=True)
class Copper:
    """A pad, a track or a via, with its box (left, top, right, bottom) in mm.

    The places are the center, the two ends of a track, or the start, the middle and the end of an arc.
    """

    name: str
    net: str
    layers: list[str]
    places: list[tuple[float, float]]
    size: str
    box: tuple[float, float, float, float]
    locked: bool = False

    def touches(self, region: Any) -> bool:
        return touches(self.box, region)


@dataclass
class BoardNet:
    """The copper of a net. The length is the sum of its tracks, with no vias.

    More than one pad of a footprint can have the same number: they are one name.
    """

    name: str
    net_class: str
    pads: int = 0
    pad_names: set[str] = field(default_factory=set)
    references: set[str] = field(default_factory=set)
    tracks: int = 0
    length: float = 0.0
    widths: set[float] = field(default_factory=set)
    layers: list[str] = field(default_factory=list)
    vias: int = 0
    zone_layers: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StackupLayer:
    """A layer of the stackup. A dielectric layer has no name."""

    name: str
    kind: str
    thickness: float
    material: str
    epsilon_r: float | None


@dataclass(frozen=True)
class BoardInfo:
    """The general data of a board. The statistics are the JSON report of KiCad."""

    statistics: dict[str, Any]
    copper_layers: list[str]
    stackup: list[StackupLayer]
    minimums: dict[str, float]
    custom_rules: str
    nets: int
    tracks: int
    zones: int
    rule_areas: int
    variants: dict[str, str]
    title_block: dict[str, str]


def _mm(nanometers: float) -> float:
    return nanometers / NM


def title_values(block: Any) -> dict[str, str]:
    """The values of a title block of kicad-python by their names, for example "comment 1"."""
    values = {name: getattr(block, name) for name in ("title", "revision", "date", "company")}
    return values | {f"comment {number}": text for number, text in block.comments.items()}


def number(value: float) -> str:
    """A number for an answer: up to four decimals, with no zeros at the end."""
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _attributes(attributes: Any) -> list[str]:
    """The marks that a footprint has in a variant."""
    marks = {
        "DNP": attributes.do_not_populate,
        "not in BOM": attributes.exclude_from_bill_of_materials,
        "not in position files": attributes.exclude_from_position_files,
    }
    return [mark for mark, is_set in marks.items() if is_set]


def _footprint(item: Any) -> Footprint:
    from kipy.board_types import Field
    from kipy.proto.board.board_types_pb2 import BoardLayer, FootprintMountingStyle

    styles = {
        FootprintMountingStyle.FMS_SMD: "SMD",
        FootprintMountingStyle.FMS_THROUGH_HOLE: "THT",
    }
    own = ("Reference", "Value")
    fields = {f.name: f.text.value for f in item.texts_and_fields if isinstance(f, Field)}
    return Footprint(
        id=item.id.value,
        reference=item.reference_field.text.value,
        value=item.value_field.text.value,
        name=str(item.definition.id),
        side=BACK if item.layer == BoardLayer.BL_B_Cu else FRONT,
        x=_mm(item.position.x),
        y=_mm(item.position.y),
        rotation=item.orientation.degrees,
        mounting=styles.get(item.attributes.mounting_style, "unspecified"),
        locked=item.locked,
        dnp=item.attributes.do_not_populate,
        in_bom=not item.attributes.exclude_from_bill_of_materials,
        in_position_files=not item.attributes.exclude_from_position_files,
        in_schematic=not item.attributes.not_in_schematic,
        sheet=item.symbol_sheet_name,
        fields={name: text for name, text in fields.items() if name not in own},
        variants={
            record.name: _attributes(record.proto)
            + [f"{name}: {text}" for name, text in sorted(record.proto.fields.items())]
            for record in item.variants
        },
    )


def read_footprints(board: Any) -> list[Footprint]:
    """All footprints of a board of kicad-python, by their references."""
    footprints = [_footprint(item) for item in board.get_footprints()]
    return sorted(footprints, key=lambda item: natural_key(item.reference))


def _layer_names(board: Any) -> dict[Any, str]:
    return {layer: board.get_layer_name(layer) for layer in board.get_enabled_layers()}


def _pad(item: Any, names: dict[Any, str]) -> Pad:
    size, drill = item.padstack.copper_layers[0].size, item.padstack.drill.diameter
    hole = [number(_mm(value)) for value in (drill.x, drill.y) if value]
    return Pad(
        number=item.number,
        net=shown_name(item.net.name),
        x=_mm(item.position.x),
        y=_mm(item.position.y),
        size=f"{number(_mm(size.x))} x {number(_mm(size.y))}",
        drill=" x ".join(dict.fromkeys(hole)),
        layers=[names[layer] for layer in item.padstack.layers if layer in names],
    )


def read_pads(board: Any, footprint: Footprint) -> list[Pad]:
    """The pads of one footprint, by their numbers."""
    names = _layer_names(board)
    pads = [_pad(item, names) for item in board.get_pads() if _parent(item) == footprint.id]
    return sorted(pads, key=lambda pad: natural_key(pad.number))


def _parent(item: Any) -> str:
    return item.parent.value if item.parent else ""


def read_net_classes(board: Any, nets: list[Any]) -> dict[str, str]:
    """The net class of each net. A net with more than one class has all their names."""
    classes = board.get_netclass_for_nets(nets) if nets else {}
    names = {}
    for net in nets:
        found = classes.get(net.name)
        parts = list(found.proto.constituents) or [found.name] if found else []
        names[net.name] = ", ".join(parts)
    return names


def read_nets(board: Any) -> list[BoardNet]:
    """All nets of a board with their pads and their copper, by their names."""
    from kipy.proto.board.board_types_pb2 import ZoneType

    names = _layer_names(board)
    items = [net for net in board.get_nets() if net.name]
    classes = read_net_classes(board, items)
    nets = {item.name: BoardNet(shown_name(item.name), classes[item.name]) for item in items}
    track_layers, zone_layers = defaultdict(set), defaultdict(set)
    references = {f.id.value: f.reference_field.text.value for f in board.get_footprints()}
    for pad in board.get_pads():
        if net := nets.get(pad.net.name):
            net.pads += 1
            reference = references.get(_parent(pad), "")
            net.references.add(reference)
            net.pad_names.add(f"{reference}.{pad.number}")
    for track in board.get_tracks():
        if net := nets.get(track.net.name):
            net.tracks += 1
            net.length += _mm(track.length())
            net.widths.add(_mm(track.width))
            track_layers[track.net.name].add(track.layer)
    for via in board.get_vias():
        if net := nets.get(via.net.name):
            net.vias += 1
    for zone in board.get_zones():
        if zone.type == ZoneType.ZT_COPPER and zone.net and (net := nets.get(zone.net.name)):
            zone_layers[zone.net.name] |= set(zone.layers)
    for key, net in nets.items():
        net.layers = [name for layer, name in names.items() if layer in track_layers[key]]
        net.zone_layers = [name for layer, name in names.items() if layer in zone_layers[key]]
    return sorted(nets.values(), key=lambda net: natural_key(net.name))


def read_copper(board: Any) -> list[Copper]:
    """The pads, the tracks and the vias of a board, by their nets."""
    names = _layer_names(board)
    references = {f.id.value: f.reference_field.text.value for f in board.get_footprints()}
    pads, tracks, vias = board.get_pads(), board.get_tracks(), board.get_vias()
    found = []
    for item, box in zip(pads, _pad_boxes(board, pads), strict=True):
        pad = _pad(item, names)
        layers = _copper_names(item.padstack.layers, names)
        if not layers and not pad.drill:
            continue  # An opening of the solder paste or the solder mask, with no copper.
        size = f"{pad.size}, drill {pad.drill}" if pad.drill else pad.size
        found.append(
            Copper(
                name=f"{references.get(_parent(item), '')}.{pad.number}",
                net=pad.net,
                layers=layers,
                places=[(pad.x, pad.y)],
                size=size,
                box=tuple(map(_mm, box)),
            )
        )
    for item in (*tracks, *vias):
        is_track = hasattr(item, "start")
        ends = (item.start, item.end) if is_track else (item.position,)
        if hasattr(item, "mid"):  # An arc.
            ends = item.start, item.mid, item.end
        places = [(_mm(end.x), _mm(end.y)) for end in ends]
        width = _mm(item.width if is_track else item.diameter)
        size = number(width) if is_track else f"{number(width)}, drill "
        found.append(
            Copper(
                name="Track" if is_track else "Via",
                net=shown_name(item.net.name),
                layers=_copper_names([item.layer] if is_track else item.padstack.layers, names),
                places=places,
                size=size if is_track else size + number(_mm(item.drill_diameter)),
                box=(
                    min(x for x, _ in places) - width / 2,
                    min(y for _, y in places) - width / 2,
                    max(x for x, _ in places) + width / 2,
                    max(y for _, y in places) + width / 2,
                ),
                locked=item.locked,
            )
        )
    return sorted(found, key=lambda item: (natural_key(item.net), natural_key(item.name)))


def _pad_boxes(board: Any, pads: list[Any]) -> list[tuple[float, float, float, float]]:
    """The boxes of pads in nanometers: left, top, right, bottom.

    KiCad finds a pad by its ID. Some boards have more pads with the same ID (copies in a footprint
    of an older KiCad), and KiCad then gives the box of one of them for all. The box of such a pad
    comes from its size.
    """
    if not pads:
        return []
    ids = Counter(pad.id.value for pad in pads)
    return [
        _box_from_size(pad)
        if ids[pad.id.value] > 1
        else (box.pos.x, box.pos.y, box.pos.x + box.size.x, box.pos.y + box.size.y)
        for pad, box in zip(pads, board.get_item_bounding_box(pads), strict=True)
    ]


def _box_from_size(pad: Any) -> tuple[float, float, float, float]:
    angle = math.radians(pad.padstack.angle.degrees)
    cos, sin = math.cos(angle), math.sin(angle)
    boxes = []
    for layer in pad.padstack.copper_layers:
        width = abs(layer.size.x * cos) + abs(layer.size.y * sin)
        height = abs(layer.size.x * sin) + abs(layer.size.y * cos)
        x = pad.position.x + layer.offset.x * cos + layer.offset.y * sin
        y = pad.position.y - layer.offset.x * sin + layer.offset.y * cos
        boxes.append((x - width / 2, y - height / 2, x + width / 2, y + height / 2))
    lefts, tops, rights, bottoms = zip(*boxes, strict=True)
    return min(lefts), min(tops), max(rights), max(bottoms)


def _copper_names(layers: Any, names: dict[Any, str]) -> list[str]:
    """The names of the copper layers that the board has. A padstack can name more layers."""
    from kipy.util.board_layer import is_copper_layer

    return [names[layer] for layer in layers if layer in names and is_copper_layer(layer)]


def _statistics(board: Any) -> dict[str, Any]:
    from kipy.proto.board.board_jobs_pb2 import StatsOutputFormat

    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "statistics.json"
        result = board.export_stats(str(file), format=StatsOutputFormat.SOF_JSON)
        if not file.is_file():
            raise KicadError(f"KiCad made no statistics: {result.message or 'it gives no reason'}")
        return json.loads(file.read_text(encoding="utf-8"))


def _stackup(board: Any, names: dict[Any, str]) -> list[StackupLayer]:
    from kipy.proto.board.board_pb2 import BoardStackupLayerType

    kinds = {
        BoardStackupLayerType.BSLT_COPPER: "copper",
        BoardStackupLayerType.BSLT_DIELECTRIC: "dielectric",
        BoardStackupLayerType.BSLT_SOLDERMASK: "solder mask",
    }
    layers = []
    for item in board.get_stackup().layers:
        if item.type not in kinds or not item.enabled:
            continue
        parts = item.dielectric.layers if item.dielectric else []
        mask = item.soldermask
        layers.append(
            StackupLayer(
                name=names.get(item.layer, ""),
                kind=kinds[item.type],
                thickness=_mm(item.thickness),
                material=", ".join(part.material_name for part in parts if part.material_name)
                or item.material_name,
                epsilon_r=parts[0].epsilon_r if len(parts) == 1 else mask and mask.epsilon_r,
            )
        )
    return layers


def read_info(board: Any) -> BoardInfo:
    """The general data of a board.

    Raises:
        KicadError: KiCad made no statistics.
    """
    from kipy.proto.board.board_commands_pb2 import CustomRulesStatus
    from kipy.proto.board.board_types_pb2 import ZoneType

    names = _layer_names(board)
    stackup = _stackup(board, names)
    rules = board.get_design_rules()
    limits = rules.rules.constraints.proto
    minimums = {
        "clearance": limits.min_clearance,
        "track width": limits.min_track_width,
        "via diameter": limits.min_via_size,
        "via annular width": limits.min_via_annular_width,
        "through hole": limits.min_through_drill,
        "hole to hole": limits.hole_to_hole_min,
        "copper to hole": limits.hole_clearance,
        "copper to edge": limits.copper_edge_clearance,
    }
    kinds = defaultdict(int)
    for zone in board.get_zones():
        kinds[zone.type] += 1
    return BoardInfo(
        statistics=_statistics(board),
        copper_layers=[layer.name for layer in stackup if layer.kind == "copper"],
        stackup=stackup,
        minimums={name: _mm(value.value_nm) for name, value in minimums.items()},
        custom_rules=CustomRulesStatus.Name(rules.custom_rules_status),
        nets=sum(bool(net.name) for net in board.get_nets()),
        tracks=len(board.get_tracks()),
        zones=kinds[ZoneType.ZT_COPPER],
        rule_areas=kinds[ZoneType.ZT_RULE_AREA],
        variants=variants_of(board),
        title_block=title_values(board.get_title_block_info()),
    )
