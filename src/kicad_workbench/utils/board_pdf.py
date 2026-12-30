"""The PDF files of a board, made by KiCad: the assembly drawings and the layers.

KiCad makes them from a copy of the board with a new fill of the zones, as the files for the
fabrication. An assembly drawing has the fabrication layer of one side: the bodies, the references
and the pads of the components. A footprint can have no reference there, thus the copy gets it.
KiCad puts a drawing into the middle of its page. The scale keeps it away from the title block.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .board_edit import commit
from .documents import Project
from .drawing_sheet import Box, read_drawing_sheet, view_of
from .exports import is_dnp, pages_of
from .routing import fill_zones
from .schematic_reader import natural_key
from .session import KicadError, OpenDocument, copy_of
from .variants import check_variant

LARGEST = 1_000_000  # The largest size of an added reference, in nanometers.
PART_OF_PAGE = 0.8  # The largest part of the page for a drawing: the value of KiCad.
MARGIN = 2  # Between a drawing and the title block, in mm.


@dataclass(frozen=True)
class Drawing:
    """The assembly drawing of one side of the board.

    Args:
        data: The PDF file.
        components: The number of the components on this side.
        added: The components whose footprint has no reference on the fabrication layer. The tool
            put it there, only in the drawing.
        dnp: The components that the variant does not populate. They have a cross.
    """

    data: bytes
    components: int
    added: list[str]
    dnp: list[str]


@dataclass(frozen=True)
class BoardPdf:
    """The drawings of the sides that have components, and the PDF file with one page for each
    layer of "layers". covered: the title block hides a part of the board in this file."""

    drawings: dict[str, Drawing]
    data: bytes
    layers: list[str]
    covered: bool


@dataclass(frozen=True)
class Page:
    """The size of the page, the areas of its title block, and the box of the board on it, in mm."""

    width: float
    height: float
    taken: tuple[Box, ...]
    board: Box

    def covered(self) -> bool:
        left, top, right, bottom = self.board
        return any(
            left < area[2] and right > area[0] and top < area[3] and bottom > area[1]
            for area in self.taken
        )

    def scale(self) -> float:
        """The largest scale of a drawing in the middle of the page that is not below the title
        block."""
        left, top, right, bottom = self.board
        width, height = max(right - left, 0.1) / 2, max(bottom - top, 0.1) / 2
        x, y = self.width / 2, self.height / 2
        scale = PART_OF_PAGE * min(x / width, y / height)
        for area in self.taken:
            # The drawing needs a free side of the area: on its left, its right, above or below it.
            sides = max(
                (max(area[0] - x, x - area[2]) - MARGIN) / width,
                (max(area[1] - y, y - area[3]) - MARGIN) / height,
            )
            if sides > 0:  # An area in the middle of the page has no free side.
                scale = min(scale, sides)
        # With exactly 1, KiCad does not put the drawing into the middle.
        return 0.999 if abs(scale - 1) < 0.001 else scale


def make_board_pdf(project: Project, opened: OpenDocument, variant: str) -> BoardPdf:
    """Let KiCad make the PDF files of a variant. An empty name is the default variant.

    Raises:
        InputError: The board has no variant with this name.
        KicadError: KiCad did not make a file.
    """
    check_variant(opened.api, variant)
    with (
        copy_of(project, opened, for_files=True) as board,
        tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder,
    ):
        fill_zones(board)
        layers, page = layers_to_show(board), read_page(board, Path(folder))
        data = _plot(board, Path(folder), variant, layers)
        # After the layers: a reference that goes to the fabrication layer leaves the silkscreen.
        added = _add_references(board)
        drawings = {}
        for side, copper, fab in _sides():
            placed = sorted(
                (item for item in board.get_footprints() if item.layer == copper),
                key=lambda item: natural_key(_name(item)),
            )
            parts = [item for item in placed if _is_component(item)]
            if parts:
                drawings[side] = Drawing(
                    data=_plot(board, Path(folder), variant, [fab], side, page.scale()),
                    components=len(parts),
                    added=[_name(item) for item in parts if item.id.value in added],
                    dnp=[_name(item) for item in placed if is_dnp(item, variant)],
                )
        names = [board.get_layer_name(layer) for layer in layers]
    return BoardPdf(drawings, data, names, page.covered())


def read_page(board: Any, folder: Path) -> Page:
    """The page of a board from three plots of KiCad: with the drawing sheet, without it, and with
    a page that has the size of the board.

    Raises:
        KicadError: KiCad did not plot the board.
    """
    from kipy.board_jobs import PlotSettings
    from kipy.proto.board.board_types_pb2 import BoardLayer

    def plot(sheet: bool, fit: bool = False) -> str:
        settings, file = PlotSettings(), folder / "page.svg"
        settings.layers = [BoardLayer.BL_Edge_Cuts]
        settings.proto.scale, settings.proto.plot_drawing_sheet = 1, sheet
        file.unlink(missing_ok=True)
        result = board.export_svg(str(file), settings, fit_page_to_board=fit)
        if not result.succeeded or not file.is_file():
            raise KicadError(f"KiCad did not plot the board: {result.message.strip()}")
        return file.read_text(encoding="utf-8")

    with_sheet = plot(True)
    _, _, width, height = view_of(with_sheet)
    left, top, board_width, board_height = view_of(plot(False, fit=True))
    taken = read_drawing_sheet(with_sheet, plot(False)).taken
    return Page(width, height, taken, (left, top, left + board_width, top + board_height))


def _sides() -> tuple[tuple[str, Any, Any], ...]:
    from kipy.proto.board.board_types_pb2 import BoardLayer as Layer

    return ("front", Layer.BL_F_Cu, Layer.BL_F_Fab), ("back", Layer.BL_B_Cu, Layer.BL_B_Fab)


def layers_to_show(board: Any) -> list[Any]:
    """The enabled copper layers from the front to the back, then the silkscreen."""
    from kipy.proto.board.board_types_pb2 import BoardLayer as Layer
    from kipy.util.board_layer import is_copper_layer

    enabled = set(board.get_enabled_layers())
    inner = sorted(
        layer
        for layer in enabled
        if is_copper_layer(layer) and layer not in (Layer.BL_F_Cu, Layer.BL_B_Cu)
    )
    order = [Layer.BL_F_Cu, *inner, Layer.BL_B_Cu, Layer.BL_F_SilkS, Layer.BL_B_SilkS]
    return [layer for layer in order if layer in enabled]


def _add_references(board: Any) -> set[str]:
    """Put the reference on the fabrication layer of each component that has none there: into the
    middle of its pads, in a size that fits. Return the IDs of these footprints."""
    fabs = {copper: fab for _, copper, fab in _sides()}
    changed = [
        item
        for item in board.get_footprints()
        if _is_component(item) and not has_reference(item, fabs[item.layer])
    ]
    for item in changed:
        _place_reference(item, fabs[item.layer])
    if changed:
        with commit(board, "References on the fabrication layer"):
            board.update_items(changed)
    return {item.id.value for item in changed}


def _place_reference(footprint: Any, layer: Any) -> None:
    from kipy.geometry import Vector2
    from kipy.proto.common.types.enums_pb2 import HA_CENTER, VA_CENTER

    corners = []
    for pad in footprint.definition.pads:
        size = max((max(s.size.x, s.size.y) for s in pad.padstack.copper_layers), default=0) / 2
        x, y = pad.position.x, pad.position.y
        corners += [(x - size, y - size), (x + size, y + size)]
    (left, right), (top, bottom) = ((min(v), max(v)) for v in zip(*corners, strict=True))
    length, height = max(right - left, bottom - top), min(right - left, bottom - top)
    # A letter is about as wide as its height.
    size = round(min(length / len(_name(footprint)), height * 0.7, LARGEST))
    field = footprint.reference_field
    field.visible, field.layer = True, layer
    text = field.text
    text.position = Vector2.from_xy(round((left + right) / 2), round((top + bottom) / 2))
    style = text.attributes
    style.size = Vector2.from_xy(size, size)
    style.stroke_width = round(size * 0.12)
    style.angle = 90 if bottom - top > right - left else 0
    style.horizontal_alignment, style.vertical_alignment = HA_CENTER, VA_CENTER
    style.keep_upright = True
    style.mirrored = footprint.layer != _sides()[0][1]


def _plot(
    board: Any,
    folder: Path,
    variant: str,
    layers: list[Any],
    drawing: str = "",
    scale: float = 1,
) -> bytes:
    """One page for each layer, with the outline. The drawing of the back is the view on the back. The
    layers have the view from the front."""
    from kipy.board_jobs import PlotSettings
    from kipy.proto.board.board_jobs_pb2 import (
        BJPM_EACH_LAYER_OWN_PAGE,
        PDM_NONE,
        PDM_SMALL,
    )
    from kipy.proto.board.board_types_pb2 import BoardLayer

    settings = PlotSettings()
    settings.layers = layers
    settings.common_layers = [BoardLayer.BL_Edge_Cuts]
    job = settings.proto
    job.variant = variant
    job.scale = scale
    job.mirror = drawing == "back"
    job.black_and_white = bool(drawing)
    job.sketch_pads_on_fab_layers = bool(drawing)
    job.crossout_dnp_footprints_on_fab_layers = bool(drawing)
    job.plot_reference_designators = True
    job.plot_footprint_values = not drawing
    job.plot_drawing_sheet = True
    job.drill_marks = PDM_NONE if drawing else PDM_SMALL
    file = folder / f"{drawing or 'layers'}.pdf"
    result = board.export_pdf(str(file), settings, page_mode=BJPM_EACH_LAYER_OWN_PAGE)
    if not file.is_file():
        reason = result.message.strip() or "it gives no reason"
        raise KicadError(f"KiCad made no PDF file: {reason}")
    data = file.read_bytes()
    if pages_of(data) != len(layers):
        raise KicadError(
            f"KiCad made {pages_of(data)} pages for {len(layers)} layers. No file is written."
        )
    return data


def _name(footprint: Any) -> str:
    return footprint.reference_field.text.value


def _is_component(footprint: Any) -> bool:
    """A logo or a mark has no pads, or it is not in the BOM."""
    return (
        bool(footprint.definition.pads) and not footprint.attributes.exclude_from_bill_of_materials
    )


def has_reference(footprint: Any, layer: Any) -> bool:
    """If a footprint shows its reference on a layer."""
    from kipy.board_types import BoardText, BoardTextBox, Field

    field = footprint.reference_field
    if field.visible and field.layer == layer:
        return True
    for item in footprint.definition.items:
        if not isinstance(item, (BoardText, BoardTextBox, Field)) or item.layer != layer:
            continue
        text = item.text.value if isinstance(item, Field) else item.value
        if isinstance(item, Field) and not item.visible:
            continue
        if "${REFERENCE}" in text or _name(footprint) in text:
            return True
    return False
