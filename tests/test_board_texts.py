"""Tests of the texts of a board (utils/board_texts.py, tools/board_texts.py)."""

import asyncio
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board_texts as tools
from kicad_workbench.utils.board_picture import Region
from kicad_workbench.utils.board_texts import TextChange, TextStyle, apply_texts, read_texts

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import BoardText, FootprintInstance  # noqa: E402
from kipy.common_types import TextAttributes  # noqa: E402
from kipy.geometry import Box2, Vector2  # noqa: E402
from kipy.proto.board.board_pb2 import BoardLayerClass  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment  # noqa: E402

NM = 1_000_000
NAMES = {
    BoardLayer.BL_F_Cu: "Top",
    BoardLayer.BL_F_SilkS: "F.Silkscreen",
    BoardLayer.BL_B_SilkS: "B.Silkscreen",
    BoardLayer.BL_Edge_Cuts: "Edge.Cuts",
}


def style(text, value, x, y, angle=0, layer=BoardLayer.BL_F_SilkS):
    text.text.text, text.layer = value, layer
    text.text.position.x_nm, text.text.position.y_nm = round(x * NM), round(y * NM)
    attributes = text.text.attributes
    attributes.angle.value_degrees = angle
    attributes.size.x_nm = attributes.size.y_nm = NM
    attributes.stroke_width.value_nm = 150_000
    attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER


def footprint(reference, x, y, rotation=0, text=(0, -2), angle=0, key=""):
    item = FootprintInstance()
    item.proto.id.value = key or f"id-{reference}"
    item.proto.position.x_nm, item.proto.position.y_nm = x * NM, y * NM
    item.proto.orientation.value_degrees = rotation
    for field, name, value in (
        (item.proto.reference_field, "Reference", reference),
        (item.proto.value_field, "Value", "100nF"),
    ):
        field.name, field.visible = name, name == "Reference"
        style(field.text, value, *text, angle)
        field.text.id.value = f"{item.id.value}-{name}"
        field.text.text.attributes.keep_upright = True
    return item


def free(key, value, x, y, layer=BoardLayer.BL_F_SilkS):
    text = BoardText()
    text.proto.id.value = key
    style(text.proto, value, x, y, layer=layer)
    return text


