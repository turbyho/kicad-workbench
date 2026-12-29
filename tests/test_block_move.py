"""The move of blocks of a sheet, with a schematic in the memory in place of KiCad."""

import asyncio
from types import SimpleNamespace

import pytest
from kipy import schematic_types as kipy_types
from kipy.common_types import PageSettings
from kipy.proto.common.types.base_types_pb2 import PageSettings as PageSettingsMessage
from kipy.proto.schematic import schematic_types_pb2 as types

from kicad_workbench.errors import InputError
from kicad_workbench.tools import schematic_texts as tools
from kicad_workbench.utils import block_move, sheet_change
from kicad_workbench.utils.block_move import BlockMove, move_blocks
from kicad_workbench.utils.schematic_reader import Net, Netlist, Pin
from kicad_workbench.utils.schematic_texts import Note, NoteStyle

NM = 1_000_000
G = 1.27
READERS = (
    "symbols lines junctions labels no_connects bus_entries sheet_symbols text shapes images "
    "rule_areas tables"
).split()


def put(vector, x, y):
    vector.x_nm, vector.y_nm = round(x * NM), round(y * NM)


def symbol(reference, x, y):
    """A symbol with a pin 2 mm above its place and one 2 mm below it, and its reference at the
    right."""
    item = kipy_types.SchematicSymbolInstance()
    item.proto.id.value = item.reference = reference
    put(item.proto.position, x, y)
    put(item.proto.reference_field.text.position, x + 3, y)
    for number, dy in (("1", -2), ("2", 2)):
        pin = types.SchematicPin(number=number)
        put(pin.position, 0, dy)
        item.proto.definition.items.add().item.Pack(pin)
    return item


def wire(key, *ends):
    item = kipy_types.SchematicLine()
    item.proto.id.value, item.proto.type = key, types.SLT_WIRE
    put(item.proto.start, *ends[:2])
    put(item.proto.end, *ends[2:])
    return item


def label(key, x, y):
    item = kipy_types.GlobalLabel()
    item.proto.id.value = item.proto.text.text = key
    put(item.proto.position, x, y)
    put(item.proto.text.position, x, y)
    return item


def frame(key, *box):
    item = kipy_types.SchematicGraphicShape()
    item.proto.id.value = key
    put(item.proto.shape.rectangle.top_left, *box[:2])
    put(item.proto.shape.rectangle.bottom_right, *box[2:])
    return item


class FakeSchematic:
    """One sheet. The netlists are the answers of KiCad, one after the other."""

    def __init__(self, **items):
        self.sheet = SimpleNamespace(name="demo", filename="demo.kicad_sch", children=[])
        self.items, self.steps, self.updated = items, [], []
        for name in READERS:
            read = lambda sheet_path=None, name=name: self.items.get(name, [])  # noqa: E731
            setattr(self, f"get_{name}", read)

    def get_hierarchy(self):
        return SimpleNamespace(top_level_sheets=[self.sheet])

    def for_sheet(self, sheet):
        return self

    def get_page_settings(self):
        return PageSettings(PageSettingsMessage(page_size="PS_A5", orientation="PO_LANDSCAPE"))

    def begin_commit(self):
        return None

    def push_commit(self, _, title):
        self.steps.append(title)

    def drop_commit(self, _):
        pass

    def remove_items(self, items):
        assert not items

    def update_items(self, items):
        self.updated.append([item.id.value for item in items])


@pytest.fixture
def schematic(monkeypatch):
    """Two blocks with frames: A at [10, 10, 30, 30], B at [40, 10, 60, 30]."""
    fake = FakeSchematic(
        symbols=[symbol("R1", 20, 20), symbol("R2", 50, 20)],
        lines=[wire("w1", 20, 22, 20, 25), wire("w2", 50, 22, 50, 25)],
        labels=[label("L1", 20, 25)],
        shapes=[frame("A", 10, 10, 30, 30), frame("B", 40, 10, 60, 30)],
    )
    fake.netlists = [Netlist(nets=[Net("N", "", [Pin("R1", "1", "", "")])])]
    notes = [
        Note("A", "frame", NoteStyle(), (10, 10, 30, 30), False, "A"),
        Note("B", "frame", NoteStyle(), (40, 10, 60, 30), False, "B"),
    ]
    monkeypatch.setattr(block_move, "read_notes", lambda *_: notes)
    monkeypatch.setattr(
        sheet_change,
        "read_netlist",
        lambda _: fake.netlists.pop(0) if len(fake.netlists) > 1 else fake.netlists[0],
    )
    monkeypatch.setattr(
        sheet_change, "update_symbols", lambda editor, items: editor.update_items(items)
    )
    return fake


