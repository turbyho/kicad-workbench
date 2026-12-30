"""Tests of the PDF files of a board: the layers, and the references of an assembly drawing."""

from types import SimpleNamespace

import pytest

pytest.importorskip("kipy.board_jobs", reason="needs kicad-python for KiCad 11")

from kipy.board_types import BoardText, FootprintInstance, Pad  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer as Layer  # noqa: E402

from kicad_workbench.utils.board_pdf import (  # noqa: E402
    Page,
    _add_references,
    has_reference,
    layers_to_show,
)

MM = 1_000_000


def footprint(name, pads, text="", side=Layer.BL_F_Cu, in_bom=True):
    item = FootprintInstance()
    item.proto.id.value, item.proto.layer = f"id-{name}", side
    item.reference_field.text.value = name
    item.reference_field.layer, item.reference_field.visible = Layer.BL_F_SilkS, True
    item.attributes.exclude_from_bill_of_materials = not in_bom
    for x, y, width, height in pads:
        pad = Pad()
        pad.proto.position.x_nm, pad.proto.position.y_nm = int(x * MM), int(y * MM)
        size = pad.proto.pad_stack.copper_layers.add().size
        size.x_nm, size.y_nm = int(width * MM), int(height * MM)
        item.definition.add_item(pad)
    if text:
        drawn = BoardText()
        drawn.value, drawn.layer = text, Layer.BL_F_Fab
        item.definition.add_item(drawn)
    return item


class FakeBoard:
    def __init__(self, *footprints):
        self.footprints, self.updated = footprints, []

    def get_footprints(self):
        return list(self.footprints)

    def begin_commit(self):
        return "commit"

    def push_commit(self, commit, title):
        pass

    def update_items(self, items):
        self.updated += items


def test_the_layers_go_from_the_front_to_the_back():
    enabled = [Layer.BL_B_Cu, Layer.BL_In2_Cu, Layer.BL_F_Cu, Layer.BL_In1_Cu]
    enabled += [Layer.BL_F_Fab, Layer.BL_B_SilkS, Layer.BL_Edge_Cuts, Layer.BL_F_SilkS]
    names = [
        Layer.Name(i) for i in layers_to_show(SimpleNamespace(get_enabled_layers=lambda: enabled))
    ]
    assert " ".join(names) == "BL_F_Cu BL_In1_Cu BL_In2_Cu BL_B_Cu BL_F_SilkS BL_B_SilkS"


@pytest.mark.parametrize(("text", "found"), [("${REFERENCE}", True), ("R1", True), ("K", False)])
def test_the_reference_on_the_fabrication_layer(text, found):
    item = footprint("R1", [(0, 0, 1, 1)], text)
    assert has_reference(item, Layer.BL_F_Fab) is found
    assert not has_reference(item, Layer.BL_B_Fab)
    assert has_reference(item, Layer.BL_F_SilkS)


def test_only_a_component_with_no_reference_gets_one():
    board = FakeBoard(
        footprint("R1", [(-1, 0, 1, 1), (1, 0, 1, 1)]),
        footprint("R2", [(0, 0, 1, 1)], "${REFERENCE}"),
        footprint("LOGO", []),
        footprint("H1", [(0, 0, 3, 3)], in_bom=False),
        footprint("C100", [(2, -1, 0.5, 0.5), (2, 1, 0.5, 0.5)], side=Layer.BL_B_Cu),
    )
    assert _add_references(board) == {"id-R1", "id-C100"}
    first, second = (item.reference_field for item in board.updated)
    assert (first.layer, first.text.position.x, first.text.attributes.angle) == (
        Layer.BL_F_Fab,
        0,
        0,
    )
    assert first.text.attributes.size.x == 0.7 * MM and not first.text.attributes.mirrored
    assert (second.layer, second.text.position.x, second.text.position.y) == (
        Layer.BL_B_Fab,
        2 * MM,
        0,
    )
    assert second.text.attributes.angle == 90 and second.text.attributes.mirrored
    assert second.text.attributes.size.x == 0.35 * MM


TITLE = (179, 165, 287, 200)  # The title block of KiCad on a page A4.


@pytest.mark.parametrize(
    ("size", "scale"),
    [
        ((50, 70), 58 / 35),  # Above the title block: it starts 60 mm below the middle.
        ((20, 90), 0.8 * 210 / 90),  # On its left side: the full size of KiCad.
        ((100, 40), 0.8 * 297 / 100),  # A low board does not come down to the title block.
        ((400, 300), 58 / 150),
        ((10, 116), 0.8 * 210 / 116),
    ],
)
def test_a_drawing_does_not_come_to_the_title_block(size, scale):
    page = Page(297, 210, (TITLE,), (0, 0, *size))
    assert page.scale() == pytest.approx(scale)
    width, height = (value * page.scale() / 2 for value in size)
    assert 148.5 + width <= TITLE[0] or 105 + height <= TITLE[1]


def test_the_scale_with_other_drawing_sheets():
    board = (0, 0, 50, 70)
    assert Page(297, 210, (), board).scale() == pytest.approx(2.4)
    assert Page(297, 210, ((100, 80, 200, 130),), board).scale() == pytest.approx(2.4)
    assert Page(297, 210, ((10, 10, 287, 40),), board).scale() == pytest.approx(63 / 35)
    assert Page(297, 210, (TITLE,), (0, 0, 60, 116)).scale() == 0.999  # Not 1: see Page.scale.


def test_the_title_block_hides_a_part_of_the_board():
    assert Page(297, 210, (TITLE,), (100, 100, 180, 170)).covered()
    assert not Page(297, 210, (TITLE,), (100, 100, 178, 170)).covered()
