"""The picture of a board: KiCad plots the layers as SVG, resvg draws a part of it as PNG.

The SVG has the coordinates of the board in mm. Thus the ratsnest goes into it with the
positions of the pads.
"""

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_reader import FRONT
from .ratsnest import Ratsnest
from .session import KicadError

LONG_SIDE = 1500  # Pixels. A model reads this size with no reduction, or with a small one.
MARGIN = 2.0  # mm
BACKGROUND = "#001023"  # The background of the board editor.
MAX_ASPECT = 8

_ROOT = re.compile(r'width="[^"]*" height="[^"]*" viewBox="[^"]*"')


@dataclass(frozen=True)
class Region:
    """A rectangle of the board in mm, from its top left corner."""

    left: float
    top: float
    width: float
    height: float


def default_layers(board: Any, side: str) -> list[str]:
    """The names of the layers that show the placement of a side. The user can rename a layer."""
    from kipy.board_types import BoardLayer as Layer

    if side == FRONT:
        layers = [Layer.BL_F_Cu, Layer.BL_F_SilkS, Layer.BL_F_CrtYd, Layer.BL_Edge_Cuts]
    else:
        layers = [Layer.BL_B_Cu, Layer.BL_B_SilkS, Layer.BL_B_CrtYd, Layer.BL_Edge_Cuts]
    enabled = board.get_enabled_layers()
    return [board.get_layer_name(layer) for layer in layers if layer in enabled]


def full_region(board: Any) -> Region:
    """The rectangle of the outline and of all footprints."""
    from kipy.board_types import BoardLayer

    items = [s for s in board.get_shapes() if s.layer == BoardLayer.BL_Edge_Cuts]
    items += board.get_footprints()
    boxes = [box for box in board.get_item_bounding_box(items) if box] if items else []
    if not boxes:
        raise InputError("The board has no outline and no footprints: there is nothing to show.")
    left, top = (min(getattr(box.pos, axis) for box in boxes) / 1e6 - MARGIN for axis in "xy")
    right, bottom = (
        max(getattr(box.pos, axis) + getattr(box.size, axis) for box in boxes) / 1e6 + MARGIN
        for axis in "xy"
    )
    return Region(left, top, right - left, bottom - top)


def draw_board(board: Any, layers: list[str], region: Region, ratsnest: Ratsnest | None) -> bytes:
    """Draw a part of a board as a PNG image, seen from the front.

    Args:
        board: The board of kicad-python.
        layers: The names of the layers, the last one on top.
        region: The part of the board.
        ratsnest: The missing connections to draw as thin lines, or None.

    Raises:
        InputError: The board does not have a layer, or the region has no usable size.
        KicadError: KiCad did not plot the board.
    """
    svg = _plot(board, _layer_ids(board, layers))
    scale = LONG_SIDE / max(region.width, region.height, 0.001)
    width, height = round(region.width * scale), round(region.height * scale)
    if min(width, height) < LONG_SIDE / MAX_ASPECT:
        raise InputError("The region must have a width and a height, not only a thin line.")
    root = (
        f'width="{width}" height="{height}" '
        f'viewBox="{region.left} {region.top} {region.width} {region.height}"'
    )
    svg, count = _ROOT.subn(root, svg, count=1)
    if not count:
        raise KicadError("The SVG file of KiCad has no size.")
    if ratsnest:
        svg = svg.replace("</svg>", f"{_lines(ratsnest, 1.5 / scale)}</svg>")
    return _png(svg)


def _layer_ids(board: Any, names: list[str]) -> list[Any]:
    known = {board.get_layer_name(layer): layer for layer in board.get_enabled_layers()}
    if missing := [name for name in names if name not in known]:
        raise InputError(
            f"The board has no layer {', '.join(missing)}. Its layers: {', '.join(known)}"
        )
    return [known[name] for name in names]


def _plot(board: Any, layers: list[Any]) -> str:
    from kipy.board_jobs import PlotSettings
    from kipy.proto.board.board_jobs_pb2 import BoardJobPaginationMode, PlotDrillMarks

    settings = PlotSettings()
    settings.proto.layers.extend(layers)
    settings.proto.scale = 1  # With no value, KiCad selects a scale that fits a page.
    settings.proto.plot_reference_designators = True
    settings.proto.drill_marks = PlotDrillMarks.PDM_FULL
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "board.svg"
        result = board.export_svg(
            str(file),
            settings,
            fit_page_to_board=True,
            page_mode=BoardJobPaginationMode.BJPM_ALL_LAYERS_ONE_PAGE,
        )
        if not result.succeeded or not file.is_file():
            raise KicadError(f"KiCad did not plot the board: {result.message.strip()}")
        return file.read_text(encoding="utf-8")


def _lines(ratsnest: Ratsnest, width: float) -> str:
    lines = [
        '<line x1="{:.4f}" y1="{:.4f}" x2="{:.4f}" y2="{:.4f}"/>'.format(*c.start, *c.end)
        for c in ratsnest.connections
        if c.start and c.end
    ]
    return (
        f'<g stroke="#ffffff" stroke-width="{width:.4f}" stroke-opacity="0.7">{"".join(lines)}</g>'
    )


def _png(svg: str) -> bytes:
    import resvg_py

    try:
        # KiCad plots each text as lines, thus resvg needs no font.
        return bytes(
            resvg_py.svg_to_bytes(
                svg_string=svg, background=BACKGROUND, skip_system_fonts=True, dpi=96.0
            )
        )
    except ValueError as error:
        raise KicadError(f"resvg cannot draw the SVG file of KiCad: {error}") from error
