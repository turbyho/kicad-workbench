"""The files for the fabrication and the assembly of a board, made by KiCad.

KiCad makes the files from a copy of the board with a new fill of the zones. Thus the window and
the file of the user do not change. The layers do not come from the plot settings of the board:
these settings can have no outline or no solder mask, and KiCad does not tell it.
"""

import csv
import io
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project
from .drc import UNCONNECTED, check_board
from .routing import fill_zones
from .session import KicadError, OpenDocument, copy_of
from .variants import variants_of
from .violations import CheckResult

# The copy of the board is in a different folder: a library with a relative path is not there.
LIBRARY_RULES = {"lib_footprint_issues", "lib_footprint_mismatch"}


@dataclass(frozen=True)
class Fabrication:
    """The files, and the state of the board that they come from.

    Args:
        files: The Gerber files and the drill files by their name.
        positions: The CSV file of the positions.
        placed: The number of the footprints on each side ("top", "bottom").
        errors: The number of the DRC errors by their rule, without the missing connections.
        unconnected: The number of the missing connections.
        ignored: The number of the DRC rules that the project ignores.
        origin: The drill and place origin in mm, the zero point of all files.
    """

    files: dict[str, bytes]
    positions: bytes
    placed: Counter[str]
    errors: Counter[str]
    unconnected: int
    ignored: int
    origin: tuple[float, float]

    def archive(self) -> bytes:
        """The Gerber files and the drill files as a ZIP file."""
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in self.files.items():
                archive.writestr(name, content)
        return data.getvalue()


def make_files(project: Project, opened: OpenDocument, variant: str) -> Fabrication:
    """Let KiCad make the files of a variant. An empty name is the default variant.

    Raises:
        InputError: The board has no variant with this name.
        KicadError: KiCad did not make a file.
    """
    # KiCad gives the default variant for a name that it does not know, with no message.
    variants = list(variants_of(opened.api))
    if variant and variant not in variants:
        raise InputError(
            f"The board has no variant {variant!r}. Its variants: {', '.join(variants) or 'none'}. "
            "The board has its own list of variants: update_board_from_schematic brings the "
            "variants of the schematic."
        )
    with (
        copy_of(project, opened, for_files=True) as board,
        tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder,
    ):
        fill_zones(board)
        result = check_board(board)
        gerbers = Path(folder) / "gerbers"
        gerbers.mkdir()
        _export_gerbers(board, gerbers, variant)
        _export_drill(board, gerbers)
        positions = _export_positions(board, Path(folder), project.name, variant)
        return Fabrication(
            files={file.name: file.read_bytes() for file in sorted(gerbers.iterdir())},
            positions=positions,
            placed=_sides(positions),
            errors=_errors(result),
            unconnected=sum(v.rule == UNCONNECTED for v in result.violations),
            ignored=result.ignored_count,
            origin=_origin(board),
        )


def layers_to_plot(board: Any) -> list[Any]:
    """The enabled layers that a manufacturer needs: the copper, the mask, the paste, the
    silkscreen and the outline."""
    from kipy.proto.board.board_types_pb2 import BoardLayer as Layer
    from kipy.util.board_layer import is_copper_layer

    other = {
        Layer.BL_F_Mask,
        Layer.BL_B_Mask,
        Layer.BL_F_Paste,
        Layer.BL_B_Paste,
        Layer.BL_F_SilkS,
        Layer.BL_B_SilkS,
        Layer.BL_Edge_Cuts,
    }
    return [
        layer for layer in board.get_enabled_layers() if is_copper_layer(layer) or layer in other
    ]


def _export_gerbers(board: Any, folder: Path, variant: str) -> None:
    from kipy.board_jobs import PlotSettings
    from kipy.proto.board.board_jobs_pb2 import GP_6, PDM_NONE

    settings = PlotSettings()
    settings.layers = layers_to_plot(board)
    settings.proto.variant = variant
    settings.proto.scale = 1
    settings.proto.drill_marks = PDM_NONE
    settings.proto.use_drill_origin = True
    settings.proto.plot_footprint_values = True
    settings.proto.plot_reference_designators = True
    result = board.export_gerbers(
        f"{folder}/", settings, create_gerber_job_file=True, precision=GP_6
    )
    # One file for each layer, and the job file.
    if len(list(folder.iterdir())) != len(settings.layers) + 1:
        raise KicadError(f"KiCad did not make all Gerber files: {_reason(result)}")


def _export_drill(board: Any, folder: Path) -> None:
    from kipy.proto.board.board_jobs_pb2 import DO_PLOT, DZF_DECIMAL
    from kipy.proto.common.types.enums_pb2 import U_MM

    result = board.export_drill_excellon(
        f"{folder}/", origin=DO_PLOT, units=U_MM, zeros_format=DZF_DECIMAL, combine_pth_npth=False
    )
    if not list(folder.glob("*.drl")):
        raise KicadError(f"KiCad made no drill file: {_reason(result)}")


def _export_positions(board: Any, folder: Path, name: str, variant: str) -> bytes:
    from kipy.board_jobs import PositionExportSettings
    from kipy.proto.board.board_jobs_pb2 import PF_CSV, PS_BOTH
    from kipy.proto.common.types.enums_pb2 import U_MM

    settings = PositionExportSettings()
    settings.proto.use_drill_place_file_origin = True
    settings.proto.exclude_dnp = True
    settings.proto.single_file = True
    settings.proto.naked_filename = True
    settings.proto.side = PS_BOTH
    settings.proto.units = U_MM
    settings.proto.format = PF_CSV
    settings.proto.variant = variant
    file = folder / f"{name}.csv"
    result = board.export_position(str(file), settings)
    if not file.is_file():
        raise KicadError(f"KiCad made no position file: {_reason(result)}")
    return file.read_bytes()


def _reason(result: Any) -> str:
    return result.message.strip() or "it gives no reason"


def _sides(positions: bytes) -> Counter[str]:
    rows = csv.DictReader(io.StringIO(positions.decode("utf-8"), newline=""))
    return Counter(row["Side"] for row in rows)


def _errors(result: CheckResult) -> Counter[str]:
    return Counter(
        violation.rule
        for violation in result.violations
        if violation.severity == "error" and violation.rule not in {UNCONNECTED, *LIBRARY_RULES}
    )


def _origin(board: Any) -> tuple[float, float]:
    from kipy.proto.board.board_commands_pb2 import BoardOriginType

    origin = board.get_origin(BoardOriginType.BOT_DRILL)
    return origin.x / 1e6, origin.y / 1e6
