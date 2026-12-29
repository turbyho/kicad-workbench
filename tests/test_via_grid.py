"""Tests of the grid of vias between the planes (utils/via_grid.py, tools/via_grid.py)."""

import asyncio
import math
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import via_grid as tools
from kicad_workbench.utils import via_grid
from kicad_workbench.utils.board_picture import Region
from kicad_workbench.utils.board_reader import Copper
from kicad_workbench.utils.via_grid import (
    NoNewViaError,
    Raster,
    ViaGrid,
    pitch_for,
    plan_grid,
    try_grid,
)
from kicad_workbench.utils.violations import Violation

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import Net  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer, ZoneType  # noqa: E402

NM = 1_000_000
FRONT, BACK = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu


def rectangle(left, top, right, bottom):
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


def zone(net, layer, *lines):
    def nodes(line):
        points = [SimpleNamespace(x=round(x * NM), y=round(y * NM)) for x, y in line]
        return SimpleNamespace(nodes=[SimpleNamespace(point=point) for point in points])

    polygons = [SimpleNamespace(outline=nodes(line), holes=[]) for line in lines]
    return SimpleNamespace(
        type=ZoneType.ZT_COPPER, net=SimpleNamespace(name=net), filled_polygons={layer: polygons}
    )


class FakeBoard:
    def __init__(self, *zones):
        self.zones = zones

    def get_zones(self):
        return self.zones

    def get_nets(self):
        nets = []
        for name in ("GND", "RF"):
            nets.append(Net())
            nets[-1].proto.name = name
        return nets

    def get_netclass_for_nets(self, nets):
        return {
            net.name: SimpleNamespace(
                clearance=NM // 2 if net.name == "RF" else NM // 5,
                via_diameter=600_000,
                via_drill=300_000,
            )
            for net in nets
        }

    def get_layer_name(self, layer):
        return {FRONT: "F.Cu", BACK: "B.Cu"}[layer]


@pytest.fixture
def copper(monkeypatch):
    """The copper of the board. A test can add items."""
    items = []
    minimums = {"clearance": 0.0, "copper to hole": 0.25}
    monkeypatch.setattr(via_grid, "read_copper", lambda board: items)
    monkeypatch.setattr(
        via_grid, "read_info", lambda board: SimpleNamespace(minimums=minimums, stackup=[])
    )
    return items


def two_planes(*box):
    plane = rectangle(*(box or (0, 0, 20, 10)))
    return FakeBoard(zone("GND", FRONT, plane), zone("GND", BACK, plane))


def track(net, *places, width=0.2, name="Track"):
    xs, ys = zip(*places, strict=True)
    half = width / 2
    box = min(xs) - half, min(ys) - half, max(xs) + half, max(ys) + half
    return Copper(name, net, ["F.Cu"], list(places), "", box)


def distances(plan, x, y):
    return min(math.dist(place, (x, y)) for place in plan.places)


def test_the_pitch_is_a_part_of_the_wavelength():
    assert pitch_for(1575, 4.5) == pytest.approx(4.486, abs=0.001)


def test_the_planes_get_a_regular_grid(copper):
    plan = plan_grid(two_planes(), ViaGrid("GND", 4), [])
    # A via of 0.6 mm fits into the plane of 20 x 10 mm: 19.4 mm in 5 steps, 9.4 mm in 3 steps.
    assert len(plan.places) == 6 * 4
    assert plan.layers == ("F.Cu", "B.Cu") and plan.old == 0 and plan.before is None
    assert plan.after.distance < 4 / math.sqrt(2) + 0.1
    assert all(0.3 <= x <= 19.7 and 0.3 <= y <= 9.7 for x, y in plan.places)


def test_a_via_needs_the_plane_on_two_layers(copper):
    board = FakeBoard(
        zone("GND", FRONT, rectangle(0, 0, 20, 10)), zone("GND", BACK, rectangle(0, 0, 8, 10))
    )
    assert max(x for x, _ in plan_grid(board, ViaGrid("GND", 3), []).places) <= 7.75


def test_a_via_keeps_the_clearance_of_the_other_net(copper):
    copper.append(track("RF", (0, 5), (20, 5)))
    plan = plan_grid(two_planes(), ViaGrid("GND", 3), [])
    # Half of the track, the clearance of the class of RF, and the radius of the via.
    assert min(abs(y - 5) for _, y in plan.places) >= 0.1 + 0.5 + 0.3 - 0.01


def test_an_arc_is_not_a_straight_line(copper):
    middle = 10 + 4 * math.sin(math.pi / 4), 5 - 4 * math.cos(math.pi / 4)
    copper.append(track("RF", (10, 1), middle, (14, 5)))
    plan = plan_grid(two_planes(), ViaGrid("GND", 1.5), [])
    on_arc = [(x, y) for x, y in plan.places if x > 10 and y < 5]
    assert on_arc and min(abs(math.dist(p, (10, 5)) - 4) for p in on_arc) >= 0.9 - 0.01


def test_no_via_goes_into_a_pad_of_its_own_net(copper):
    copper.append(Copper("C1.2", "GND", ["F.Cu"], [(10, 5)], "2 x 2", (9, 4, 11, 6)))
    plan = plan_grid(two_planes(), ViaGrid("GND", 1), [])
    assert not [p for p in plan.places if 8.7 < p[0] < 11.3 and 4 < p[1] < 6]
    assert plan.old == 0  # An SMD pad connects no layers.


