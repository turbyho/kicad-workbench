"""The form of a board (utils/contour.py, utils/board_shape.py), with a board in the memory."""

import itertools
import math
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from kipy.board_types import BoardArc, BoardCircle, BoardSegment, Zone
from kipy.geometry import Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer, ZoneType

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board_setup as tools
from kicad_workbench.utils import board_shape
from kicad_workbench.utils.board_shape import Form, ShapeChange, apply_shape, off_board, read_shape
from kicad_workbench.utils.contour import area_of, corners_of, join, parts_with, polygon_of
from kicad_workbench.utils.zones import zone_outline

NM = 1_000_000
# A board of 40 x 30 mm with a notch of 10 x 10 mm in a corner, and three round corners.
NOTCH = [(100, 50, 2), (140, 50, 2), (140, 70, 0), (130, 70, 0), (130, 80, 0), (100, 80, 2)]
AREA = 40 * 30 - 100 - 3 * (4 - math.pi)


def close(corners):
    return [pytest.approx(corner, abs=0.001) for corner in corners]


@pytest.mark.parametrize(
    ("corners", "area"),
    [
        (NOTCH, AREA),
        (NOTCH[::-1], AREA),
        # A slot: the two ends have no line between their arcs.
        ([(10, 10, 2), (30, 10, 2), (30, 14, 2), (10, 14, 2)], 16 * 4 + 4 * math.pi),
        # A circle from four corners.
        ([(10, 10, 5), (20, 10, 5), (20, 20, 5), (10, 20, 5)], 25 * math.pi),
        # An acute, an obtuse and an inner corner.
        ([(10, 10, 1), (50, 10, 0), (50, 40, 3), (30, 20, 4)], None),
    ],
)
def test_the_corners_come_back_from_the_lines_and_the_arcs(corners, area):
    parts = parts_with(corners)
    for one, two in itertools.pairwise([*parts, parts[0]]):
        assert one[-1] == two[0]  # No gap between two parts.
    # The lines of a board have no sequence and no direction.
    mixed = [part[::-1] if index % 2 else part for index, part in enumerate(parts)]
    way = join(mixed[::2] + mixed[1::2])
    found = corners_of(way)
    assert len(found) == len(corners)
    assert all(any(corner == item for item in close(corners)) for corner in found)
    if area:
        assert area_of(polygon_of(way)) == pytest.approx(area, rel=0.002)  # An arc is short lines.


def test_one_arc_at_the_end_of_a_slot_is_two_corners():
    way = join(
        [
            ((10, 10), (30, 10)),
            ((30, 10), (32, 12), (30, 14)),
            ((30, 14), (10, 14)),
            ((10, 14), (8, 12), (10, 10)),
        ]
    )
    assert sorted(corners_of(way)) == close([(8, 10, 2), (8, 14, 2), (32, 10, 2), (32, 14, 2)])


def test_an_arc_that_is_no_rounded_corner_has_no_corners():
    way = join([((10, 10), (30, 10)), ((30, 10), (20, 13), (10, 10))])
    assert corners_of(way) is None
    assert join([((10, 10), (30, 10)), ((30, 10), (30, 30))]) is None


@pytest.mark.parametrize(
    ("corners", "problem"),
    [
        ([(1, 1, 0), (2, 2, 0)], "three or more"),
        ([(1, 1, 0), (1, 1, 0), (5, 5, 0)], "Two corners are at"),
        ([(-1, 1, 0), (9, 1, 0), (9, 9, 0)], "not possible"),
        ([(1, 1, math.nan), (9, 1, 0), (9, 9, 0)], "not possible"),
        ([(1, 1, 0), (9, 1, 0), (5, 1, 0)], "goes back on its way"),
        ([(1, 1, 3), (6, 1, 3), (6, 9, 0), (1, 9, 0)], "5.000 mm long, but the radii"),
    ],
)
def test_corners_that_are_not_possible(corners, problem):
    with pytest.raises(InputError, match=problem):
        parts_with(corners)


class FakeBoard:
    def __init__(self, *forms, zones=(), footprints=()):
        self.zones, self.shapes, self.count = list(zones), [], 0
        self.updated = []
        self.places = footprints
        for form in forms:
            contour, parts = board_shape.new_contour(form)
            self.create_items(board_shape._items(contour, parts, 100_000))

    def get_shapes(self):
        return list(self.shapes)

    def get_zones(self):
        return self.zones

    def get_footprints(self):
        return [
            SimpleNamespace(
                position=Vector2.from_xy(round(x * NM), round(y * NM)),
                reference_field=SimpleNamespace(text=SimpleNamespace(value=name)),
            )
            for name, x, y in self.places
        ]

    def create_items(self, items):
        for item in items:
            self.count += 1
            item.proto.id.value = f"{self.count:08d}-0"
        self.shapes += items
        return items

    def remove_items(self, items):
        self.shapes = [shape for shape in self.shapes if not any(shape is item for item in items)]

    def update_items(self, items):
        self.updated += items


