"""Tests of the read tools of the board (tools/board.py, utils/board_reader.py)."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.tools import board as tools
from kicad_workbench.utils.board_reader import BoardInfo, StackupLayer, number, read_nets
from kicad_workbench.utils.session import OpenDocument, Source

pytest.importorskip("kipy")

from kipy.board_types import FootprintInstance, Net, Pad, Track, Via, Zone  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer, ZoneType  # noqa: E402

FRONT, INNER, BACK = BoardLayer.BL_F_Cu, BoardLayer.BL_In1_Cu, BoardLayer.BL_B_Cu


def footprint(key, reference, layer=FRONT, **attributes):
    item = FootprintInstance()
    item.proto.id.value = key
    item.proto.layer = layer
    item.proto.position.x_nm, item.proto.position.y_nm = 10_500_000, 20_000_000
    item.proto.orientation.value_degrees = 90
    item.proto.reference_field.text.text.text = reference
    item.proto.value_field.text.text.text = "10k"
    for name, value in attributes.items():
        setattr(item.proto.attributes, name, value)
    return item


def pad(parent, name, net):
    item = Pad()
    item.proto.parent.value = parent
    item.proto.number = name
    item.proto.net.name = net
    (layer,) = item.proto.pad_stack.copper_layers
    layer.size.x_nm, layer.size.y_nm = 400_000, 600_000
    item.proto.pad_stack.layers.append(FRONT)
    return item


def track(net, length, layer):
    item = Track()
    item.proto.net.name = net
    item.proto.end.x_nm = length
    item.proto.width.value_nm = 150_000
    item.proto.layer = layer
    return item


def zone(net, kind, *layers):
    item = Zone()
    item.proto.type = kind
    item.proto.copper_settings.net.name = net
    item.proto.layers.extend(layers)
    return item


class FakeBoard:
    def __init__(self):
        self.footprints = [
            footprint("b", "R10", BACK, do_not_populate=True, not_in_schematic=True),
            footprint("a", "R2"),
            footprint("c", ""),
        ]
        self.pads = [pad("a", "2", "GND"), pad("a", "1", "EN"), pad("b", "1", "EN")]
        via = Via()
        via.proto.net.name = "EN"
        self.vias = [via]
        self.tracks = [track("EN", 2_000_000, BACK), track("EN", 500_000, FRONT)]
        self.zones = [
            zone("GND", ZoneType.ZT_COPPER, BACK, INNER),
            zone("EN", ZoneType.ZT_TEARDROP, FRONT),
        ]

    def get_nets(self):
        nets = [Net(), Net(), Net()]
        nets[0].proto.name, nets[1].proto.name = "GND", "EN"
        return nets

    def get_netclass_for_nets(self, nets):
        def net_class(name, *parts):
            return SimpleNamespace(name=name, proto=SimpleNamespace(constituents=parts))

        return {"GND": net_class("Default"), "EN": net_class("Effective", "Fast", "Default")}

    def get_enabled_layers(self):
        return [FRONT, INNER, BACK]

    def get_layer_name(self, layer):
        return {FRONT: "F.Cu", INNER: "In1.Cu", BACK: "B.Cu"}[layer]

    def get_footprints(self):
        return self.footprints

    def get_pads(self):
        return self.pads

    def get_tracks(self):
        return self.tracks

    def get_vias(self):
        return self.vias

    def get_zones(self):
        return self.zones


@pytest.fixture
def board(monkeypatch):
    fake = FakeBoard()

    @contextmanager
    def open_board(project):
        yield OpenDocument(fake, Source(False, document="board"))

    monkeypatch.setattr(tools, "open_board", open_board)
    monkeypatch.setattr(
        tools, "find_board", lambda project: SimpleNamespace(board=Path("x/demo.kicad_pcb"))
    )
    return fake


def test_a_number_has_no_zeros_at_its_end():
    assert [number(v) for v in (1.5, 100.0, 0.12345, -0.00001)] == ["1.5", "100", "0.1235", "0"]


async def test_the_footprints(board):
    text = await tools.list_footprints("x")
    assert text.startswith("# demo.kicad_pcb\n\nSource: the files on the disk (no window of KiCad")
    assert "has the board open)" in text and "3 footprints." in text
    assert text.index("| R2 |") < text.index("| R10 |")
    assert "| back | 10.5 | 20 | 90 | DNP, not in schematic |" in text
    text = await tools.list_footprints("x", "back")
    assert "3 footprints, 1 with a match" in text and "| R2 |" not in text


async def test_one_footprint_with_its_pads(board):
    text = await tools.get_footprint("x", "r2")
    assert "- Position in mm: front, X 10.5, Y 20, rotation 90" in text and "2 pads." in text
    assert "| 1 | EN | 0 | 0 | 0.4 x 0.6 |  | F.Cu |\n| 2 | GND |" in text
    for reference in ("R1", " "):
        assert "❌ The board has no footprint" in await tools.get_footprint("x", reference)


async def test_all_footprints_with_the_same_reference(board):
    board.footprints.append(footprint("d", "R2", BACK))
    text = await tools.get_footprint("x", "R2")
    assert text.count("## R2") == 2 and "2 pads." in text and "0 pads." in text


def test_the_copper_of_the_nets(board):
    enable, ground = read_nets(board)
    assert (enable.name, enable.net_class, enable.pads, enable.vias) == (
        "EN",
        "Fast, Default",
        2,
        1,
    )
    assert (enable.tracks, enable.length, enable.widths) == (2, 2.5, {0.15})
    assert enable.layers == ["F.Cu", "B.Cu"] and enable.zone_layers == []  # No teardrop.
    assert ground.zone_layers == ["In1.Cu", "B.Cu"] and ground.tracks == 0


def test_the_name_of_a_net_is_the_one_of_the_editors(board):
    board.pads[0].proto.net.name = board.tracks[0].proto.net.name = "A{slash}B"
    net = Net()
    net.proto.name = "A{slash}B"
    board.get_nets = lambda: [net]
    (found,) = read_nets(board)
    assert (found.name, found.pads, found.tracks, found.layers) == ("A/B", 1, 1, ["B.Cu"])


async def test_a_net_is_found_by_its_name_and_its_pads(board):
    text = await tools.list_board_nets("x")
    assert "| EN | Fast, Default | 2 | 2 | 2.5 | 0.15 | F.Cu, B.Cu | 1 |  |" in text
    for match in ("e*", "R2.2", "R10"):
        assert "2 nets, 1 with a match" in await tools.list_board_nets("x", match)
    assert "2 nets.\n" in await tools.list_board_nets("x", "R2")
    assert "No match in 2 nets." in await tools.list_board_nets("x", "Default")


async def test_the_general_data(board, monkeypatch):
    numbers = {"front": 1, "back": 2, "total": 3}
    names = ("width", "height", "area", "board_thickness", "min_track_width")
    values = dict.fromkeys((*names, "min_track_clearance", "min_drill_diameter"), "1,5000 mm")
    info = BoardInfo(
        statistics={
            "board": {"has_outline": True, **values},
            "components": dict.fromkeys(("smd", "tht", "unspecified", "total"), numbers),
            "pads": dict.fromkeys(("smd", "through_hole", "npth", "connector"), 4),
            "vias": {"through": 5, "micro": 0},
        },
        copper_layers=["F.Cu", "B.Cu"],
        stackup=[StackupLayer("", "dielectric", 1.51, "FR4", 4.5)],
        minimums={"clearance": 0.15},
        custom_rules="CRS_INVALID",
        nets=2,
        tracks=2,
        zones=1,
        rule_areas=0,
        variants={"Lite": "No GPS"},
        title_block={"title": "", "revision": "1.2", "comment 2": "Test"},
    )
    monkeypatch.setattr(tools, "read_info", lambda api: info)
    monkeypatch.setattr(tools, "shape_text", lambda api: "- Outline: a circle")
    text = await tools.get_board_info("x")
    assert "- Title block: revision '1.2', comment 2 'Test'\n" in text
    assert "- Size: 1.5000 mm x 1.5000 mm" in text and "- Vias: 5 through\n" in text
    assert "## Shape\n\n- Outline: a circle\n\n## Stackup" in text
    assert "⚠️ The custom rules have an error" in text and "Lite (No GPS)" in text
    assert "| - | dielectric | 1.51 | FR4 | 4.5 |" in text
    info.statistics["board"] |= {"has_outline": False, "min_track_width": None}
    text = await tools.get_board_info("x")
    assert "⚠️ The board has no closed outline" in text and "the smallest width none" in text