def test_the_connections_of_the_board_count(copper):
    first = plan_grid(two_planes(), ViaGrid("GND", 4), [])
    copper += [track("GND", place, width=0.6, name="Via") for place in first.places[:-1]]
    second = plan_grid(two_planes(), ViaGrid("GND", 4), [])
    assert len(second.places) == 1 and distances(second, *first.places[-1]) < 0.2
    assert second.before.distance > second.after.distance


def test_the_region_and_the_parts_to_avoid(copper):
    grid = ViaGrid("GND", 2, region=Region(5, 0, 10, 10), avoid=(Region(8, 0, 4, 10),))
    places = plan_grid(two_planes(), grid, []).places
    assert places and all(5 <= x <= 8 or 12 <= x <= 15 for x, _ in places)


def test_a_keepout_area_gets_no_via(copper):
    def area(left, vias):
        points = [SimpleNamespace(x=x * NM, y=y * NM) for x, y in rectangle(left, 0, left + 5, 10)]
        nodes = [SimpleNamespace(point=point) for point in points]
        settings = SimpleNamespace(rule_area_settings=SimpleNamespace(keepout_vias=vias))
        outline = SimpleNamespace(outline=SimpleNamespace(nodes=nodes))
        return SimpleNamespace(type=ZoneType.ZT_RULE_AREA, outline=outline, proto=settings)

    board = two_planes()
    board.zones += (area(0, False), area(10, True))
    places = plan_grid(board, ViaGrid("GND", 2), []).places
    assert [x for x, _ in places if x < 5]
    assert not [x for x, _ in places if 9.75 < x < 15.25]


def test_the_line_between_a_hole_and_the_outline_is_not_an_edge(copper):
    line = [(0, 0), (20, 0), (20, 10), (0, 10), (0, 5)]
    line += [(9, 5), (9, 4), (11, 4), (11, 6), (9, 6), (9, 5), (0, 5)]
    board = FakeBoard(zone("GND", FRONT, line), zone("GND", BACK, line))
    places = plan_grid(board, ViaGrid("GND", 1), []).places
    assert [p for p in places if p[0] < 8 and abs(p[1] - 5) < 0.3]
    assert not [p for p in places if 8.75 < p[0] < 11.25 and 3.75 < p[1] < 6.25]


@pytest.mark.parametrize(
    ("grid", "message"),
    [
        (ViaGrid("VCC", 4), "no net 'VCC'"),
        (ViaGrid("RF", 4), "filled zone on two copper layers"),
        (ViaGrid("GND", 0.7), "no room for vias"),
        (ViaGrid("GND", 4, 0.3), "is not possible"),
    ],
)
def test_a_wrong_input(copper, grid, message):
    with pytest.raises(InputError, match=message):
        plan_grid(two_planes(), grid, [])


def test_the_raster_finds_the_nearest_square():
    raster = Raster((0, 0, 10, 10))
    bits = raster.discs([(2, 2), (8, 8)], 0.2)
    x, y = raster.nearest(bits, (7, 7), 3)
    assert math.dist((x, y), (7.9, 7.9)) < 0.1
    assert raster.nearest(bits, (5, 5), 2) is None


def test_a_via_with_an_error_gets_a_different_place(copper, monkeypatch):
    """KiCad refuses the vias in a keepout area: the next plan has none there."""
    tried = []

    def try_change(project, opened, apply):
        applied = apply(two_planes())
        bad = [item for item in applied.items if item.position.x > 15 * NM]
        tried.append(len(bad))
        errors = [Violation("error", "x", "", "", (0, 0), [], (item.id.value,)) for item in bad]
        return SimpleNamespace(applied=applied, errors=errors)

    def apply_change(board, change):
        items = [
            SimpleNamespace(
                id=SimpleNamespace(value=str(number)),
                position=SimpleNamespace(x=route.points[0][0] * NM, y=route.points[0][1] * NM),
            )
            for number, route in enumerate(change.routes)
        ]
        return SimpleNamespace(items=items)

    monkeypatch.setattr(via_grid, "try_change", try_change)
    monkeypatch.setattr(via_grid, "apply_change", apply_change)
    try_grid(None, None, ViaGrid("GND", 4))
    assert len(tried) == via_grid.ATTEMPTS and tried[0]


def test_a_board_with_sufficient_vias_needs_no_change(copper, monkeypatch):
    places = plan_grid(two_planes(), ViaGrid("GND", 4), []).places
    copper += [track("GND", place, width=0.6, name="Via") for place in places]
    monkeypatch.setattr(via_grid, "try_change", lambda project, opened, apply: apply(two_planes()))
    with pytest.raises(NoNewViaError, match="No new via is necessary"):
        try_grid(None, None, ViaGrid("GND", 4))


@pytest.mark.parametrize("values", [{}, {"pitch": 3, "frequency_mhz": 100}, {"pitch": -1}])
def test_the_tool_needs_the_frequency_or_the_pitch(values):
    answer = asyncio.run(tools.add_stitching_vias("x", **values))
    assert "Give the frequency or the pitch" in answer
