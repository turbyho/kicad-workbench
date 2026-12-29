"""The 3D model of a component: its place on the pads and in the holes of the footprint.

KiCad gives the mesh of one component on the board (STL). The section of the mesh a little above
the face of the board shows the contacts, and the section below the face shows the legs. Thus the
check uses the model as KiCad places it.
"""

import math
import re
import struct
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_shape import read_shape
from .documents import Project
from .session import KicadError

NM = 1_000_000
Point = tuple[float, float]
Box = tuple[float, float, float, float]
Triangle = tuple[float, ...]

STANDOFF = 0.05  # KiCad puts the zero height of each model this far above the pads, in mm.
CONTACT = 0.02  # The height of the section with the contacts, above the zero height of the model.
LEG = 0.4  # The depth of the section with the legs. The short pegs of connectors reach it.
SMALLEST_HOLE = 0.45  # A smaller hole is a thermal via, not a hole for a leg.
STARTS = 4  # The number of the contacts that the search puts on each pad.
SAME_PLACE = 0.01  # Pads with a smaller distance are one place, in mm.
SAME_MISS = 0.05  # Two turns with a smaller difference of "miss" agree equally, in mm.


@dataclass(frozen=True)
class Placing:
    """The place of a model on its footprint, as in the footprint properties of KiCad: mm and
    degrees, Y upwards."""

    offset: tuple[float, float, float] = (0, 0, 0)
    rotation: tuple[float, float, float] = (0, 0, 0)


@dataclass(frozen=True)
class Land:
    """A pad or a hole of a footprint, relative to the footprint with no rotation, Y downwards."""

    center: Point
    box: Box


@dataclass(frozen=True)
class Lands:
    """The pads on the side of the footprint, and the holes for legs."""

    pads: list[Land]
    holes: list[Land]
    zero: float  # The zero height of a model on this side, in the coordinates of the mesh.


@dataclass(frozen=True)
class Body:
    """What the mesh of a component has near the board, in the coordinates of "Land"."""

    contacts: list[Box]
    legs: list[Box]
    box: Box
    bottom: float  # The lowest and the highest place, above the zero height of the model.
    top: float


@dataclass(frozen=True)
class Fit:
    """How a model agrees with its footprint."""

    pads: int
    pads_with_contact: int
    legs: int
    legs_in_holes: int
    compared: int  # The holes with a leg, or the pads with a contact of their own.
    miss: float  # The mean distance of the legs from the centers of their holes, in mm. With no
    # leg: of the contacts from the centers of their pads.

    @property
    def score(self) -> tuple[int, int]:
        return self.legs_in_holes, self.pads_with_contact

    @property
    def good(self) -> bool:
        """All legs are in holes and all pads have a contact. With no leg and no pad, there is
        nothing that agrees."""
        complete = self.legs_in_holes == self.legs and self.pads_with_contact == self.pads
        return complete and bool(self.legs or self.pads)


def model_path(project: Project, model: str) -> str:
    """The path of a model file as KiCad saves it.

    A file in the project folder gets a path that starts with ${KIPRJMOD}: the project can move to
    an other place. A path that starts with a variable does not change.

    Raises:
        InputError: The file is not a STEP file, it does not exist, or it is not in the project.
    """
    if not re.search(r"\.(step|stp|stpz)$", model, re.IGNORECASE):
        raise InputError(f"The 3D model must be a STEP file (.step, .stp, .stpz): {model}")
    if model.startswith("${"):
        return model
    file = (project.folder / Path(model).expanduser()).resolve()
    if not file.is_file():
        raise InputError(f"The 3D model does not exist: {file}")
    if not file.is_relative_to(project.folder.resolve()):
        raise InputError(
            f"The 3D model is not in the project folder: {file}. Copy it into the project (for "
            "example into the folder 3dmodels), thus the project has it on each computer."
        )
    return "${KIPRJMOD}/" + file.relative_to(project.folder.resolve()).as_posix()


def set_model(footprint: Any, path: str, placing: Placing) -> None:
    """Give a footprint of kicad-python one 3D model in place of all its models."""
    from kipy.board_types import Footprint3DModel
    from kipy.geometry import Vector3D

    model = Footprint3DModel()
    model.filename, model.visible, model.opacity = path, True, 1.0
    model.scale = Vector3D.from_xyz(1, 1, 1)
    model.offset = Vector3D.from_xyz(*placing.offset)
    model.rotation = Vector3D.from_xyz(*placing.rotation)
    definition = footprint.definition
    definition.items = [
        item for item in definition.items if not isinstance(item, Footprint3DModel)
    ] + [model]


@dataclass(frozen=True)
class Found:
    """The place that the search found."""

    placing: Placing
    known: bool  # False: the model has no legs and no separate contacts that give its place.
    others: int  # The other turns that agree as well (a symmetrical part).


