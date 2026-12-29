"""Tests of the change of the board outline (utils/board_outline.py, tools/board_setup.py)."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board_setup as tools
from kicad_workbench.utils import board_outline
from kicad_workbench.utils.board_outline import (
    OutlineChange,
    OutlineDone,
    apply_outline,
    outside,
    read_outline,
)
from kicad_workbench.utils.new_board import Outline, outline_item
from kicad_workbench.utils.violations import Violation
from kicad_workbench.utils.zones import zone_outline

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import BoardArc, BoardCircle, BoardSegment, Zone  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer, ZoneType  # noqa: E402

NM = 1_000_000
OLD = Outline(100, 50, 45, 30, 2)


def place(x, y):
    return Vector2.from_xy(round(x * NM), round(y * NM))


def segment(a, b):
    item = BoardSegment()
    item.layer = BoardLayer.BL_Edge_Cuts
    item.start, item.end = place(*a), place(*b)
    return item


def arc(a, middle, b):
    item = BoardArc()
    item.layer = BoardLayer.BL_Edge_Cuts
    item.start, item.mid, item.end = place(*a), place(*middle), place(*b)
    return item


def hole(x, y, radius=0.5):
    item = BoardCircle()
    item.layer = BoardLayer.BL_Edge_Cuts
    item.center, item.radius_point = place(x, y), place(x + radius, y)
    return item


def lines():
    """The outline OLD as lines and arcs. One side has two lines."""
    r = 2 - 2 / 2**0.5
    return [
        segment((102, 50), (120, 50)),
        segment((120, 50), (143, 50)),
        segment((145, 52), (145, 78)),
        segment((143, 80), (102, 80)),
        segment((100, 78), (100, 52)),
        arc((100, 52), (100 + r, 50 + r), (102, 50)),
        arc((143, 50), (145 - r, 50 + r), (145, 52)),
        arc((145, 78), (145 - r, 80 - r), (143, 80)),
        arc((102, 80), (100 + r, 80 - r), (100, 78)),
    ]


def zone(*points):
    item = Zone()
    item.proto.type = ZoneType.ZT_COPPER
    item.outline = zone_outline(points)
    return item


class FakeBoard:
    def __init__(self, shapes, zones=()):
        self.shapes, self.zones = shapes, list(zones)
        self.updated, self.removed, self.created = [], [], []

    def get_shapes(self):
        return self.shapes

    def get_zones(self):
        return self.zones

    def update_items(self, items):
        self.updated += items

    def remove_items(self, items):
        self.removed += items

    def create_items(self, items):
        self.created += items
        return items


@pytest.fixture(autouse=True)
def no_kicad(monkeypatch):
    @contextmanager
    def commit(board, message):
        yield

    monkeypatch.setattr(board_outline, "commit", commit)
    monkeypatch.setattr(board_outline, "fill_zones", lambda board: None)


@pytest.mark.parametrize("shapes", [[outline_item(OLD)], lines()])
def test_a_rectangle_is_read_from_its_shapes(shapes):
    outline, own, others = read_outline(FakeBoard([*shapes, hole(143, 53)]))

    assert outline.radius == pytest.approx(2, abs=0.001)
    assert (outline.left, outline.top, outline.width, outline.height) == (100, 50, 45, 30)
    assert len(own) == len(shapes)
    assert len(others) == 1


@pytest.mark.parametrize(
    "shapes",
    [
        [],
        [hole(100, 100, 20)],
        lines()[:-1],
        lines()[1:],
        # A step in one side.
        [
            segment((0, 0), (10, 0)),
            segment((10, 0), (10, 5)),
            segment((10, 5), (8, 5)),
            segment((8, 5), (8, 10)),
            segment((8, 10), (0, 10)),
            segment((0, 10), (0, 0)),
        ],
    ],
)
def test_a_different_form_is_refused(shapes):
    with pytest.raises(InputError, match="Nothing changed"):
        read_outline(FakeBoard(shapes))


def test_a_rectangle_keeps_its_item_and_its_zone_follows():
    full = zone((100, 50), (145, 50), (145, 80), (100, 80))
    part = zone((110, 60), (120, 60), (120, 70), (110, 70))
    shape = outline_item(OLD)
    board = FakeBoard([shape], [full, part])

    done = apply_outline(board, OutlineChange(width=47))

    assert done.new == Outline(100, 50, 47, 30, 2)
    assert (done.zones, done.others) == (1, 1)
    assert board.updated == [shape, full]
    assert shape.bottom_right.x == 147 * NM
    assert {node.point.x for node in full.outline.outline.nodes} == {100 * NM, 147 * NM}
    assert not board.removed and not board.created


def test_lines_and_arcs_become_one_rectangle():
    shapes = lines()
    board = FakeBoard([*shapes, hole(143, 53)])

    apply_outline(board, OutlineChange(top=48, height=32))

    assert board.removed == shapes
    assert len(board.created) == 1
    assert board.created[0].top_left.y == 48 * NM


@pytest.mark.parametrize(
    "change",
    [
        OutlineChange(width=45),
        OutlineChange(width=0),
        OutlineChange(left=-1),
        OutlineChange(radius=16),
        OutlineChange(height=float("nan")),
        OutlineChange(width=43),  # The hole is outside.
    ],
)
def test_a_wrong_outline_changes_nothing(change):
    board = FakeBoard([outline_item(OLD), hole(143, 53)])

    with pytest.raises(InputError, match="Nothing changed"):
        apply_outline(board, change)

    assert not board.updated and not board.removed and not board.created


@pytest.mark.parametrize("locked", ["outline", "zone"])
def test_a_locked_item_is_refused(locked):
    shape, full = outline_item(OLD), zone((100, 50), (145, 50), (145, 80), (100, 80))
    (shape if locked == "outline" else full).locked = True
    board = FakeBoard([shape], [full])

    with pytest.raises(InputError, match="locked"):
        apply_outline(board, OutlineChange(width=47))

    assert not board.updated


def footprint(name, x, y):
    return SimpleNamespace(
        reference_field=SimpleNamespace(text=SimpleNamespace(value=name)), position=place(x, y)
    )


def test_the_footprints_outside_have_their_references():
    board = SimpleNamespace(
        get_footprints=lambda: [footprint("R1", 110, 60), footprint("J2", 145.5, 60)]
    )

    assert outside(board, OLD) == {"J2"}


@pytest.mark.parametrize("rule, refused", [("copper_outside_board", True), ("text_height", False)])
def test_copper_outside_of_the_board_is_refused(monkeypatch, tmp_path, rule, refused):
    saved = []
    result = SimpleNamespace(violations=[], ratsnest=None)
    trial = SimpleNamespace(
        applied=OutlineDone(OLD, Outline(100, 50, 40, 30, 2), 1, 0),
        made=[Violation("warning", rule, "", "", (0.0, 0.0), [])],
        errors=[],
        before=result,
        after=result,
        old_ratsnest=None,
        new_ratsnest=None,
        picture=None,
    )
    opened = SimpleNamespace(api=SimpleNamespace(get_footprints=list), source=None)

    @contextmanager
    def edit(project):
        yield opened

    monkeypatch.setattr(tools, "find_board", lambda path: SimpleNamespace(board=tmp_path / "a"))
    monkeypatch.setattr(tools, "edit_board", edit)
    monkeypatch.setattr(tools, "try_change", lambda *args: trial)
    monkeypatch.setattr(tools, "apply_outline", lambda *args: saved.append(args))
    monkeypatch.setattr(tools, "save_board", lambda *args: True)
    monkeypatch.setattr(tools, "ratsnest_text", lambda *args: "")
    monkeypatch.setattr(tools, "cut_nets", lambda *args: {})
    monkeypatch.setattr(tools, "violations_text", lambda *args: "")

    text = asyncio.run(tools.change_board_outline("a.kicad_pcb", width=40))

    assert ("❌ Nothing changed: 1 copper item outside" in text) == refused
    assert bool(saved) != refused


def test_a_call_with_no_value_is_refused():
    text = asyncio.run(tools.change_board_outline("a.kicad_pcb"))

    assert text.startswith("❌")
    assert "Nothing changed" in text
