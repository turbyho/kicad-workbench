"""Tests for drag_schematic_items (tools/schematic_items.py, parsers/sch_drag.py).
spike/kicad-versions/drag_check.py compares the drag with the key G of the schematic
editor of KiCad 10.0.8 and 10.0.7."""

import asyncio

import pytest

from kicad_workbench.parsers.sch_drag import DragItem, UnknownDragError, drag
from kicad_workbench.parsers.sch_junctions import Sheet, SymbolPins, new_line
from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import schematic_editor, schematic_items

from .installed_kicad import write_schematic
from .test_placed_symbol import add, lib  # noqa: F401 (lib: a fixture)

S = schematic_items.DragSelector


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch):
    async def version():
        return "10.0.8"

    monkeypatch.setattr(schematic_items, "get_kicad_version", version)


def wires(sch) -> list[tuple[str, ...]]:
    root = parse(sch.read_text(encoding="utf-8"))
    return sorted(
        tuple(f"{xy.value(0)},{xy.value(1)}" for xy in w.first("pts").children("xy"))
        for w in root.children("wire")
    )


def pin_to_pin(sch) -> None:
    """R1 at (100, 50) and R2 at (100, 70) with a wire from pin 2 of R1 to pin 1 of R2."""
    assert "✅" in add(sch)
    assert "✅" in add(sch, reference="R2", y=70)
    run = asyncio.run
    assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 53.81], [100, 66.19]], False))


def drag_r1(sch, dx, dy, steps=None, mode="90", grid=1.27) -> str:
    return asyncio.run(
        schematic_items.drag_schematic_items(
            str(sch), [S(kind="symbol", reference="R1")], dx, dy, mode, grid, steps
        )
    )