class FakeBoard:
    """A board with footprints and free texts. The box of a text is 2 x 1 mm around its anchor."""

    def __init__(self, footprints=(), texts=()):
        self.footprints, self.texts = list(footprints), list(texts)
        self.updated, self.commits = [], []

    def get_footprints(self):
        return self.footprints

    def get_text(self):
        return self.texts

    def get_enabled_layers(self):
        return list(NAMES)

    def get_layer_name(self, layer):
        return NAMES[layer]

    def get_item_bounding_box(self, items):
        half = Vector2.from_xy(NM, NM // 2)
        return [
            Box2.from_pos_size(item.position - half, Vector2.from_xy(2 * NM, NM)) for item in items
        ]

    def get_graphics_defaults(self):
        text = TextAttributes()
        text.size, text.stroke_width = Vector2.from_xy(2 * NM, 2 * NM), 100_000
        return {
            kind: SimpleNamespace(text=text)
            for kind in (BoardLayerClass.BLC_SILKSCREEN, BoardLayerClass.BLC_OTHER)
        }

    def begin_commit(self):
        return "commit"

    def push_commit(self, commit, title):
        self.commits.append(title)

    def drop_commit(self, commit):
        self.commits.append("dropped")

    def update_items(self, items):
        self.updated += [item.id.value for item in items]

    def remove_items(self, items):
        gone = {item.id.value for item in items}
        self.texts = [text for text in self.texts if text.id.value not in gone]

    def create_items(self, items):
        for number, item in enumerate(items):
            item.proto.id.value = f"new{number:05}-0000"
        self.texts += items
        return items


def by_key(board):
    return {text.key: text for text in read_texts(board) if text.key}


def test_the_place_of_a_field_is_its_place_on_the_board():
    board = FakeBoard([footprint("C1", 10, 20, rotation=90, text=(0, -2))])
    text = by_key(board)["C1.Reference"]
    # The text above the part goes to its left side when the part turns counterclockwise.
    assert (round(text.x, 6), round(text.y, 6), text.rotation) == (8, 20, 90)
    assert text.visible and not by_key(board)["C1.Value"].visible


@pytest.mark.parametrize("rotation", [0, 90, 180, 30])
def test_a_field_gets_the_place_and_the_angle_on_the_board(rotation):
    board = FakeBoard([footprint("C1", 10, 20, rotation=rotation)])
    apply_texts(board, TextChange({"C1": TextStyle(x=12.5, y=17, rotation=90)}))
    text = by_key(board)["C1.Reference"]
    assert (round(text.x, 5), round(text.y, 5), text.rotation) == (12.5, 17, 90)


def test_only_x_keeps_y():
    board = FakeBoard([footprint("C1", 10, 20, rotation=90)])
    apply_texts(board, TextChange({"C1": TextStyle(x=5)}))
    text = by_key(board)["C1.Reference"]
    assert (round(text.x, 5), round(text.y, 5)) == (5, 20)


def test_two_fields_of_a_footprint_change_it_one_time():
    board = FakeBoard([footprint("C1", 0, 0)])
    changes = {"C1": TextStyle(size=0.8), "C1.Value": TextStyle(visible=True)}
    apply_texts(board, TextChange(changes))
    assert board.updated == ["id-C1"] and board.commits == ["Change texts"]
    texts = by_key(board)
    assert (texts["C1.Reference"].size, texts["C1.Reference"].thickness) == (0.8, 0.12)
    assert texts["C1.Value"].visible


def test_footprints_with_an_equal_reference_have_their_id_as_the_key():
    board = FakeBoard([footprint("REF**", 0, 0, key="a"), footprint("REF**", 5, 5, key="b")])
    assert set(by_key(board)) >= {"a.Reference", "a.Value", "b.Reference", "b.Value"}


def test_a_new_text_and_the_removal_of_an_old_one():
    board = FakeBoard(texts=[free("11112222-3333", "OLD", 1, 1)])
    new = TextStyle(text="3V3", layer="B.Silkscreen", x=5, y=6)
    made = apply_texts(board, TextChange({}, (new,), ("11112222",)))
    (text,) = read_texts(board)
    assert made == ["new00000-0000"] and text.key == "new00000"
    assert (text.text, text.layer, text.x, text.y, text.align) == (
        "3V3",
        "B.Silkscreen",
        5,
        6,
        "center",
    )
    assert (text.size, text.thickness) == (2, 0.3)  # The default line of the board is too thin.
    assert board.texts[0].attributes.mirrored


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (TextChange({"C9": TextStyle(x=1)}), "no text 'C9'"),
        (TextChange({"C1": TextStyle(text="C2")}), "comes from the schematic"),
        (TextChange({"C1": TextStyle(size=0)}), "not possible"),
        (TextChange({"C1": TextStyle(x=float("nan"))}), "not possible"),
        (TextChange({"11112222": TextStyle(visible=False)}), "remove it to hide it"),
        (TextChange({"11112222": TextStyle(layer="Top")}), "not a layer for a text"),
        (TextChange({"11112222": TextStyle(layer="Edge.Cuts")}), "not a layer for a text"),
        (TextChange({"33334444": TextStyle(x=1)}), "is on copper"),
        (TextChange({"55556666": TextStyle(x=1)}), "is locked"),
        (TextChange({}, removals=("C1",)), "hide it"),
        (TextChange({"11112222": TextStyle(x=1)}, removals=("11112222",)), "not the two"),
        (TextChange({}, (TextStyle(text="A", layer="F.Silkscreen", x=1),)), "needs text, layer"),
        (TextChange({}, (TextStyle(text=" ", layer="F.Silkscreen", x=1, y=1),)), "is empty"),
    ],
)
def test_a_wrong_change_changes_nothing(change, message):
    locked = free("55556666", "FIX", 1, 1)
    locked.locked = True
    texts = [
        free("11112222", "OLD", 1, 1),
        free("33334444", "CU", 1, 1, BoardLayer.BL_F_Cu),
        locked,
    ]
    board = FakeBoard([footprint("C1", 0, 0)], texts)
    with pytest.raises(InputError, match=message):
        apply_texts(board, change)
    assert not board.commits


def test_a_text_touches_a_region_with_its_box():
    (text,) = read_texts(FakeBoard(texts=[free("a", "A", 10, 10)]))
    assert text.touches(Region(10.9, 10, 5, 5))
    assert not text.touches(Region(11.1, 10, 5, 5))


def test_a_call_with_nothing_to_do_is_an_error():
    for values in ({}, {"change": {"C1": {}}}):
        assert "Give a text" in asyncio.run(tools.change_board_texts("x", **values))
