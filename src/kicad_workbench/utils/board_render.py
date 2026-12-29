"""The 3D picture of a board, made by KiCad (raytracing).

What KiCad 11 does with the settings of a picture (measured):

- With zoom 1, the longer side of the box of Edge.Cuts has FILL of the height of the picture. The
  width of the picture has no effect. KiCad limits the zoom to about 0.31 to 13.
- The pivot is the place in the center of the picture, in cm from the center of the box, Y upwards.
  It turns with the board.
- The API has no light when the command gives none.
- With no appearance preset, the picture shows the drawings of the user layers on the board. With
  "follow_plot_settings" it has the layers of the plot settings, as the default of kicad-cli.
- It leaves out the components with DNP, and a component whose 3D model it does not find. It tells
  nothing about the two.
"""

import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_outline import edges
from .board_picture import Region
from .session import KicadError

FILL = 0.966
LARGEST_ZOOM = 13.0
LONGEST = 1400, 1000  # The largest width and height of a picture, in pixels.
SMALLEST = 300
EDGE = 1.05  # The free space around the shown part. KiCad also cuts up to 3 % of the picture.
HIGHEST = 15.0  # The height of the components that a picture at an angle has room for, in mm.
LIGHT = 0.35


@dataclass(frozen=True)
class View:
    """The direction of a picture.

    Args:
        back: The back side of the board is at the top.
        tilt: 0 looks straight at the side, 90 looks at the edge of the board.
        turn: The edge that is near: 0 bottom, 90 left, 180 top, 270 right, for the two sides.
    """

    back: bool = False
    tilt: float = 0
    turn: float = 0


@dataclass(frozen=True)
class Frame:
    """The settings of a picture that shows a region: the size in pixels, and the zoom."""

    width: int
    height: int
    zoom: float


def board_box(board: Any) -> Region:
    """The box of Edge.Cuts: KiCad measures the zoom and the pivot from it.

    Raises:
        InputError: The board has no outline.
    """
    boxes = [box for box in board.get_item_bounding_box(edges(board)) if box]
    if not boxes:
        raise InputError("The board has no outline on Edge.Cuts: KiCad cannot make a 3D picture.")
    left, top = (min(getattr(box.pos, axis) for box in boxes) / 1e6 for axis in "xy")
    right, bottom = (
        max(getattr(box.pos, axis) + getattr(box.size, axis) for box in boxes) / 1e6
        for axis in "xy"
    )
    return Region(left, top, right - left, bottom - top)


def frame_of(region: Region, box: Region, view: View) -> Frame:
    """The size and the zoom of a picture with the full region and its components."""
    turn, tilt = math.radians(view.turn), math.radians(view.tilt)
    sine, cosine = abs(math.sin(turn)), abs(math.cos(turn))
    across = region.width * cosine + region.height * sine
    deep = region.width * sine + region.height * cosine
    room = min(HIGHEST, max(region.width, region.height) / 4)
    high = deep * math.cos(tilt) + 2 * room * math.sin(tilt)
    scale = min(LONGEST[0] / across, LONGEST[1] / high) / EDGE  # Pixels for each mm.
    width, height = (
        max(SMALLEST, min(longest, round(length * scale * EDGE)))
        for longest, length in zip(LONGEST, (across, high), strict=True)
    )
    zoom = scale * max(box.width, box.height) / (FILL * height)
    return Frame(width, height, min(zoom, LARGEST_ZOOM))


def render(board: Any, box: Region, region: Region, view: View, frame: Frame) -> bytes:
    """Let KiCad make the PNG picture, with the center of the region in its center.

    Raises:
        KicadError: KiCad did not make the picture.
    """
    from kipy.board_jobs import RenderSettings
    from kipy.geometry import Vector3D
    from kipy.proto.board import board_jobs_pb2 as jobs

    settings = RenderSettings()
    job = settings.proto
    job.format, job.quality = jobs.RF_PNG, jobs.RQ_USER
    job.anti_alias = job.procedural_textures = True
    job.background_style = jobs.RBS_OPAQUE
    job.appearance_preset = "follow_plot_settings"
    job.side = jobs.RS_BOTTOM if view.back else jobs.RS_TOP
    job.width, job.height, job.zoom = frame.width, frame.height, frame.zoom
    x = (region.left + region.width / 2) - (box.left + box.width / 2)
    y = (region.top + region.height / 2) - (box.top + box.height / 2)
    job.pivot.CopyFrom(Vector3D.from_xyz(x / 10, -y / 10, 0).proto)
    job.rotation.CopyFrom(Vector3D.from_xyz(-view.tilt % 360, 0, view.turn % 360).proto)
    for light in (
        job.light_top_intensity,
        job.light_bottom_intensity,
        job.light_camera_intensity,
        job.light_side_intensity,
    ):
        light.CopyFrom(Vector3D.from_xyz(LIGHT, LIGHT, LIGHT).proto)
    job.light_side_elevation = 60
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "board.png"
        result = board.export_render(str(file), settings)
        if not file.is_file():
            reason = result.message.strip() or "it gives no reason"
            raise KicadError(f"KiCad made no 3D picture: {reason}")
        return file.read_bytes()
