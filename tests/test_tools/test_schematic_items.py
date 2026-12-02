"""Tests for list_schematic_items (tools/schematic_items.py).
spike/kicad-versions/list_items_check.py compares the symbols with the netlist of
kicad-cli."""

import asyncio

import pytest

from kicad_workbench.parsers.sch_junctions import (
    Sheet,
    SymbolPins,
    UnknownJunctionError,
    new_line,
    trim_symbol_wires,
)
from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import schematic_editor, schematic_items

from .installed_kicad import write_schematic
from .test_placed_symbol import add, lib  # noqa: F401 (lib: a fixture)


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch):
    async def version():
        return "10.0.8"

    monkeypatch.setattr(schematic_items, "get_kicad_version", version)


def items(sch, kinds=None) -> str:
    return asyncio.run(schematic_items.list_schematic_items(str(sch), kinds))


def uuids(sch, head) -> list[str]:
    root = parse(sch.read_text(encoding="utf-8"))
    return [n.first("uuid").value(0) for n in root.children(head)]


def test_the_items_with_their_uuids(tmp_path, lib):  # noqa: F811
    sch = write_schematic(tmp_path, 20260306)
    assert "✅" in add(sch, angle=90, mirror="y")
    run = asyncio.run
    assert "✅" in run(schematic_editor.add_wire(str(sch), [[90, 40], [110, 40]], False))
    assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 40], [100, 30]], False))
    assert "✅" in run(schematic_editor.add_label(str(sch), "NETA", 90, 40, snap_to_grid=False))
    assert "✅" in run(schematic_editor.add_no_connect(str(sch), x=120, y=30, snap_to_grid=False))
    answer = items(sch)
    symbol = parse(sch.read_text(encoding="utf-8")).children("symbol")[-1]
    assert f"| {symbol.first('uuid').value(0)} | R1 | 1 | Device:R | (100, 50) | 270, x |" in answer
    assert "## wire (3)" in answer  # the T splits the first wire
    for uuid in uuids(sch, "wire") + uuids(sch, "junction") + uuids(sch, "no_connect"):
        assert f"| {uuid} |" in answer
    (junction,) = uuids(sch, "junction")
    assert f"| {junction} | (100, 40) |" in answer
    (label,) = uuids(sch, "label")
    assert f"| {label} | NETA | (90, 40) | 0 |  |" in answer


def test_the_kinds(tmp_path, lib):  # noqa: F811
    sch = write_schematic(tmp_path, 20260306)
    assert "✅" in add(sch)
    answer = items(sch, ["wire", "label"])
    assert "The sheet has no items of these kinds." in answer
    assert "## symbol" not in items(sch, ["wire"]) and "## symbol (1)" in items(sch, ["symbol"])
    assert items(sch, ["wires"]).startswith("❌ The kinds wires are not kinds of items")


def test_a_kicad_9_file(tmp_path, lib):  # noqa: F811
    sch = write_schematic(tmp_path, 20250114)
    answer = asyncio.run(schematic_items.list_schematic_items.__wrapped__(str(sch)))
    assert answer.startswith("❌") and "KiCad 8 or 9" in answer


# ---------------------------------------------------------------------------
# delete_schematic_items (spike/kicad-versions/delete_check.py compares it with the
# Delete of the schematic editor of KiCad 10.0.8)
# ---------------------------------------------------------------------------

Sel = schematic_items.ItemSelector


def delete(sch, *selectors) -> str:
    return asyncio.run(schematic_items.delete_schematic_items(str(sch), list(selectors)))


def wires(sch) -> list[tuple[str, ...]]:
    root = parse(sch.read_text(encoding="utf-8"))
    return sorted(
        tuple(f"{xy.value(0)},{xy.value(1)}" for xy in w.first("pts").children("xy"))
        for w in root.children("wire")
    )


def t_shape(sch):
    run = asyncio.run
    assert "✅" in run(schematic_editor.add_wire(str(sch), [[90, 40], [110, 40]], False))
    assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 40], [100, 30]], False))
    assert len(uuids(sch, "junction")) == 1


