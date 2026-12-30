"""Tests of the placement of the footprints (utils/board_edit.py, tools/board_edit.py)."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board_edit as tools
from kicad_workbench.utils import board_edit, schematic_edit
from kicad_workbench.utils.board_edit import Placement, place_footprints, turned_group
from kicad_workbench.utils.session import OpenDocument, Source
from kicad_workbench.utils.violations import CheckResult, Violation

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import FootprintInstance  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment  # noqa: E402

FRONT, BACK = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu


def footprint(reference, x, y, rotation=0, text_angle=0, locked=False):
    item = FootprintInstance()
    item.proto.id.value = f"id-{reference}"
    item.proto.layer = FRONT
    item.proto.position.x_nm, item.proto.position.y_nm = x * 1_000_000, y * 1_000_000
    item.proto.orientation.value_degrees = rotation
    item.locked = locked
    text = item.proto.reference_field.text.text
    text.text = reference
    text.attributes.angle.value_degrees = text_angle
    text.attributes.keep_upright = True
    text.attributes.horizontal_alignment = HorizontalAlignment.HA_LEFT
    return item


class FakeBoard:
    """A board that keeps the names of its commits, and how often a commit changes an item."""

    def __init__(self, *footprints):
        self.footprints = {item.id.value: item for item in footprints}
        self.commits, self.changes, self.saves = [], [], 0

    def get_footprints(self):
        copies = []
        for item in self.footprints.values():
            copies.append(FootprintInstance())
            copies[-1].proto.CopyFrom(item.proto)
        return copies

    def get_enabled_layers(self):
        return []

    def begin_commit(self):
        self.changes = []
        return "commit"

    def push_commit(self, commit, title):
        assert len(set(self.changes)) == len(self.changes), "KiCad gives such an item two times"
        self.commits.append(title)

    def drop_commit(self, commit):
        self.commits.append("dropped")

    def update_items(self, items):
        for item in items:
            self.changes.append(item.id.value)
            self.footprints[item.id.value] = item

    def flip_items(self, items):
        for item in items:
            self.changes.append(item.id.value)
            item.proto.layer = BACK if item.layer == FRONT else FRONT
            item.proto.orientation.value_degrees = 180 - item.orientation.degrees
            self.footprints[item.id.value] = item
        return items

    def save(self):
        self.saves += 1


def test_a_placement_changes_only_the_given_values():
    board = FakeBoard(footprint("U1", 10, 20, 90), footprint("R1", 1, 1))
    changes = place_footprints(board, {"U1": Placement(x=12.5, locked=True)}, "Place")
    old, new = changes["U1"]
    assert (old.x, old.y, old.rotation, old.locked) == (10, 20, 90, False)
    assert (new.x, new.y, new.rotation, new.locked, new.side) == (12.5, 20, 90, True, "front")
    assert board.commits == ["Place"]


def test_a_flip_is_a_commit_of_its_own():
    board = FakeBoard(footprint("U1", 10, 20, 45), footprint("R1", 1, 1))
    changes = place_footprints(
        board, {"U1": Placement(x=5, side="back"), "R1": Placement(side="front")}, "Place"
    )
    assert board.commits == ["Place: flip", "Place"]
    assert (changes["U1"][1].side, changes["U1"][1].x) == ("back", 5)
    assert changes["U1"][1].rotation == 135  # The mirror of KiCad from left to right.
    assert changes["R1"][0] == changes["R1"][1]


def test_a_place_that_kicad_cannot_hold_is_refused_before_the_flip():
    """KiCad has 32 bits for a place: it put a footprint for x = 5000 at x = 705."""
    board = FakeBoard(footprint("U1", 10, 20))
    for place in ({"x": 5000}, {"y": -2001}, {"x": float("nan")}):
        with pytest.raises(InputError, match="too far or too large for KiCad"):
            place_footprints(board, {"U1": Placement(side="back", **place)}, "Place")
    assert not board.commits


def test_only_a_flip_makes_one_commit():
    board = FakeBoard(footprint("U1", 10, 20))
    place_footprints(board, {"U1": Placement(side="back")}, "Place")
    assert board.commits == ["Place: flip"]


@pytest.mark.parametrize(
    ("rotation", "angle", "side"),
    [(90, 0, "HA_LEFT"), (180, 180, "HA_RIGHT"), (270, 180, "HA_RIGHT"), (0, 0, "HA_LEFT")],
)
def test_the_texts_stay_upright(rotation, angle, side):
    board = FakeBoard(footprint("U1", 0, 0, 10))
    place_footprints(board, {"U1": Placement(rotation=rotation)}, "Place")
    text = board.footprints["id-U1"].reference_field.text.attributes
    assert text.angle == angle
    assert text.horizontal_alignment == HorizontalAlignment.Value(side)


def test_a_locked_footprint_does_not_move():
    board = FakeBoard(footprint("J1", 0, 0, locked=True))
    with pytest.raises(InputError, match="Locked: J1"):
        place_footprints(board, {"J1": Placement(x=1)}, "Place")
    assert board.commits == []
    changes = place_footprints(board, {"J1": Placement(x=1, locked=False)}, "Place")
    assert (changes["J1"][1].x, changes["J1"][1].locked) == (1, False)


def test_a_reference_must_be_there_one_time():
    board = FakeBoard(footprint("U1", 0, 0))
    with pytest.raises(InputError, match="no footprint U2"):
        place_footprints(board, {"U2": Placement(x=1)}, "Place")
    double = footprint("U1", 5, 5)
    double.proto.id.value = "other"
    board.footprints["other"] = double
    with pytest.raises(InputError, match="More than one footprint has the reference 'U1'"):
        place_footprints(board, {"U1": Placement(x=1)}, "Place")


def test_a_group_turns_as_one_part():
    board = FakeBoard(footprint("U1", 10, 10), footprint("C1", 12, 10, 90))
    now = board_edit.find_footprints(board, ["U1", "C1"])
    placements = turned_group(now, 1, 2, 90, around="U1")
    found = {name: (round(p.x, 6), round(p.y, 6), p.rotation) for name, p in placements.items()}
    # Counterclockwise: the part on the right goes above the center.
    assert found == {"U1": (11, 12, 90), "C1": (11, 10, 180)}
    middle = turned_group(now, 0, 0, 180)
    assert (round(middle["U1"].x, 6), round(middle["C1"].x, 6)) == (12, 10)


@pytest.fixture
def opened(monkeypatch, tmp_path):
    file = tmp_path / "x.kicad_pcb"
    file.write_text("(kicad_pcb (version 20261217))", encoding="utf-8")
    state = SimpleNamespace(
        board=FakeBoard(footprint("U1", 10, 20), footprint("C1", 12, 20)),
        in_window=False,
        results=[CheckResult(), CheckResult()],
        file=file,
    )

    @contextmanager
    def open_board(project):
        yield OpenDocument(state.board, Source(state.in_window, document="board"))

    monkeypatch.setattr(board_edit, "open_board", open_board)
    monkeypatch.setattr(tools, "check_copy", lambda project, opened: state.results.pop(0))
    empty = SimpleNamespace(connections=[], length=0, crossings=list)
    monkeypatch.setattr(tools, "read_ratsnest", lambda board, result: empty)
    return state


async def test_the_tool_saves_the_file_and_gives_the_new_violations(opened):
    old = Violation("error", "clearance", "old", "", (0, 0), ["Pad U1.1", "Pad C1.1"], ("a", "b"))
    new = Violation("error", "courtyards_overlap", "new", "", (0, 0), ["U1", "C1"], ("u", "c"))
    fill = Violation("error", "clearance", "fill", "", (0, 0), ["Zone [GND]", "Pad"], ("z", "p"))
    opened.results = [CheckResult([old]), CheckResult([new, fill])]
    text = await tools.place_footprints_tool(str(opened.file), {"U1": {"x": 11}})
    assert "✅ 1 footprint placed and saved" in text
    assert "| U1 | 10, 20, 0°, front | 11, 20, 0°, front |" in text
    assert "⚠️ 1 new violation of the DRC, 1 gone." in text
    assert "courtyards_overlap" in text and "fill" not in text
    assert opened.board.saves == 1


async def test_a_window_gets_the_change_and_no_save(opened):
    opened.in_window = True
    text = await tools.move_footprints(str(opened.file), ["U1", "C1"], dx=1)
    assert "2 footprints placed in the open window of KiCad, as one step of Ctrl+Z" in text
    assert "| C1 | 12, 20, 0°, front | 13, 20, 0°, front |" in text
    assert opened.board.saves == 0


async def test_an_older_format_is_refused(opened):
    opened.file.write_text(
        f"(kicad_pcb (version {schematic_edit.KICAD_10_FORMAT}))", encoding="utf-8"
    )
    text = await tools.place_footprints_tool(str(opened.file), {"U1": {"x": 11}})
    assert text.startswith("❌ The board has the format of KiCad 10 or older")
    assert opened.board.commits == []


async def test_an_input_with_no_change_is_refused(opened):
    for text in (
        await tools.place_footprints_tool(str(opened.file), {"U1": {}}),
        await tools.move_footprints(str(opened.file), ["U1"]),
        await tools.move_footprints(str(opened.file), ["U1"], dx=1, around="C1"),
    ):
        assert text.startswith("❌") and "Nothing changed." in text
