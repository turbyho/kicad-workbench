"""Tests of the fabrication files (utils/fabrication.py) and of export_fabrication."""

import io
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from kipy.geometry import Vector2
from kipy.proto.board import board_jobs_pb2 as jobs
from kipy.proto.board.board_types_pb2 import BoardLayer

from kicad_workbench.errors import InputError
from kicad_workbench.tools import fabrication as tools
from kicad_workbench.utils import fabrication
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.output_files import output_folder
from kicad_workbench.utils.session import KicadError, OpenDocument, Source
from kicad_workbench.utils.violations import CheckResult, Violation

LAYERS = [
    BoardLayer.BL_F_Cu,
    BoardLayer.BL_In1_Cu,
    BoardLayer.BL_B_Cu,
    BoardLayer.BL_F_Mask,
    BoardLayer.BL_F_Fab,
    BoardLayer.BL_Cmts_User,
    BoardLayer.BL_Edge_Cuts,
]
POSITIONS = "Ref,Val,Package,PosX,PosY,Rot,Side\n" + "".join(
    f'"{name}","","",1.0,2.0,0.0,{side}\n'
    for name, side in (("R1", "top"), ("R2", "top"), ("R3", "bottom"))
)


class FakeBoard:
    def __init__(self):
        self.missing_layers, self.calls = 0, {}

    def get_variants(self):
        return [SimpleNamespace(name="Lite 1/2", description="")]

    def get_enabled_layers(self):
        return LAYERS

    def get_origin(self, kind):
        return Vector2.from_xy(10_000_000, 20_500_000)

    def export_gerbers(self, folder, settings, **options):
        self.calls["gerbers"] = settings.proto, options
        for layer in settings.layers[self.missing_layers :]:
            Path(folder, f"demo-{BoardLayer.Name(layer)}.gbr").write_text("G04*")
        Path(folder, "demo-job.gbrjob").write_text("{}")
        return SimpleNamespace(message="no space")

    def export_drill_excellon(self, folder, **options):
        self.calls["drill"] = options
        Path(folder, "demo-PTH.drl").write_text("M48")
        return SimpleNamespace(message="")

    def export_position(self, file, settings):
        self.calls["positions"] = settings.proto
        Path(file).write_text(POSITIONS)
        return SimpleNamespace(message="")


def violation(rule, severity="error"):
    return Violation(severity, rule, "", "", (0, 0), [])


@pytest.fixture
def board(monkeypatch, tmp_path):
    """A board that is open in a project folder. A test can add violations."""
    found = FakeBoard()
    found.violations = []
    source = Source(True, modified=True, document="board")

    @contextmanager
    def copy_of(project, opened, for_files):
        assert for_files
        yield found

    @contextmanager
    def open_board(project):
        yield OpenDocument(found, source)

    monkeypatch.setattr(fabrication, "copy_of", copy_of)
    monkeypatch.setattr(fabrication, "fill_zones", lambda board: None)
    monkeypatch.setattr(
        fabrication, "check_board", lambda board: CheckResult(found.violations, ignored_count=2)
    )
    monkeypatch.setattr(tools, "open_board", open_board)
    monkeypatch.setattr(tools, "find_board", lambda path: Project(tmp_path, "demo"))
    return found


async def test_the_files_have_the_layers_of_a_manufacturer_and_one_zero_point(board, tmp_path):
    text = await tools.export_fabrication("demo")
    archive = tmp_path / "fabrication/demo-gerber.zip"
    with zipfile.ZipFile(io.BytesIO(archive.read_bytes())) as file:
        assert sorted(file.namelist()) == [
            "demo-BL_B_Cu.gbr",
            "demo-BL_Edge_Cuts.gbr",
            "demo-BL_F_Cu.gbr",
            "demo-BL_F_Mask.gbr",
            "demo-BL_In1_Cu.gbr",
            "demo-PTH.drl",
            "demo-job.gbrjob",
        ]
    assert (tmp_path / "fabrication/demo-positions.csv").read_text() == POSITIONS
    settings, options = board.calls["gerbers"]
    assert settings.use_drill_origin and settings.scale == 1
    assert "use_board_plot_params" not in options
    assert board.calls["drill"]["origin"] == jobs.DO_PLOT
    assert board.calls["positions"].use_drill_place_file_origin
    assert "✅ The files are ready." in text and "ignores 2 checks" in text
    assert "with changes that are not saved" in text
    assert "Placed components: 2 top, 1 bottom. Zero point of all files: (10, 20.5) mm on" in text


async def test_a_board_with_errors_is_not_ready(board):
    board.violations = [
        violation("clearance"),
        violation("clearance"),
        violation("unconnected_items"),
        violation("silk_overlap", "warning"),
        violation("lib_footprint_issues"),
        violation("shorting_items", "excluded"),
    ]
    text = await tools.export_fabrication("demo")
    assert "✅" not in text
    assert "it has 1 missing connection and 2 DRC errors (clearance: 2)." in text


async def test_a_variant_is_in_the_names_and_in_the_settings(board, tmp_path):
    await tools.export_fabrication("demo", str(tmp_path / "out"), "Lite 1/2")
    assert sorted(file.name for file in (tmp_path / "out").iterdir()) == [
        "demo-Lite_1_2-gerber.zip",
        "demo-Lite_1_2-positions.csv",
    ]
    assert board.calls["gerbers"][0].variant == board.calls["positions"].variant == "Lite 1/2"
    text = await tools.export_fabrication("demo", str(tmp_path / "out"), "Lite 1/2")
    assert text.count("File replaced: ") == 2


async def test_an_unknown_variant_writes_nothing(board, tmp_path):
    text = await tools.export_fabrication("demo", variant="Pro")
    assert "❌ There is no variant 'Pro'. The variants: Lite 1/2." in text
    assert not list(tmp_path.iterdir())


async def test_a_missing_gerber_file_writes_nothing(board, tmp_path):
    board.missing_layers = 1
    text = await tools.export_fabrication("demo")
    assert "❌ KiCad did not make all Gerber files: no space" in text
    assert not list(tmp_path.iterdir())


def test_the_output_must_be_a_folder(tmp_path):
    project = Project(tmp_path, "demo")
    (tmp_path / "file").write_text("")
    with pytest.raises(InputError, match="is a file"):
        output_folder("file", project)
    with pytest.raises(InputError, match="does not exist"):
        output_folder("no/out", project)


def test_a_drill_file_that_is_not_there_is_an_error(board, tmp_path):
    board.export_drill_excellon = lambda folder, **options: SimpleNamespace(message="")
    with pytest.raises(KicadError, match="no drill file: it gives no reason"):
        fabrication.make_files(Project(tmp_path, "demo"), OpenDocument(board, Source(False)), "")


def test_the_sides_are_counted():
    assert fabrication._sides(POSITIONS.encode()) == Counter(top=2, bottom=1)
