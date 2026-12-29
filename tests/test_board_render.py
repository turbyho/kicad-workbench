"""Tests of the 3D picture of a board (utils/board_render.py, tool view_board_3d)."""

import asyncio
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board as tools
from kicad_workbench.utils import board_render
from kicad_workbench.utils.board_picture import Region
from kicad_workbench.utils.board_render import FILL, View, board_box, frame_of, render
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.session import KicadError, OpenDocument, Source

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

BOX = Region(100, 50, 30, 42)


def footprint(reference, *models, dnp=False):
    return SimpleNamespace(
        reference_field=SimpleNamespace(text=SimpleNamespace(value=reference)),
        definition=SimpleNamespace(models=[SimpleNamespace(visible=True) for _ in models]),
        attributes=SimpleNamespace(do_not_populate=dnp),
        variants=[],
    )


class FakeBoard:
    """A board that keeps the settings of the picture."""

    def __init__(self, outline=True, makes=True):
        self.outline, self.makes, self.job = outline, makes, None

    def get_footprints(self):
        return [footprint("U2", "a", dnp=True), footprint("H1"), footprint("U1", "a")]

    def get_item_bounding_box(self, items):
        place = SimpleNamespace(x=BOX.left * 1e6, y=BOX.top * 1e6)
        size = SimpleNamespace(x=BOX.width * 1e6, y=BOX.height * 1e6)
        return [SimpleNamespace(pos=place, size=size)] if self.outline else []

    def export_render(self, path, settings):
        self.job = settings.proto
        if self.makes:
            Path(path).write_bytes(b"png")
        return SimpleNamespace(message="no display")


@pytest.fixture(autouse=True)
def no_edges(monkeypatch):
    monkeypatch.setattr(board_render, "edges", lambda board: [])


def scale_of(frame):
    """The pixels for each mm of a picture."""
    return frame.zoom * FILL * frame.height / max(BOX.width, BOX.height)


def test_a_picture_from_above_has_the_form_of_the_region():
    frame = frame_of(Region(100, 50, 20, 10), BOX, View())
    assert (frame.width, frame.height) == (1400, 700)
    assert 20 * scale_of(frame) == pytest.approx(1400 / board_render.EDGE)


def test_a_quarter_turn_exchanges_the_sides():
    region = Region(100, 50, 20, 10)
    frame = frame_of(region, BOX, View(turn=90))
    assert (frame.width, frame.height) == (500, 1000)
    assert frame_of(region, BOX, View(turn=270)).zoom == pytest.approx(frame.zoom)


@pytest.mark.parametrize("tilt", [0, 40, 90])
@pytest.mark.parametrize("turn", [0, 30, 45, 135, 200])
def test_the_corners_are_in_the_picture(tilt, turn):
    from math import cos, radians, sin

    frame = frame_of(BOX, BOX, View(tilt=tilt, turn=turn))
    scale, a = scale_of(frame), radians(turn)
    for x, y in ((15, 21), (15, -21), (-15, 21), (-15, -21)):
        assert abs(x * cos(a) - y * sin(a)) * scale < frame.width / 2
        assert abs(x * sin(a) + y * cos(a)) * cos(radians(tilt)) * scale < frame.height / 2


def test_a_view_of_the_edge_has_room_for_the_components():
    frame = frame_of(BOX, BOX, View(tilt=90))
    assert frame.height / scale_of(frame) >= 2 * 42 / 4


def test_the_zoom_has_a_limit():
    assert frame_of(Region(100, 50, 1, 1), BOX, View()).zoom == board_render.LARGEST_ZOOM


def test_the_box_needs_an_outline():
    assert board_box(FakeBoard()) == BOX
    with pytest.raises(InputError, match="no outline"):
        board_box(FakeBoard(outline=False))


def test_the_settings_of_the_picture():
    from kipy.proto.board import board_jobs_pb2 as jobs

    board, region, view = FakeBoard(), Region(120, 50, 10, 12), View(True, 40, 90)
    assert render(board, BOX, region, view, frame_of(region, BOX, view)) == b"png"
    job = board.job
    assert job.side == jobs.RS_BOTTOM
    assert (job.rotation.x_nm, job.rotation.y_nm, job.rotation.z_nm) == (320, 0, 90)
    # The center of the region is 10 mm to the right of the center of the board and 15 mm above it.
    assert (job.pivot.x_nm, job.pivot.y_nm) == (1, 1.5)
    assert job.appearance_preset == "follow_plot_settings"


def test_no_picture_gives_the_reason():
    with pytest.raises(KicadError, match="no display"):
        render(FakeBoard(makes=False), BOX, BOX, View(), frame_of(BOX, BOX, View()))


@pytest.fixture
def opened(monkeypatch):
    @contextmanager
    def fake(project):
        yield OpenDocument(FakeBoard(), Source(False))

    project = Project(Path("/designs/tag"), "tag")
    monkeypatch.setattr(tools, "find_board", lambda path: project)
    monkeypatch.setattr(tools, "open_board", fake)


def test_the_tool_names_the_components_with_no_body(opened):
    image, text = asyncio.run(tools.view_board_3d("tag", region=[100, 50, 30, 42]))
    assert image.data == b"png"
    assert "- The front side, tilt 40°, turn 0°" in text
    assert "because of DNP: U2" in text
    assert "no 3D model: H1" in text


def test_the_tool_refuses_a_wrong_tilt(opened):
    assert "tilt is from 0" in asyncio.run(tools.view_board_3d("tag", tilt=-10))
