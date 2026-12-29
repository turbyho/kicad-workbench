"""Tests of the grid and the names in the picture of a board."""

import re
from types import SimpleNamespace

import pytest

from kicad_workbench.utils import board_labels, board_picture
from kicad_workbench.utils.board_labels import make_labels
from kicad_workbench.utils.board_picture import Region, draw_board, read_labels
from kicad_workbench.utils.board_reader import Copper

pytest.importorskip("kipy")

from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402

LAYERS = {BoardLayer.BL_F_Cu: "F.Cu", BoardLayer.BL_B_Cu: "B.Cu", BoardLayer.BL_F_Mask: "F.Mask"}
SVG = '<svg width="9mm" height="9mm" viewBox="0 0 9 9"></svg>'


def pad(name, net, x, y, width=2.0, height=1.0, layer="F.Cu"):
    box = x - width / 2, y - height / 2, x + width / 2, y + height / 2
    return Copper(name, net, [layer], [(x, y)], "", box)


def track(net, start, end, layer="F.Cu"):
    (left, right), (top, bottom) = (sorted(pair) for pair in zip(start, end, strict=True))
    return Copper("Track", net, [layer], [start, end], "0.2", (left, top, right, bottom))


class FakeBoard:
    nets = ["GND", "/cpu/A{slash}B", "unconnected-(U1-X-Pad3)", "Net-(R1-~{A}{slash}C)"]

    def get_nets(self):
        return [SimpleNamespace(name=name) for name in self.nets]

    def get_enabled_layers(self):
        return list(LAYERS)

    def get_layer_name(self, layer):
        return LAYERS[layer]


class FakeKicad:
    """Each text is one line with a width of 0.8 for each character. Its height tells the text."""

    def __init__(self):
        self.words = []

    def get_text_as_shapes(self, texts):
        self.words = [text.value for text in texts]
        compounds = []
        for index, word in enumerate(self.words):
            half, y = len(word) * 400_000, index * 1_000
            ends = (SimpleNamespace(x=side, y=y) for side in (-half, half))
            line = SimpleNamespace(**dict(zip(("start", "end"), ends, strict=True)))
            compounds.append(SimpleNamespace(shapes=[line]))
        return compounds


@pytest.fixture
def make(monkeypatch):
    def make(copper, region=Region(100, 50, 30, 30), layers=(BoardLayer.BL_F_Cu,)):  # noqa: B008
        monkeypatch.setattr(board_labels, "read_copper", lambda board: copper)
        kicad = FakeKicad()
        labels = make_labels(FakeBoard(), kicad, list(layers), region, 1500)
        found = {}
        lines = r'translate\((\S+) (\S+)\) rotate\((\S+)\) scale\((\S+)\)" d="M\S+ (\S+?)L'
        for x, y, angle, size, height in re.findall(lines, labels.svg):
            word = kicad.words[round(float(height) * 1000)]
            found[word] = tuple(float(value) for value in (x, y, angle, size))
        return labels, found

    return make


def test_a_pad_has_its_number_and_the_short_name_of_its_net(make):
    labels, texts = make(
        [
            pad("U1.1", "GND", 110, 60),
            pad("U1.2", "/cpu/A/B", 110, 64),
            pad("U1.3", "unconnected-(U1-X-Pad3)", 110, 68),
            pad("U1.4", "Net-(R1-~{A}/C)", 110, 72),
            pad("U1.5", "GND", 120, 60, layer="B.Cu"),
        ]
    )
    assert texts["1 GND"][:3] == (110, 60, 0)
    assert {"2 A/B", "3", "4 Net-(R1-~{A}/C)"} <= set(texts)
    assert "5 GND" not in texts
    assert (labels.no_text, labels.only_number) == (0, 0)


def test_the_solder_mask_shows_the_pads(make):
    _, texts = make([pad("U1.1", "GND", 110, 60)], layers=[BoardLayer.BL_F_Mask])
    assert "1 GND" in texts