class TestDelete:
    def test_the_stem_of_a_t(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        t_shape(sch)
        answer = delete(sch, Sel(kind="wire", start=[100, 30], end=[100, 40]))
        assert answer.startswith("✅ Deleted 1 item ")
        assert "merge into one with the UUID" in answer
        assert uuids(sch, "junction") == []
        assert wires(sch) == [("90,40", "110,40")]

    def test_a_junction_by_its_uuid(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        t_shape(sch)
        (junction,) = uuids(sch, "junction")
        assert delete(sch, Sel(uuid=junction)).startswith("✅")
        # DeleteJunction merges the two collinear wires; the stem stays, not connected.
        assert wires(sch) == [("100,40", "100,30"), ("90,40", "110,40")]

    def test_a_symbol_and_its_definition(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        assert "✅" in add(sch, reference="R2", x=150)
        answer = delete(sch, Sel(kind="symbol", reference="R1"))
        assert "lib_symbols" not in answer  # R2 uses the definition
        root = parse(sch.read_text(encoding="utf-8"))
        assert len(root.first("lib_symbols").children("symbol")) == 1
        answer = delete(sch, Sel(kind="symbol", reference="R2"))
        assert "no other symbol uses Device:R" in answer
        text = sch.read_text(encoding="utf-8")
        assert "\t(lib_symbols)\n" in text

    def test_a_label_and_a_no_connect_flag(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_label(str(sch), "NETA", 90, 40, snap_to_grid=False))
        assert "✅" in run(
            schematic_editor.add_no_connect(str(sch), x=120, y=30, snap_to_grid=False)
        )
        answer = delete(sch, Sel(kind="label", at=[90, 40]), Sel(kind="no_connect", at=[120, 30]))
        assert answer.startswith("✅ Deleted 2 items")
        assert uuids(sch, "label") == [] and uuids(sch, "no_connect") == []

    def test_a_member_of_a_group(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_label(str(sch), "NETA", 90, 40, snap_to_grid=False))
        assert "✅" in run(schematic_editor.add_label(str(sch), "NETB", 90, 50, snap_to_grid=False))
        a, b = uuids(sch, "label")
        text = sch.read_text(encoding="utf-8")
        end = parse(text).end - 1  # before the ) of the root
        group = (
            f'(group "" (uuid "11111111-1111-4111-8111-111111111111") (members "{a}" "{b}"))\n\t'
        )
        sch.write_text(text[:end] + group + text[end:], encoding="utf-8")
        assert delete(sch, Sel(uuid=a)).startswith("✅")
        members = parse(sch.read_text(encoding="utf-8")).first("group").first("members")
        assert [m.value for m in members.atoms()] == [b]
        assert delete(sch, Sel(uuid=b)).startswith("✅")
        # saveGroup writes no empty group.
        assert parse(sch.read_text(encoding="utf-8")).first("group") is None


class TestDeleteRefusals:
    def test_no_item_and_more_than_one(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        t_shape(sch)
        before = sch.read_bytes()
        answer = delete(sch, Sel(kind="wire", start=[0, 0], end=[1, 1]))
        assert answer.startswith("❌") and "0 items of the kind wire fit" in answer
        assert delete(sch, Sel(uuid="nope")).startswith("❌ The sheet has no item with the UUID")
        assert delete(sch, Sel()).startswith("❌ Give the UUID of the item")
        (junction,) = uuids(sch, "junction")
        answer = delete(sch, Sel(uuid=junction), Sel(kind="junction", at=[100, 40]))
        assert answer.startswith("❌") and "is in the list two times" in answer
        assert sch.read_bytes() == before

    def test_a_unit_is_necessary(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        assert "✅" in add(sch, unit=2, x=150)
        answer = delete(sch, Sel(kind="symbol", reference="R1"))
        assert answer.startswith("❌") and "give the unit" in answer
        assert delete(sch, Sel(kind="symbol", reference="R1", unit=2)).startswith("✅")

    def test_a_junction_near_a_point(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        t_shape(sch)
        run = asyncio.run
        # A wire end 0.5 mm from the junction: KiCad can find the junction there.
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[100.5, 40], [100.5, 50]], False))
        before = sch.read_bytes()
        answer = delete(sch, Sel(kind="wire", start=[100.5, 40], end=[100.5, 50]))
        assert answer.startswith("❌ Cannot delete the items") and "is near the point" in answer
        assert sch.read_bytes() == before


# ---------------------------------------------------------------------------
# move_schematic_items (spike/kicad-versions/move_check.py compares it with the key M of
# the schematic editor of KiCad 10.0.8)
# ---------------------------------------------------------------------------


def move(sch, dx, dy, *selectors) -> str:
    return asyncio.run(schematic_items.move_schematic_items(str(sch), list(selectors), dx, dy))


def symbol_ats(sch) -> list[list[str]]:
    node = [
        n for n in parse(sch.read_text(encoding="utf-8")).children("symbol") if n.first("lib_id")
    ][0]
    ats = [node.first("at")] + [p.first("at") for p in node.children("property")]
    return [[a.value(i) for i in range(3)] for a in ats]


class TestMove:
    def test_a_symbol_with_its_fields(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, angle=90)
        before = symbol_ats(sch)
        answer = move(sch, 2.54, -1.27, Sel(kind="symbol", reference="R1"))
        assert answer.startswith("✅ Moved 1 item by (2.54, -1.27) mm")
        after = symbol_ats(sch)
        for old, new in zip(before, after, strict=True):
            assert float(new[0]) == pytest.approx(float(old[0]) + 2.54)
            assert float(new[1]) == pytest.approx(float(old[1]) - 1.27)
            assert new[2] == old[2]

    def test_a_symbol_away_from_its_wires(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        run = asyncio.run
        # Pin 1 at (100, 46.19) between two collinear wires: a junction.
        for points in ([[95, 46.19], [100, 46.19]], [[100, 46.19], [105, 46.19]]):
            assert "✅" in run(schematic_editor.add_wire(str(sch), points, False))
        assert len(uuids(sch, "junction")) == 1
        answer = move(sch, 0, 20, Sel(kind="symbol", reference="R1"))
        assert "**Junctions removed:** 1" in answer
        assert uuids(sch, "junction") == []
        assert wires(sch) == [("95,46.19", "105,46.19")]

    def test_a_wire_that_touches_a_collinear_wire(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[50, 30], [60, 30]], False))
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[70, 40], [80, 40]], False))
        moving = uuids(sch, "wire")
        assert move(sch, -10, -10, Sel(kind="wire", start=[70, 40], end=[80, 40])).startswith("✅")
        # CleanUp merges the two wires: the wire of the lowest X stays.
        assert wires(sch) == [("50,30", "70,30")]
        assert len(uuids(sch, "wire")) == 1 and uuids(sch, "wire")[0] in moving

    def test_a_label_and_a_junction(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        t_shape(sch)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_label(str(sch), "NETA", 90, 40, snap_to_grid=False))
        (label,) = uuids(sch, "label")
        assert move(sch, 0, -5, Sel(uuid=label)).startswith("✅")
        node = parse(sch.read_text(encoding="utf-8")).first("label")
        assert [node.first("at").value(i) for i in range(2)] == ["90", "35"]

    def test_the_delta(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        assert move(sch, 0, 0, Sel(kind="symbol", reference="R1")).startswith(
            "❌ The delta is (0, 0)"
        )
        assert move(sch, 1, 1).startswith("❌ items is empty")

    def test_a_wire_through_two_pins_that_moves_with_the_symbol(self, tmp_path, lib):  # noqa: F811
        # TrimWire does not change a line with IS_MOVING: the moved wire stays whole, and
        # the junctions at the pins break it (move_check.py: as KiCad 10.0.8 and 10.0.7).
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        # The tools cut such a wire when they add it: write it as text.
        text = sch.read_text(encoding="utf-8")
        wire = (
            "\t(wire\n\t\t(pts\n\t\t\t(xy 100 40.64) (xy 100 59.69)\n\t\t)\n\t\t(stroke\n"
            '\t\t\t(width 0)\n\t\t\t(type default)\n\t\t)\n\t\t(uuid "11111111-2222-4333-8444-'
            '555555555555")\n\t)\n'
        )
        sch.write_text(text[: text.rindex(")")] + wire + ")\n", encoding="utf-8")
        answer = move(
            sch,
            2.54,
            0,
            Sel(kind="symbol", reference="R1"),
            Sel(kind="wire", start=[100, 40.64], end=[100, 59.69]),
        )
        assert answer.startswith("✅"), answer
        assert wires(sch) == [
            ("102.54,40.64", "102.54,46.19"),
            ("102.54,46.19", "102.54,53.81"),
            ("102.54,53.81", "102.54,59.69"),
        ]
        assert len(uuids(sch, "junction")) == 2


def trim_sheet(trigger_is_bus: bool):
    """A wire through three pins of a symbol, and a line on two of them (a bus, or a
    wire of the selection)."""
    wire = new_line((0, -25400), (0, 76200), False)
    line = new_line((0, 25400), (0, 50800), trigger_is_bus)
    pins = SymbolPins({1: [(0, 0), (0, 25400), (0, 50800)]}, set(), set())
    return Sheet([wire, line], [], [], [pins], [], [], [], []), line, pins


@pytest.mark.parametrize("trigger_is_bus", [True, False])
def test_trim_wire_for_a_line_that_it_does_not_change(trigger_is_bus):
    # TrimOverLappingWires calls TrimWire for each line on two points of the symbol, also
    # a bus and a line with IS_MOVING. TrimWire cuts the wire that is not moved.
    sheet, line, pins = trim_sheet(trigger_is_bus)
    moving = frozenset() if trigger_is_bus else frozenset({id(line)})
    trim_symbol_wires(sheet, pins, "moved", moving)
    ends = sorted((ln.start, ln.end) for ln in sheet.lines if not ln.bus and ln is not line)
    assert ends == [((0, -25400), (0, 25400)), ((0, 50800), (0, 76200))]
    assert line in sheet.lines and (line.start, line.end) == ((0, 25400), (0, 50800))


def test_hidden_pins_outside_the_box_of_the_symbol():
    # A line through two hidden pins outside the box of the symbol: KiCad calls TrimWire
    # only when the line is in the box of the selection.
    sheet, line, pins = trim_sheet(True)
    pins.hidden_outside = {(0, 25400), (0, 50800)}
    with pytest.raises(UnknownJunctionError, match="hidden pins"):
        trim_symbol_wires(sheet, pins, "moved")
    # A line of the selection is in the box.
    sheet, line, pins = trim_sheet(False)
    pins.hidden_outside = {(0, 25400), (0, 50800)}
    trim_symbol_wires(sheet, pins, "moved", frozenset({id(line)}))
    assert len(sheet.lines) == 3
    # TrimWire changes no wire: the result is the same in the two cases.
    sheet, line, pins = trim_sheet(True)
    pins.hidden_outside = {(0, 25400), (0, 50800)}
    sheet.lines.remove(sheet.lines[0])
    trim_symbol_wires(sheet, pins, "moved")
    assert sheet.lines == [line]


# ---------------------------------------------------------------------------
# Rectangles and texts: list_schematic_items lists them, move_schematic_items moves them
# by their UUID (spike/kicad-versions/move_check.py, the case of a block).
# ---------------------------------------------------------------------------


@pytest.fixture
def graphics(tmp_path, lib, monkeypatch):  # noqa: F811
    from kicad_workbench.tools import schematic_graphics

    async def version():
        return "10.0.8"

    monkeypatch.setattr(schematic_graphics, "get_kicad_version", version, raising=False)
    sch = write_schematic(tmp_path, 20260306)
    assert "✅" in add(sch)
    run = asyncio.run
    assert "✅" in run(schematic_graphics.add_schematic_rectangle(str(sch), [90, 40], [120, 60]))
    assert "✅" in run(schematic_graphics.add_schematic_text(str(sch), "Block A", 100, 45))
    return sch


def test_the_list_has_rectangles_and_texts(graphics):
    answer = items(graphics)
    (rectangle,) = uuids(graphics, "rectangle")
    (text,) = uuids(graphics, "text")
    assert f"| {rectangle} | (90, 40) | (120, 60) |" in answer
    assert f"| {text} | Block A | (100, 45) | 0 |" in answer
    assert "## rectangle (1)" in items(graphics, ["rectangle"])


def test_the_move_of_a_rectangle_and_a_text(graphics):
    (rectangle,) = uuids(graphics, "rectangle")
    (text,) = uuids(graphics, "text")
    before = graphics.read_text(encoding="utf-8")
    answer = move(graphics, 2.54, -1.27, Sel(uuid=rectangle), Sel(uuid=text))
    assert answer.startswith("✅ Moved 2 items"), answer
    root = parse(graphics.read_text(encoding="utf-8"))
    shape = root.first("rectangle")
    assert [a.text for a in shape.first("start").atoms()] == ["92.54", "38.73"]
    assert [a.text for a in shape.first("end").atoms()] == ["122.54", "58.73"]
    assert [a.text for a in root.first("text").first("at").atoms()] == ["102.54", "43.73", "0"]
    # Only the (start), (end) and (at) change: the same file with the old points.
    after = graphics.read_text(encoding="utf-8")
    for old, new in (
        ("(start 90 40)", "(start 92.54 38.73)"),
        ("(end 120 60)", "(end 122.54 58.73)"),
        ("(at 100 45 0)", "(at 102.54 43.73 0)"),
    ):
        after = after.replace(new, old)
    assert after == before


def test_the_other_tools_refuse_rectangles_and_texts(graphics):
    (rectangle,) = uuids(graphics, "rectangle")
    answer = delete(graphics, Sel(uuid=rectangle))
    assert answer.startswith("❌") and "only move_schematic_items takes" in answer, answer
    answer = move(graphics, 1.27, 0, Sel(kind="text", at=[100, 45]))
    assert answer.startswith("❌ A text: give its UUID"), answer