def move(schematic, *moves):
    return move_blocks(None, schematic, schematic.sheet, list(moves))


def places(schematic):
    item = schematic.items["symbols"][0].proto
    text = item.reference_field.text.position
    return [(p.x_nm / NM, p.y_nm / NM) for p in (item.position, text)]


def test_a_block_moves_with_the_texts_of_its_symbols(schematic):
    (block,) = move(schematic, BlockMove(0, 10 * G, frame="A"))
    assert places(schematic) == [(20, 32.7), (23, 32.7)]
    pin = schematic.items["symbols"][0].proto.definition.items[0].item
    message = types.SchematicPin()
    pin.Unpack(message)
    assert message.position.y_nm == -2 * NM  # The definition has relative positions.
    assert schematic.updated == [["R1"], ["w1", "L1", "A"]]
    assert schematic.steps == ["Move blocks"]
    assert block.counts == {"symbol": 1, "wire": 1, "label": 1, "frame": 1}
    assert block.new == (10 * NM, 22_700_000, 30 * NM, 42_700_000)


def test_two_blocks_change_their_places(schematic):
    with pytest.raises(InputError, match=r"not free: symbol R2|not free: R2"):
        move(schematic, BlockMove(24 * G, 0, frame="A"))
    move(schematic, BlockMove(24 * G, 0, frame="A"), BlockMove(-24 * G, 0, frame="B"))
    assert places(schematic)[0] == (50.48, 20)


def test_a_block_in_a_frame_moves_in_it(schematic):
    move(schematic, BlockMove(G, 0, region=(18, 17, 6, 9)))
    assert schematic.updated == [["R1"], ["w1", "L1"]]


@pytest.mark.parametrize(
    ("moves", "message"),
    [
        ([BlockMove(G, 0)], "a frame or a region"),
        ([BlockMove(G, 0, "A", (0, 0, 5, 5))], "a frame or a region"),
        ([BlockMove(G, 0, "Z")], "no frame 'Z'"),
        ([BlockMove(0, 0, "A")], "a dx or a dy"),
        ([BlockMove(1, 0, "A")], "not on the grid"),
        ([BlockMove(0, -10 * G, "A")], "over the top edge of the page"),
        ([BlockMove(150 * G, 100 * G, "A")], r"over the right and the bottom edge .*A5, 210 x 148"),
        ([BlockMove(G, 0, region=(0, 0, 5, 5))], "has no items"),
        ([BlockMove(G, 0, region=(0, 0, 0, 5))], "are positive"),
        ([BlockMove(G, 0, region=(15, 15, 10, 8))], r"go over the edge .* wire \(20, 22\)"),
        ([BlockMove(0, 40 * G, "A"), BlockMove(-20 * G, 40 * G, "B")], "over each other"),
        ([BlockMove(G, 0, "A"), BlockMove(G, 0, region=(15, 15, 10, 14))], "in two of the blocks"),
    ],
)
def test_a_wrong_move_changes_nothing(schematic, moves, message):
    with pytest.raises(InputError, match=message):
        move(schematic, *moves)
    assert places(schematic) == [(20, 20), (23, 20)]
    assert not schematic.steps


def test_a_locked_item_does_not_move(schematic):
    schematic.items["labels"][0].locked = True
    with pytest.raises(InputError, match="locked label L1"):
        move(schematic, BlockMove(0, 10 * G, frame="A"))


def test_a_move_that_changes_a_net_goes_back(schematic):
    schematic.netlists.append(Netlist(nets=[Net("X", "", [Pin("R1", "1", "", "")])]))
    with pytest.raises(InputError, match=r"changes the nets of R1\.1\. The tool"):
        move(schematic, BlockMove(0, 10 * G, frame="A"))
    assert schematic.steps[0] == "Move blocks"


def test_a_call_with_a_wrong_region_or_no_block(monkeypatch):
    async def answer(project, sheet, change):
        with pytest.raises(InputError) as error:
            change(None, None)
        return str(error.value)

    monkeypatch.setattr(tools, "answer_change", answer)
    assert "one or more blocks" in asyncio.run(tools.move_schematic_blocks("x", []))
    text = asyncio.run(tools.move_schematic_blocks("x", [{"region": [1, 2], "dx": 5}]))
    assert "has 4 numbers" in text