@pytest.fixture(autouse=True)
def no_kicad(monkeypatch):
    @contextmanager
    def commit(board, message):
        yield

    monkeypatch.setattr(board_shape, "commit", commit)
    monkeypatch.setattr(board_shape, "fill_zones", lambda board: None)


def box(left, top, right, bottom, radius=0.0):
    corners = ((left, top), (right, top), (right, bottom), (left, bottom))
    return Form(tuple((x, y, radius) for x, y in corners))


def test_a_new_outline_takes_the_place_of_the_old_one():
    zone = Zone()
    zone.proto.type = ZoneType.ZT_COPPER
    zone.outline = zone_outline(((100, 50), (145, 50), (145, 80), (100, 80)))
    board = FakeBoard(box(100, 50, 145, 80, 2), Form(circle=(110, 60, 4)), zones=[zone])
    done = apply_shape(board, ShapeChange(outline=Form(tuple(NOTCH))))
    kinds = [type(shape) for shape in board.shapes]
    assert [kinds.count(kind) for kind in (BoardSegment, BoardArc, BoardCircle)] == [6, 3, 1]
    assert {shape.layer for shape in board.shapes} == {BoardLayer.BL_Edge_Cuts}
    assert {shape.attributes.stroke.width for shape in board.shapes} == {100_000}
    assert (done.zones, done.others, board.updated) == (1, 0, [zone])
    assert {node.point.x / NM for node in zone.outline.outline.nodes} == {100, 140}
    assert read_shape(board).outline.form.corners == tuple(close(NOTCH))
    text = done.new.text()
    assert "- Outline: 40 x 30 mm, from (100, 50) to (140, 80), corners: [100, 50, 2]" in text
    assert "[140, 70], [130, 70]" in text and "a circle: x 110, y 60, diameter 4" in text


def test_cutouts_come_and_go_by_their_ids():
    board = FakeBoard(box(100, 50, 145, 80), Form(circle=(110, 60, 4)))
    key = read_shape(board).cutouts[0].key
    change = ShapeChange(cutouts=(box(120, 60, 130, 64, 2),), removals=(key,))
    done = apply_shape(board, change)
    assert done.zones == 0 and len(board.shapes) == 4 + 6
    assert [cutout.form.circle for cutout in read_shape(board).cutouts] == [None]
    with pytest.raises(InputError, match="no cutout"):
        apply_shape(board, change)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (ShapeChange(cutouts=(Form(circle=(101, 60, 4)),)), "A notch at the edge"),
        (ShapeChange(cutouts=(Form(circle=(200, 60, 4)),)), "not fully inside"),
        (ShapeChange(cutouts=(Form(circle=(111, 60, 4)),)), "over an other cutout"),
        (ShapeChange(cutouts=(Form(circle=(110, 60, 1)),)), "over an other cutout"),
        (ShapeChange(cutouts=(box(105, 55, 115, 65),)), "over an other cutout"),
        (ShapeChange(cutouts=(Form(circle=(110, 60, 0)),)), "is not possible"),
        (ShapeChange(outline=box(112, 50, 145, 80)), "is not fully inside"),
        (
            ShapeChange(outline=Form(((100, 50, 0), (145, 80, 0), (145, 50, 0), (100, 80, 0)))),
            "crosses or touches itself",
        ),
    ],
)
def test_a_wrong_shape_changes_nothing(change, problem):
    board = FakeBoard(box(100, 50, 145, 80), Form(circle=(110, 60, 4)))
    before = board.get_shapes()
    with pytest.raises(InputError, match=problem) as error:
        apply_shape(board, change)
    assert "Nothing changed" in str(error.value) and board.get_shapes() == before


def test_an_outline_that_the_tool_cannot_read():
    board = FakeBoard(box(100, 50, 145, 80))
    board.shapes[0].locked = True
    with pytest.raises(InputError, match="is locked"):
        apply_shape(board, ShapeChange(outline=Form(tuple(NOTCH))))
    del board.shapes[0]
    assert "are not one closed line" in board_shape.shape_text(board)
    assert "no outline" in board_shape.shape_text(FakeBoard())
    two = FakeBoard(box(100, 50, 145, 80), box(150, 50, 160, 60))
    assert "more than one board" in board_shape.shape_text(two)


def test_the_footprints_that_are_not_on_the_board():
    places = [("U1", 120, 60), ("J1", 135, 75), ("R1", 110, 60)]
    board = FakeBoard(Form(tuple(NOTCH)), Form(circle=(110, 60, 4)), footprints=places)
    assert off_board(board, read_shape(board)) == {"J1", "R1"}


@pytest.mark.parametrize(
    "shape", [{}, {"x": 1, "y": 1}, {"corners": [[1, 1]], "x": 1}, {"corners": [[1], [2], [3]]}]
)
async def test_a_shape_has_corners_or_a_circle(shape):
    text = await tools.change_board_shape("x", add_cutouts=[shape])
    assert "❌" in text and "Nothing changed" in text
    assert "Give an outline or a cutout" in await tools.change_board_shape("x")
