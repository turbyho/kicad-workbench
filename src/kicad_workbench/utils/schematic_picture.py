"""The picture of a sheet: KiCad plots it as SVG with the coordinates in mm, resvg draws a part."""

import re
import tempfile
from pathlib import Path
from typing import Any

from .board_picture import Region, crop, svg_to_png
from .session import KicadError

BACKGROUND = "#ffffff"
_VIEW = re.compile(r'viewBox="([-0-9.]+) ([-0-9.]+) ([-0-9.]+) ([-0-9.]+)"')


def plot_sheet(schematic: Any, sheet: Any, drawing_sheet: bool = True) -> str:
    """The SVG text of a sheet, with or without the drawing sheet (the frame and the title block).

    Raises:
        KicadError: KiCad did not plot the sheet.
    """
    from kipy.proto.schematic.schematic_jobs_pb2 import SchematicJobSheetMode
    from kipy.schematic_jobs import PlotSettings

    settings = PlotSettings()
    settings.plot_drawing_sheet = drawing_sheet
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "sheet.svg"
        result = schematic.for_sheet(sheet).export_svg(
            str(file), settings, sheet_mode=SchematicJobSheetMode.SJSM_SINGLE_SHEET
        )
        if not result.succeeded or not file.is_file():
            raise KicadError(f"KiCad did not plot the sheet: {result.message.strip()}")
        return file.read_text(encoding="utf-8")


def draw_sheet(schematic: Any, sheet: Any, region: Region | None = None) -> tuple[bytes, Region]:
    """Draw a sheet as a PNG image. Return the image and its region.

    Args:
        schematic: The schematic of kicad-python.
        sheet: The sheet.
        region: The part of the sheet, or None for the full page.

    Raises:
        InputError: The region has no usable size.
        KicadError: KiCad did not plot the sheet.
    """
    svg = plot_sheet(schematic, sheet)
    if region is None:
        view = _VIEW.search(svg)
        if view is None:
            raise KicadError("The SVG file of KiCad has no size.")
        region = Region(*(float(value) for value in view.groups()))
    return svg_to_png(crop(svg, region)[0], BACKGROUND), region
