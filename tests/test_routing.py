"""Tests of the routing (utils/routing.py, tools/routing.py) and of the copper list."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import routing as tools
from kicad_workbench.utils import board_edit, routing
from kicad_workbench.utils.board_comparison import cut_nets, violations_text
from kicad_workbench.utils.board_picture import Region
from kicad_workbench.utils.board_reader import read_copper
from kicad_workbench.utils.ratsnest import Connection, Ratsnest
from kicad_workbench.utils.routing import Change, Removal, Route, apply_change
from kicad_workbench.utils.session import OpenDocument, Source
from kicad_workbench.utils.violations import CheckResult, Violation

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import FootprintInstance, Net, Pad, Track, Via, Zone  # noqa: E402
from kipy.geometry import Box2, Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer, ZoneType  # noqa: E402

FRONT, BACK = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu
MM = 1_000_000


def pad(number, net, x, y, *layers):
    item = Pad()
    item.proto.id.value = f"pad-{number}-{x}"
    item.proto.number, item.proto.net.name = number, net
    item.proto.position.x_nm, item.proto.position.y_nm = x * MM, y * MM
    item.proto.parent.value = "id-U1"
    item.proto.pad_stack.layers.extend(layers)
    size = item.proto.pad_stack.copper_layers.add().size
    size.x_nm, size.y_nm = 2 * MM, MM
    return item


def track(key, net, start, end, locked=False):
    item = Track()
    item.proto.id.value, item.proto.net.name = key, net
    item.layer, item.width, item.locked = BACK, MM // 2, locked
    item.start = Vector2.from_xy(*(value * MM for value in start))
    item.end = Vector2.from_xy(*(value * MM for value in end))
    return item


class FakeBoard:
    """A board with one footprint, its pads and its tracks."""

    def __init__(self, *tracks):
        self.tracks = {item.id.value: item for item in tracks}
        self.vias, self.log, self.saves = [], [], 0
        self.pads = [
            pad("1", "A{slash}B", 10, 20, BACK),
            pad("2", "GND", 14, 20, FRONT, BACK, BoardLayer.BL_In1_Cu),
            pad("3", "GND", 16, 20, BACK),
            pad("3", "GND", 18, 20, BACK),
        ]

    def get_nets(self):
        return [self._net("A{slash}B"), self._net("GND")]

    @staticmethod
    def _net(name):
        net = Net()
        net.proto.name = name
        return net

    def get_netclass_for_nets(self, nets):
        sizes = {"track_width": 200_000, "via_diameter": 600_000, "via_drill": None}
        return {net.name: SimpleNamespace(**sizes) for net in nets}

    def get_footprints(self):
        item = FootprintInstance()
        item.proto.id.value = "id-U1"
        item.proto.reference_field.text.text.text = "U1"
        return [item]

    def get_pads(self):
        return self.pads

    def get_tracks(self):
        return list(self.tracks.values())

    def get_vias(self):
        return self.vias

    def get_zones(self):
        zone = Zone()
        zone.proto.type = ZoneType.ZT_COPPER
        return [zone]

    def get_enabled_layers(self):
        return [FRONT, BACK, BoardLayer.BL_F_SilkS]

    def get_layer_name(self, layer):
        return {FRONT: "F.Cu", BACK: "B.Cu"}.get(layer, "F.Silkscreen")

    def get_item_bounding_box(self, items):
        return [
            Box2.from_xywh(item.position.x - MM, item.position.y - MM // 2, 2 * MM, MM)
            for item in items
        ]

    def begin_commit(self):
        self.log.append("begin")

    def push_commit(self, commit, title):
        self.log.append(title)

    def drop_commit(self, commit):
        self.log.append("dropped")

    def create_items(self, items):
        self.new = list(items)
        return self.new

    def remove_items(self, items):
        for item in items:
            del self.tracks[item.id.value]

    def refill_zones(self, **_):
        self.log.append("fill")

    def save(self):
        self.saves += 1


def route(*points, **values):
    return Change((Route(**{"net": "A/B", "layer": "B.Cu", "points": points, **values}),))


def test_a_path_goes_from_a_pad_through_a_via():
    board = FakeBoard()
    applied = apply_change(
        board, route("U1.1", (13, 20), (13, 24, "F.Cu"), (15, 24), width=0.4, via_drill=0.3)
    )
    first, second, via, last = board.new
    assert [(t.start.x, t.end.x, t.layer, t.width) for t in (first, second, last)] == [
        (10 * MM, 13 * MM, BACK, 400_000),
        (13 * MM, 13 * MM, BACK, 400_000),
        (13 * MM, 15 * MM, FRONT, 400_000),
    ]
    assert (via.position.y, via.diameter, via.drill_diameter) == (24 * MM, 600_000, 300_000)
    assert {item.net.name for item in board.new} == {"A{slash}B"} and not via.is_free
    assert (applied.tracks, applied.vias, applied.length) == (3, 1, 9)
    # The fill is no part of the commit: KiCad does not see the items of an open commit.
    assert board.log == ["begin", "Route tracks", "fill"]


def test_a_single_via_keeps_its_net():
    board = FakeBoard()
    apply_change(board, route((13, 20, "F.Cu"), net="GND", via_diameter=1.5, via_drill=0.6))
    assert [type(item) for item in board.new] == [Via] and board.new[0].is_free


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (route("U1.1", (1, 1), net="X"), "no net 'X'"),
        (route("U9.1", (1, 1)), "no pad U9.1"),
        (route("U1.2", (1, 1)), "The pad U1.2 has the net GND, not A/B"),
        (
            route("U1.3", (1, 1), net="GND"),
            "2 pads have the name U1.3: give the place of one of them",
        ),
        (route("U1.1", (1, 1), layer="F.Cu"), "no copper on F.Cu"),
        (route((1, 1), (2, 2), layer="F.Silkscreen"), "no copper layer 'F.Silkscreen'"),
        (route((1, 1), (2, 2, "B.Cu")), "is on B.Cu already"),
        (route((1, 1), (2, 2, "F.Cu")), "no via_drill"),
        (route((1, 1), (1, 1)), "has no length"),
        (route((1, 1), (2,)), "is not a point"),
        (route((1, 1), (5000, 1)), "too far or too large"),
        (route((1, 1), (2, 1), width=0), "width of A/B must be more than 0"),
        (route((1, 1, "F.Cu"), via_diameter=0.5, via_drill=0.5), "has no copper"),
        (route((1, 1), (float("nan"), 1)), "is not a point"),
        (Change(removals=(Removal("GND"),)), "no copper to remove"),
    ],
)
def test_a_wrong_path_changes_nothing(change, message):
    board = FakeBoard()
    with pytest.raises(InputError, match=message):
        apply_change(board, change)
    assert board.log == []


def test_only_the_copper_of_the_net_in_the_region_goes():
    board = FakeBoard(
        track("in", "GND", (1, 1), (2, 2)),
        track("out", "GND", (1, 1), (9, 9)),
        track("other", "A{slash}B", (1, 1), (2, 2)),
        track("locked", "GND", (1, 1), (1, 2), locked=True),
    )
    applied = apply_change(board, Change(removals=(Removal("GND", Region(0, 0, 5, 5)),)))
    assert set(board.tracks) == {"out", "other", "locked"}
    assert (applied.removed, applied.locked) == (1, 1)


def wires():
    return FakeBoard(
        track("a", "GND", (1, 1), (5, 1)),
        track("b", "GND", (5, 1), (5, 9)),
        track("other", "A{slash}B", (3, 0), (3, 2)),
    )


@pytest.mark.parametrize(
    ("removal", "left"),
    [
        (Removal("GND", at=(3, 1.2)), {"b", "other"}),
        (Removal("GND", at=(5, 4)), {"a", "other"}),
        (Removal("A/B", at=(3, 1), layer="B.Cu"), {"a", "b"}),
        (Removal("GND", layer="B.Cu"), {"other"}),
    ],
)
def test_one_track_goes(removal, left):
    board = wires()
    apply_change(board, Change(removals=(removal,)))
    assert set(board.tracks) == left


def test_the_middle_of_a_via_gives_the_via_and_not_the_tracks_that_end_there():
    board = wires()
    via = Via()
    via.proto.id.value, via.proto.net.name = "via", "GND"
    via.position, via.diameter = Vector2.from_xy(5 * MM, MM), MM // 2
    board.vias.append(via)
    found = routing._items_to_remove(board, (Removal("GND", at=(5, 1)),))
    assert [item.id.value for item in found] == ["via"]


@pytest.mark.parametrize(
    ("removal", "message"),
    [
        (Removal("GND", at=(5, 1)), "More than one item of GND .*from 1, 1 to 5, 1"),
        (Removal("GND", at=(3, 1.3)), "no track and no via at"),
        (Removal("GND", at=(3, 1), layer="F.Cu"), "at .* on F.Cu"),
        (Removal("GND", layer="F.Silkscreen"), "no copper layer"),
    ],
)
def test_a_point_that_does_not_give_one_track(removal, message):
    board = wires()
    with pytest.raises(InputError, match=message):
        apply_change(board, Change(removals=(removal,)))
    assert len(board.tracks) == 3


def test_the_copper_has_boxes():
    board = FakeBoard(track("t", "GND", (3, 1), (1, 1)))
    board.pads.append(pad("", "", 30, 20, BoardLayer.BL_F_Paste))
    found = {item.name: item for item in read_copper(board)}
    assert "U1." not in found  # An opening of the solder paste.
    assert found["U1.1"].net == "A/B" and found["U1.1"].box == (9, 19.5, 11, 20.5)
    assert found["U1.2"].layers == ["F.Cu", "B.Cu"]
    assert found["Track"].box == (0.75, 0.75, 3.25, 1.25)
    assert found["Track"].touches(Region(3.2, 1.2, 1, 1))
    assert not found["Track"].touches(Region(3.3, 1, 1, 1))


def test_pads_that_share_an_id_have_their_own_boxes():
    """KiCad gives the box of one pad for all pads with its ID."""
    board = FakeBoard()
    for item in board.pads[2:]:
        item.proto.id.value = "copy"
    board.pads[3].proto.pad_stack.angle.value_degrees = 90
    board.get_item_bounding_box = lambda items: [Box2.from_xywh(0, 0, MM, MM) for _ in items]
    boxes = [item.box for item in read_copper(board) if item.name == "U1.3"]
    assert boxes[0] == (15, 19.5, 17, 20.5)
    assert boxes[1] == pytest.approx((17.5, 19, 18.5, 21))


def test_a_cut_net_is_found():
    old = Ratsnest([Connection("A", None, None)])
    new = Ratsnest([Connection("GND", None, None), Connection("GND", None, None)])
    assert cut_nets(old, new) == {"GND": 2}


def test_the_limit_of_the_drc_gives_a_warning():
    def many(rule):
        return CheckResult(
            [Violation("error", rule, "", "", (0, 0), ["Pad"], (str(n),)) for n in range(199)]
        )

    text = violations_text(many("clearance"), many("clearance"), [])
    assert text.startswith("⚠️ KiCad stops to count") and "clearance" in text
    assert "⚠️" not in violations_text(many("lib_footprint_issues"), CheckResult(), [])


@pytest.fixture
def opened(monkeypatch, tmp_path):
    file = tmp_path / "x.kicad_pcb"
    file.write_text("(kicad_pcb (version 20261217))", encoding="utf-8")
    state = SimpleNamespace(
        board=FakeBoard(), copy=FakeBoard(), in_window=False, file=str(file), after=CheckResult()
    )

    @contextmanager
    def open_board(project):
        yield OpenDocument(state.board, Source(state.in_window, document="board"))

    @contextmanager
    def copy_of(project, board):
        yield state.copy

    results = iter(["before", "after"])
    monkeypatch.setattr(board_edit, "open_board", open_board)
    monkeypatch.setattr(routing, "copy_of", copy_of)
    monkeypatch.setattr(
        routing,
        "check_board",
        lambda board: CheckResult() if next(results) == "before" else state.after,
    )
    monkeypatch.setattr(routing, "read_ratsnest", lambda board, result: Ratsnest([]))
    state.pictures = []

    def draw(board, layers, region, marks, labels):
        assert labels == "labels"
        state.pictures.append((board, layers, region, marks))
        return b"PNG"

    monkeypatch.setattr(routing, "draw_board", draw)
    monkeypatch.setattr(routing, "read_labels", lambda *_: "labels")
    return state


ROUTE = {"net": "A/B", "layer": "B.Cu", "points": ["U1.1", [13, 20]]}


async def test_a_good_path_is_saved(opened):
    text = await tools.route_tracks(opened.file, routes=[ROUTE])
    assert "✅ 1 new track (3.0 mm) and 0 new vias. Saved:" in text
    assert opened.board.saves == 1 and opened.copy.saves == 0


async def test_a_path_with_an_error_does_not_go_to_the_board(opened):
    opened.after = CheckResult(
        [Violation("error", "clearance", "", "", (1, 2), ["Zone [GND]", "Track"], ("z", "t"))]
    )
    text = await tools.route_tracks(opened.file, routes=[ROUTE])
    image, text = text
    assert image.data == b"PNG"
    assert "❌ Nothing changed: the change makes 1 new error" in text and "Zone [GND]" in text
    assert "1 of 1 error in a circle. Layer B.Cu, region [-6, -5, 14, 14]" in text
    board, layers, region, marks = opened.pictures[0]
    assert board is opened.copy and layers[0] == "B.Cu"
    assert marks.tracks == [((10, 20), (13, 20), 0.2)] and marks.errors == [(1, 2)]
    assert opened.copy.log and not opened.board.log and not opened.board.saves


async def test_a_warning_does_not_stop_the_path(opened):
    opened.after = CheckResult(
        [Violation("warning", "track_dangling", "", "", (1, 2), ["Track"], ("t",))]
    )
    opened.in_window = True
    text = await tools.route_tracks(opened.file, routes=[ROUTE])
    assert "in the open window of KiCad" in text and "track_dangling" in text
    assert opened.board.log and not opened.board.saves


async def test_a_test_changes_nothing(opened):
    text = await tools.route_tracks(opened.file, routes=[ROUTE], test_only=True)
    assert not opened.pictures
    assert "✅ The test is complete, with no new error: 1 new track" in text
    assert not opened.board.log


async def test_no_change_is_refused(opened):
    assert (await tools.route_tracks(opened.file)).startswith("❌ Give a path")
    text = await tools.route_tracks(opened.file, remove=[{"net": "GND", "region": [1, 2, 0, 3]}])
    assert "The region has 4 numbers" in text