def find_place(board: Any, footprint: Any, place: Callable[[Placing], None]) -> Found:
    """Find the place of a new model on its footprint: a turn by 90 degrees and an offset.

    "place" puts the model on the board. The legs go into the holes, and the contacts go to the
    pads. A model with no leg moves up or down to the face of the board. When a model does not
    agree, the search also tilts it: many CAD programs have the Y axis upwards.
    """
    lands = read_lands(board, footprint)
    results = []
    for tilt in (0, -90, 90):
        place(Placing(rotation=(tilt, 0, 0)))
        body = read_body(board, footprint, lands.zero)
        drop = 0.0
        if not lands.holes and abs(body.bottom) > CONTACT / 2:
            drop = -body.bottom
            place(Placing((0, 0, drop), (tilt, 0, 0)))
            body = read_body(board, footprint, lands.zero)
        fit, found = _find_turn(body, lands, footprint, drop, tilt)
        if fit.good:
            return found
        results.append((fit.score, found))
    return max(results, key=lambda item: item[0])[1]


def _find_turn(
    body: Body, lands: Lands, footprint: Any, drop: float, tilt: int
) -> tuple[Fit, Found]:
    results = []
    for turn in (0, 90, 180, 270):
        move = _best_move(_turned(body.contacts, turn), _turned(body.legs, turn), lands)
        results.append((_score(body, turn, move, lands), turn, move))
    fit, turn, move = max(
        results,
        key=lambda item: (item[0].score, item[0].compared, -round(item[0].miss, 2), -item[1]),
    )
    if fit.compared < 2:
        turn, move = 0, (0, 0)
        fit = _score(body, turn, move, lands)
    same = [
        item
        for item in results
        if (item[0].score, item[0].compared) == (fit.score, fit.compared)
        and item[0].miss < fit.miss + SAME_MISS
    ]
    known = fit.compared >= 2
    placing = _placing(footprint, turn, move, drop, tilt)
    return fit, Found(placing, known, len(same) - 1 if known else 0)


def check_fit(board: Any, footprint: Any) -> tuple[Fit, Body]:
    """Compare the model of a footprint with its pads and its holes."""
    lands = read_lands(board, footprint)
    body = read_body(board, footprint, lands.zero)
    return _score(body, 0, (0, 0), lands), body


def _score(body: Body, turn: int, move: Point, lands: Lands) -> Fit:
    contacts = [_moved(box, move) for box in _turned(body.contacts, turn)]
    legs = [_moved(box, move) for box in _turned(body.legs, turn)]
    in_holes = [leg for leg in legs if any(_in(_center(leg), hole.box) for hole in lands.holes)]
    on_pads = _pairs(contacts, lands.pads)
    pairs = _pairs(in_holes, lands.holes) or on_pads
    return Fit(
        pads=len(lands.pads),
        pads_with_contact=sum(any(_overlap(c, pad.box) for c in contacts) for pad in lands.pads),
        legs=len(legs),
        legs_in_holes=len(in_holes),
        compared=len(pairs),
        miss=sum(math.dist(*pair) for pair in pairs) / len(pairs) if pairs else 0,
    )


