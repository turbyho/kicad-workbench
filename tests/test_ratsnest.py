"""Tests of the ratsnest and the picture of a board."""

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils import board_picture
from kicad_workbench.utils.board_picture import Marks, Region, draw_board, region_around
from kicad_workbench.utils.ratsnest import Connection, Ratsnest, read_ratsnest
from kicad_workbench.utils.violations import CheckResult, Violation

pytest.importorskip("kipy")

from kipy.board_types import Pad, Track, Zone  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402

SVG = """<svg width="9.0000mm" height="9.0000mm" viewBox="1.0000 1.0000 9.0000 9.0000">
<rect x="4" y="4" width="2" height="2" fill="#ff0000"/></svg>"""


class FakeBoard:
    def get_pads(self):
        pad = Pad()
        pad.proto.id.value, pad.proto.net.name = "p", "A{slash}B"
        return [pad]

    def get_tracks(self):
        track = Track()
        track.proto.id.value = "t"
        track.proto.start.x_nm, track.proto.end.x_nm = 9_000_000, 3_000_000
        return [track]

    def get_vias(self):
        return []

    def get_zones(self):
        zone = Zone()
        zone.proto.id.value = "z"
        zone.proto.copper_settings.net.name = "GND"
        return [zone]

    def get_enabled_layers(self):
        return [BoardLayer.BL_F_Cu, BoardLayer.BL_Edge_Cuts]

    def get_layer_name(self, layer):
        return {BoardLayer.BL_F_Cu: "top"}.get(layer, "Edge.Cuts")


def missing(*ids):
    return Violation("error", "unconnected_items", "", "", (0, 0), list(ids), ids)


def test_a_connection_has_the_nearest_ends():
    result = CheckResult([missing("p", "t"), missing("z", "p"), missing("p")])
    track, zone = read_ratsnest(FakeBoard(), result).connections
    assert (track.net, track.start, track.end, track.length) == ("A/B", (0, 0), (3, 0), 3)
    assert (zone.net, zone.start, zone.length) == ("A/B", None, 0)


def test_only_two_nets_cross():
    cross = Connection("A", (0, 0), (2, 2)), Connection("B", (0, 2), (2, 0))
    ratsnest = Ratsnest([*cross, Connection("A", (0, 2), (2, 0)), Connection("C", None, None)])
    assert ratsnest.crossings() == [cross]
    touch = [Connection("A", (0, 0), (2, 0)), Connection("B", (2, 0), (2, 2))]
    assert Ratsnest(touch).crossings() == []


def test_the_default_layers_have_the_names_of_the_user():
    assert board_picture.default_layers(FakeBoard(), "front") == ["top", "Edge.Cuts"]


def test_the_picture_has_the_proportions_of_the_region(monkeypatch):
    pytest.importorskip("resvg_py")
    monkeypatch.setattr(board_picture, "_plot", lambda board, layers: SVG)
    lines = Ratsnest([Connection("A", (0, 0), (2, 2)), Connection("A", None, None)])
    png = draw_board(FakeBoard(), ["top"], Region(0, 0, 10, 5), lines)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert [int.from_bytes(png[i : i + 4], "big") for i in (16, 20)] == [1500, 750]


def test_a_wrong_layer_or_region_is_refused(monkeypatch):
    monkeypatch.setattr(board_picture, "_plot", lambda board, layers: SVG)
    with pytest.raises(InputError, match="no layer F.Cu. Its layers: top, Edge.Cuts"):
        draw_board(FakeBoard(), ["F.Cu"], Region(0, 0, 10, 5), None)
    with pytest.raises(InputError, match="a width and a height"):
        draw_board(FakeBoard(), ["top"], Region(0, 0, 10, 0), None)


def test_the_errors_near_the_first_one_are_in_the_picture():
    region, shown = region_around([(100, 50), (120, 60), (200, 50), (130, 50)])
    assert shown == [(100, 50), (120, 60)]
    assert region == Region(96, 46, 28, 18)
    assert region_around([(100, 50)])[0] == Region(93, 43, 14, 14)


def test_the_marks_are_above_the_layers(monkeypatch):
    pytest.importorskip("resvg_py")
    drawn = []
    monkeypatch.setattr(board_picture, "_plot", lambda board, layers: SVG)
    monkeypatch.setattr(board_picture, "svg_to_png", drawn.append)
    marks = Marks([((1, 1), (2, 1), 0.5)], [((2, 1), 1.5)], [(2, 1)])
    draw_board(FakeBoard(), ["top"], Region(0, 0, 10, 5), marks=marks)
    layers, copper = drawn[0].split("</g>")[0].split('<g stroke="#ffe000"')
    assert "<rect" in layers
    assert copper.count("<line") == 2 and 'stroke-width="1.5000"' in copper
    assert '<circle cx="2.0000" cy="1.0000"' in drawn[0]