class TestDrag:
    def test_a_bend_one_wire_grid_from_the_pin(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        pin_to_pin(sch)
        answer = drag_r1(sch, 5.08, 0, [[1.27, 0]] * 4)
        assert answer.startswith("✅ Dragged 1 item by (5.08, 0) mm"), answer
        assert wires(sch) == [
            ("100,55.08", "100,66.19"),
            ("105.08,53.81", "105.08,55.08"),
            ("105.08,55.08", "100,55.08"),
        ]

    def test_one_diagonal_step(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        pin_to_pin(sch)
        assert drag_r1(sch, 5.08, 2.54).startswith("✅")
        # One step: first X (a bend at one grid), then Y: the short wire goes down.
        assert wires(sch) == [
            ("100,55.08", "100,66.19"),
            ("105.08,55.08", "100,55.08"),
            ("105.08,56.35", "105.08,55.08"),
        ]

    def test_down_then_right_gives_other_wires(self, tmp_path, lib):  # noqa: F811
        # The same delta as test_one_diagonal_step: the path of the cursor changes the wires.
        sch = write_schematic(tmp_path, 20260306)
        pin_to_pin(sch)
        assert drag_r1(sch, 5.08, 2.54, [[0, 1.27], [0, 1.27]] + [[1.27, 0]] * 4).startswith("✅")
        assert wires(sch) == [
            ("100,57.62", "100,66.19"),
            ("105.08,56.35", "105.08,57.62"),
            ("105.08,57.62", "100,57.62"),
        ]

    def test_the_line_mode_free(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        pin_to_pin(sch)
        assert drag_r1(sch, 5.08, 0, mode="free").startswith("✅")
        assert wires(sch) == [("105.08,53.81", "100,66.19")]

    def test_the_wire_grid(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        pin_to_pin(sch)
        assert drag_r1(sch, 5.08, 0, grid=2.54).startswith("✅")
        assert wires(sch) == [
            ("100,56.35", "100,66.19"),
            ("105.08,53.81", "105.08,56.35"),
            ("105.08,56.35", "100,56.35"),
        ]

    def test_a_wire_with_a_free_end(self, tmp_path, lib):  # noqa: F811
        # The pin of R1 is an attachment of the wire: the wire gets a bend.
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 53.81], [100, 66.19]], False))
        assert drag_r1(sch, 5.08, 0).startswith("✅")
        assert wires(sch) == [
            ("100,55.08", "100,66.19"),
            ("105.08,53.81", "105.08,55.08"),
            ("105.08,55.08", "100,55.08"),
        ]

    def test_the_arguments(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        pin_to_pin(sch)
        assert drag_r1(sch, 5.08, 0, [[1.27, 0]]).startswith("❌ The sum of the steps")
        assert drag_r1(sch, 1.27, 0, [[1.27, 0], [0, 0]]).startswith("❌ A step of (0, 0)")
        assert drag_r1(sch, 0, 0).startswith("❌ The delta is (0, 0)")
        assert drag_r1(sch, 1.27, 0, grid=0).startswith("❌ The wire grid 0 mm")
        selector = S(kind="symbol", reference="R1", only_end=[100, 53.81])
        answer = asyncio.run(
            schematic_items.drag_schematic_items(str(sch), [selector], 1.27, 0, "90", 1.27)
        )
        assert answer.startswith("❌") and "only_end is for a wire or a bus" in answer


def test_two_lines_that_can_follow_are_refused():
    """Two lines parallel to the step at the fixed end, with no junction: KiCad takes the
    last one of an order that the file does not give."""
    dragged = new_line((0, 0), (0, 100000), False)
    left = new_line((0, 100000), (-50000, 100000), False)
    right = new_line((0, 100000), (50000, 100000), False)
    pins = SymbolPins({1: [(0, 0)]}, {(0, 0)}, set())
    sheet = Sheet([dragged, left, right], [], [], [pins], [], [], [], [])
    with pytest.raises(UnknownDragError, match="more than one line"):
        drag(
            sheet,
            [DragItem("symbol", symbol=0, unit=1)],
            [(12700, 0)],
            12700,
            True,
            lambda _text: False,
            lambda *_args: [],
        )


def drag_items(sch, selectors, dx, dy, steps=None) -> str:
    return asyncio.run(
        schematic_items.drag_schematic_items(str(sch), selectors, dx, dy, "90", 1.27, steps)
    )


class TestReview:
    def test_a_wire_end_onto_a_free_wire(self, tmp_path, lib):  # noqa: F811
        # The junction breaks the free wire, the parts dangle and go (trimDanglingLines),
        # then the CleanUp removes the junction (drag_check.py: as KiCad 10.0.8).
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 53.81], [100, 58.89]], False))
        assert "✅" in run(
            schematic_editor.add_wire(str(sch), [[93.65, 63.97], [106.35, 63.97]], False)
        )
        selector = S(kind="wire", start=[100, 53.81], end=[100, 58.89], only_end=[100, 58.89])
        answer = drag_items(sch, [selector], 0, 5.08)
        assert answer.startswith("✅"), answer
        assert "dangles after the drag and goes" in answer
        assert wires(sch) == [("100,53.81", "100,63.97")]
        root = parse(sch.read_text(encoding="utf-8"))
        assert root.children("junction") == []

    def test_a_label_at_a_point_where_a_wire_follows(self, tmp_path, lib):  # noqa: F811
        # KiCad adds a new wire to the label or moves the label with the wire, in the
        # order of its pointers.
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 53.81], [100, 63.97]], False))
        assert "✅" in run(
            schematic_editor.add_label(str(sch), "SIG", 100, 53.81, snap_to_grid=False)
        )
        answer = drag_r1(sch, 2.54, 0)
        assert answer.startswith("❌ Cannot drag the items") and "order" in answer, answer

    def test_a_bus_label_in_the_middle_of_a_wire(self, tmp_path, lib):  # noqa: F811
        # The new wire of the label is a bus (makeNewWire: IsBusLabel of the label).
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 50], [120.32, 50]], False))
        assert "✅" in run(
            schematic_editor.add_label(str(sch), "D[0..7]", 110.16, 50, snap_to_grid=False)
        )
        answer = drag_items(sch, [S(kind="label", at=[110.16, 50])], 0, 5.08)
        assert answer.startswith("✅"), answer
        root = parse(sch.read_text(encoding="utf-8"))
        (bus,) = root.children("bus")
        points = [(xy.value(0), xy.value(1)) for xy in bus.first("pts").children("xy")]
        assert sorted(points) == [("110.16", "50"), ("110.16", "55.08")]

    def test_a_bus_entry_on_a_selected_line(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert "✅" in run(schematic_editor.add_wire(str(sch), [[100, 50], [120, 50]], False))
        text = sch.read_text(encoding="utf-8")
        entry = (
            "\t(bus_entry\n\t\t(at 110 50)\n\t\t(size 2.54 2.54)\n\t\t(stroke\n\t\t\t(width 0)"
            '\n\t\t\t(type default)\n\t\t)\n\t\t(uuid "11111111-2222-4333-8444-555555555555")'
            "\n\t)\n"
        )
        sch.write_text(text[: text.rindex(")")] + entry + ")\n", encoding="utf-8")
        answer = drag_items(sch, [S(kind="wire", start=[100, 50], end=[120, 50])], 0, 2.54)
        assert answer.startswith("❌ Cannot drag the items") and "bus entry" in answer, answer


def test_the_points_move_at_the_same_time():
    from kicad_workbench.parsers.sch_drag import _move_points

    points = [(0, 0), (25400, 0)]
    _move_points(points, [((0, 0), (25400, 0)), ((25400, 0), (50800, 0))])
    assert points == [(25400, 0), (50800, 0)]


def test_the_middle_point_is_rounded():
    from kicad_workbench.parsers.sch_drag import _half

    # VECTOR2I / 2: KiROUND, half away from zero.
    assert (_half(3), _half(-3), _half(4)) == (2, -2, 2)