def test_a_text_covers_no_other_pad(make):
    """The pads are high and near: the texts stand. A text with no place is only the number."""
    row = [pad(f"U1.{i}", "GND", 110 + i, 60, 0.6, 2) for i in range(3)]
    labels, texts = make(row)
    assert texts["1 GND"][:3] == (111, 60, -90)
    assert labels.only_number == 0
    closed = [pad("R1.1", "GND", 110, 60, 1, 1)]
    closed += [
        pad(f"R2.{i + 5}", "", x, y, 1, 1)
        for i, (x, y) in enumerate([(108.9, 60), (111.1, 60), (110, 58.9), (110, 61.1)])
    ]
    labels, texts = make(closed)
    assert "1 GND" not in texts and texts["1"][:2] == (110, 60)
    assert labels.only_number == 1


def test_a_pad_with_two_shapes_has_one_text(make):
    hole = pad("H1.1", "GND", 110, 60, 2, 2)
    labels, texts = make([hole, pad("H1.1", "GND", 110, 60, 4, 4), pad("H1.1", "GND", 120, 60)])
    assert "1 GND" in texts and labels.only_number == 0
    # A text has two paths: its dark edge and its white lines.
    assert labels.svg.count("translate(110.0000 60.0000)") == 2
    assert labels.svg.count("translate(120.0000 60.0000)") == 2


def test_a_small_pad_has_no_text(make):
    labels, texts = make([pad("U1.1", "GND", 110, 60, 0.2, 0.2)])
    assert labels.no_text == 1 and not any("GND" in text for text in texts)


def test_a_text_does_not_go_out_of_the_region(make):
    _, texts = make([pad("U1.1", "Net-(R1-~{A}/C)", 101, 60), pad("U1.2", "GND", 99.5, 70)])
    x, _, angle, size = texts["1 Net-(R1-~{A}/C)"]
    assert angle == 0 and x - len("1 Net-(R1-~{A}/C)") * 0.4 * size >= 100
    assert "2 GND" not in texts


def test_the_longest_track_has_the_name_of_the_net(make):
    _, texts = make(
        [
            track("GND", (105, 55), (105, 60)),
            track("GND", (110, 55), (120, 65)),
            track("/cpu/A/B", (110, 75), (110.5, 75)),
            track("GND", (90, 70), (99, 70)),
        ]
    )
    assert texts["GND"][:3] == (115, 60, 45)
    assert "A/B" not in texts


def test_only_the_visible_part_of_a_track_gets_the_name(make):
    _, texts = make([track("GND", (60, 60), (110, 60))])
    assert texts["GND"][:3] == (105, 60, 0)


def test_the_grid_has_the_coordinates_of_the_board(make):
    labels, texts = make([])
    x, y, _, size = texts["110"]
    assert x == 110 and 50 - labels.top < y < 50
    x, y, _, _ = texts["60"]
    assert y == 60 and x < 100
    assert "M110 50V80" in labels.svg.replace(".0", "")
    # A coordinate at the edge that has no room is not there.
    assert "130" not in texts and size > 0


def test_a_narrow_region_has_the_coordinates_of_its_rows(make):
    _, texts = make([], region=Region(100.5, 50, 5, 30))
    assert {"52", "60", "78"} <= set(texts)


def test_the_picture_has_the_space_for_the_coordinates(monkeypatch):
    drawn = []
    monkeypatch.setattr(board_picture, "_plot", lambda board, layers: SVG)
    monkeypatch.setattr(board_picture, "svg_to_png", drawn.append)
    monkeypatch.setattr(board_labels, "read_copper", lambda board: [])
    region = Region(100, 50, 30, 20)
    labels = read_labels(FakeBoard(), FakeKicad(), ["F.Cu"], region)
    draw_board(FakeBoard(), ["F.Cu"], region, labels=labels)
    width, left, top, shown = re.search(
        r'width="(\d+)" height="\d+" viewBox="(\S+) (\S+) (\S+) ', drawn[0]
    ).groups()
    assert width == "1500"
    assert (float(left), float(top)) == (100 - labels.left, 50 - labels.top)
    assert float(shown) == 30 + labels.left
    assert drawn[0].endswith("</svg></svg>")