def _best_move(contacts: list[Box], legs: list[Box], lands: Lands) -> Point:
    """The move that puts legs into the most holes, or contacts on the most pads, near the
    centers."""
    parts, targets = (legs, lands.holes) if legs and lands.holes else (contacts, lands.pads)
    if not (parts and targets):
        return 0, 0
    middle = _center(_hull([target.box for target in targets]))
    starts = [(_center(_hull(parts)), middle)]
    for part in parts[:: max(1, len(parts) // STARTS)][:STARTS]:
        starts += [(_center(part), target.center) for target in targets]
    best: tuple[tuple[int, float], Point] = (0, 0), (0, 0)
    for start, target in starts:
        move = target[0] - start[0], target[1] - start[1]
        for _ in range(3):  # The next passes use the mean of all pairs.
            pairs = _pairs([_moved(part, move) for part in parts], targets)
            if not pairs:
                break
            key = len(pairs), -round(sum(math.dist(*pair) for pair in pairs), 3)
            if key > best[0]:
                best = key, move
            move = (
                move[0] + sum(b[0] - a[0] for a, b in pairs) / len(pairs),
                move[1] + sum(b[1] - a[1] for a, b in pairs) / len(pairs),
            )
    return best[1]


def _pairs(parts: list[Box], targets: list[Land]) -> list[tuple[Point, Point]]:
    """For each pad or hole with parts of the model: the center of these parts, and its center.

    A contact can have more than one part, for example the text on a model from a CAD library. A
    part on more than one pad is the flat body of the component: it does not give a place.
    """
    result = []
    on_targets = [[t for t in targets if _overlap(part, t.box)] for part in parts]
    for target in targets:
        touching = [p for p, on in zip(parts, on_targets, strict=True) if on == [target]]
        if touching:
            result.append((_center(_hull(touching)), target.center))
    return result


def _placing(footprint: Any, turn: int, move: Point, drop: float, tilt: int) -> Placing:
    """The offset and the rotation of KiCad for a turn and a move of "Land" coordinates."""
    # KiCad turns a model clockwise, and it mirrors the Y axis of a model on the back.
    y = move[1] if _on_back(footprint) else -move[1]
    angle = turn if _on_back(footprint) else -turn % 360
    return Placing((round(move[0], 3), round(y, 3), round(drop, 3)), (tilt, 0, angle))


def read_lands(board: Any, footprint: Any) -> Lands:
    """The pads with copper on the side of a footprint, and its holes for legs."""
    layer = footprint.layer
    items = [
        pad for pad in board.get_pads() if pad.parent and pad.parent.value == footprint.id.value
    ]
    shapes = board.get_pad_shapes_as_polygons(items, layer) if items else []
    local = _local(footprint)
    pads, holes = [], []
    for item, shape in zip(items, shapes, strict=True):
        drill = item.padstack.drill.diameter
        if drill.x:
            if max(drill.x, drill.y) / NM >= SMALLEST_HOLE:
                center = local(item.position.x / NM, item.position.y / NM)
                half = max(drill.x, drill.y) / NM / 2
                holes.append(Land(center, _around(center, half)))
        elif shape is not None and layer in item.padstack.layers:
            points = [
                local(node.point.x / NM, node.point.y / NM)
                for node in shape.outline.nodes
                if node.has_point
            ]
            box = _box(points)
            # Two pads can have the same place, for example A1 and B12 of a USB connector.
            if not any(math.dist(_center(box), pad.center) < SAME_PLACE for pad in pads):
                pads.append(Land(_center(box), box))
    bottom, top = _faces(board)
    return Lands(pads, holes, bottom - STANDOFF if _on_back(footprint) else top + STANDOFF)


def read_body(board: Any, footprint: Any, zero: float) -> Body:
    """The contacts, the legs and the size of a component from the mesh that KiCad makes.

    Raises:
        KicadError: KiCad does not find the file of the model.
    """
    from kipy.proto.board import board_jobs_pb2 as jobs

    reference = footprint.reference_field.text.value
    # With no model, the export of a mesh does not end. The export of a STEP file ends at once.
    if not _export(board, jobs.B3D_STEP, reference):
        raise KicadError(f"KiCad cannot read the 3D model of {reference}, or it does not find it.")
    mesh = read_mesh(_export(board, jobs.B3D_STL, reference))
    if not mesh:
        raise KicadError(f"The 3D model of {reference} has no body.")
    back = _on_back(footprint)
    local = _local(footprint)
    points = [
        (*local(t[i], -t[i + 1]), zero - t[i + 2] if back else t[i + 2] - zero)
        for t in mesh
        for i in (0, 3, 6)
    ]
    triangles = [points[i : i + 3] for i in range(0, len(points), 3)]
    heights = [point[2] for point in points]
    return Body(
        contacts=section(triangles, CONTACT),
        legs=section(triangles, -LEG),
        box=_box([(point[0], point[1]) for point in points]),
        bottom=min(heights),
        top=max(heights),
    )


def _faces(board: Any) -> tuple[float, float]:
    """The heights of the pads on the back and on the front, in the coordinates of the mesh."""
    from kipy.proto.board import board_jobs_pb2 as jobs

    heights = [
        t[i] for t in read_mesh(_export(board, jobs.B3D_STL, "", pads=True)) for i in (2, 5, 8)
    ]
    if not heights:
        raise KicadError("KiCad gave no pads for the height of the board.")
    return min(heights), max(heights)


def _export(board: Any, form: Any, reference: str, pads: bool = False) -> bytes:
    """A 3D file with one component or with all pads. Empty: KiCad made no file."""
    from kipy.board_jobs import Export3DSettings

    settings = Export3DSettings()
    job = settings.proto
    job.format = form
    job.has_user_origin = True
    job.include_unspecified = job.include_dnp = job.substitute_models = True
    job.component_filter = reference
    job.export_components, job.export_pads = not pads, pads
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "part"
        board.export_3d(str(file), settings)
        return file.read_bytes() if file.is_file() else b""


def read_mesh(data: bytes) -> list[Triangle]:
    """The triangles of an STL file (text or binary): nine coordinates for each one."""
    if data.startswith(b"solid") and b"facet" in data[:1000]:
        values = [
            float(value)
            for line in data.splitlines()
            if line.lstrip().startswith(b"vertex")
            for value in line.split()[1:4]
        ]
        return [tuple(values[i : i + 9]) for i in range(0, len(values), 9)]
    if len(data) < 84:
        return []
    count = struct.unpack_from("<I", data, 80)[0]
    return [struct.unpack_from("<9f", data, 96 + 50 * i) for i in range(count)]


def section(triangles: list[Any], height: float) -> list[Box]:
    """The boxes of the separate parts that a mesh has at a height."""
    lines = []
    for triangle in triangles:
        ends = []
        for i in range(3):
            a, b = triangle[i], triangle[(i + 1) % 3]
            if (a[2] < height) != (b[2] < height):
                part = (height - a[2]) / (b[2] - a[2])
                ends.append(
                    (round(a[0] + part * (b[0] - a[0]), 3), round(a[1] + part * (b[1] - a[1]), 3))
                )
        if len(ends) == 2:
            lines.append(ends)
    parent: dict[Point, Point] = {}

    def root(point: Point) -> Point:
        while parent.setdefault(point, point) != point:
            parent[point] = parent[parent[point]]
            point = parent[point]
        return point

    for start, end in lines:
        parent[root(start)] = root(end)
    parts = defaultdict(list)
    for start, end in lines:
        parts[root(start)] += [start, end]
    return sorted(_box(points) for points in parts.values())


def _on_back(footprint: Any) -> bool:
    from kipy.proto.board.board_types_pb2 import BoardLayer

    return footprint.layer == BoardLayer.BL_B_Cu


def _local(footprint: Any) -> Callable[[float, float], Point]:
    """The function from a place on the board to the place relative to the footprint."""
    x0, y0 = footprint.position.x / NM, footprint.position.y / NM
    angle = math.radians(footprint.orientation.degrees)
    sin, cos = math.sin(angle), math.cos(angle)

    def local(x: float, y: float) -> Point:
        x, y = x - x0, y - y0
        return x * cos - y * sin, x * sin + y * cos

    return local


def _turned(boxes: list[Box], turn: int) -> list[Box]:
    """Turn boxes counterclockwise around the footprint by a multiple of 90 degrees."""
    for _ in range(turn // 90):  # Y increases downwards.
        boxes = [(top, -right, bottom, -left) for left, top, right, bottom in boxes]
    return boxes


def _box(points: list[Point]) -> Box:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _hull(boxes: list[Box]) -> Box:
    return _box([(box[i], box[i + 1]) for box in boxes for i in (0, 2)])


def _around(center: Point, half: float) -> Box:
    return center[0] - half, center[1] - half, center[0] + half, center[1] + half


def _center(box: Box) -> Point:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _moved(box: Box, move: Point) -> Box:
    return box[0] + move[0], box[1] + move[1], box[2] + move[0], box[3] + move[1]


def _in(point: Point, box: Box) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def draw_component(board: Any, footprint: Any, body: Body) -> list[bytes]:
    """The pictures of a component on the board: from its side of the board, and at an angle."""
    from kipy.board_jobs import RenderSettings
    from kipy.geometry import Vector3D
    from kipy.proto.board import board_jobs_pb2 as jobs

    shape = read_shape(board).outline.box()
    center = shape.left + shape.width / 2, shape.top + shape.height / 2
    x, y = footprint.position.x / NM, footprint.position.y / NM
    size = max(body.box[2] - body.box[0], body.box[3] - body.box[1], body.top)
    pictures = []
    for turn in ((0, 0, 0), (315, 0, 45)):
        settings = RenderSettings()
        job = settings.proto
        job.format, job.quality = jobs.RF_PNG, jobs.RQ_BASIC
        job.background_style = jobs.RBS_OPAQUE
        job.side = jobs.RS_BOTTOM if _on_back(footprint) else jobs.RS_TOP
        job.width, job.height = 800, 600
        job.zoom = max(1.0, max(shape.width, shape.height) / size / 2)
        job.pivot.CopyFrom(Vector3D.from_xyz((x - center[0]) / 10, (center[1] - y) / 10, 0).proto)
        job.rotation.CopyFrom(Vector3D.from_xyz(*turn).proto)
        # The API has no light when the command gives none.
        for light in (
            job.light_top_intensity,
            job.light_bottom_intensity,
            job.light_camera_intensity,
            job.light_side_intensity,
        ):
            light.CopyFrom(Vector3D.from_xyz(0.35, 0.35, 0.35).proto)
        job.light_side_elevation = 60
        with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
            file = Path(folder) / "part.png"
            board.export_render(str(file), settings)
            if file.is_file():
                pictures.append(file.read_bytes())
    return pictures
