"""Tests of the names of the layers."""

from types import SimpleNamespace

from kipy.proto.board.board_types_pb2 import BoardLayer

from kicad_workbench.utils.layers import LayerNames, copper_layers

FRONT, BACK, SILK = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu, BoardLayer.BL_F_SilkS


def board(**names):
    shown = {FRONT: "Top_layer", BACK: "F.Cu" if names else "B.Cu", SILK: "F.Silkscreen"}
    return SimpleNamespace(get_enabled_layers=lambda: list(shown), get_layer_name=shown.get)


def test_a_layer_has_its_own_and_its_standard_name():
    layers = LayerNames(board())
    assert layers["Top_layer"] == layers["F.Cu"] == FRONT
    assert layers["F.SilkS"] == layers["F.Silkscreen"] == SILK
    assert "In1.Cu" not in layers and list(layers) == ["Top_layer", "B.Cu", "F.Silkscreen"]


def test_the_name_of_the_user_has_priority():
    assert LayerNames(board(odd=True))["F.Cu"] == BACK


def test_the_copper_layers():
    assert list(copper_layers(board())) == ["Top_layer", "B.Cu"]
    assert "F.Silkscreen" not in copper_layers(board())
