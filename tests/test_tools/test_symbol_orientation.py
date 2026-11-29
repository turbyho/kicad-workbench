"""Tests for set_symbol_orientation (tools/symbol_orientation.py): the orientation of a
placed symbol as the Symbol Properties dialog of KiCad 10.0.8 sets it.
spike/kicad-versions/symbol_orientation_check.py compares the tool with the keys R, X and
Y of the schematic editor."""

import asyncio

import pytest

from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import schematic_editor, symbol_orientation

from .installed_kicad import write_schematic
from .test_placed_symbol import add, fields, lib, placed  # noqa: F401 (lib: a fixture)


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch):
    async def version():
        return "10.0.8"

    monkeypatch.setattr(symbol_orientation, "get_kicad_version", version)
    monkeypatch.setattr(symbol_orientation, "kicad_cli_version_sync", lambda: "10.0.8")


def orient(sch, reference="R1", angle=90, mirror="", unit=0) -> str:
    return asyncio.run(
        symbol_orientation.set_symbol_orientation(str(sch), reference, angle, mirror, unit)
    )


def at(sch) -> tuple[list[str], str | None]:
    node = placed(sch)[0]
    mirror = node.first("mirror")
    return [node.first("at").value(i) for i in range(3)], mirror.value(0) if mirror else None


def wires(sch) -> list[tuple[str, ...]]:
    root = parse(sch.read_text(encoding="utf-8"))
    return sorted(
        tuple(f"{xy.value(0)},{xy.value(1)}" for xy in wire.first("pts").children("xy"))
        for wire in root.children("wire")
    )


def junctions(sch) -> list[str]:
    root = parse(sch.read_text(encoding="utf-8"))
    return [f"{j.first('at').value(0)},{j.first('at').value(1)}" for j in root.children("junction")]


class TestFields:
    def test_the_fields_turn_with_the_symbol(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        answer = orient(sch, angle=90)
        # The test symbol R has two units: the output names the unit (R1A).
        assert answer.startswith("✅ Orientation of R1A changed")
        assert "**Before:** 0°, no mirror" in answer and "**After:** 90°, no mirror" in answer
        assert at(sch) == (["100", "50", "90"], None)
        got = fields(placed(sch)[0])
        # The same positions as a symbol that add_component_from_library places at 90.
        assert got["Reference"] == ("R1", ["98.5", "47.968", "90"])
        assert got["Value"] == ("1k", ["102", "50", "90"])
        assert got["Footprint"][1] == ["100", "51.778", "90"]

    def test_the_offsets_stay_in_the_frame_of_the_symbol(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, angle=270, mirror="x")
        # Back to 0 degrees: the library positions.
        assert "✅" in orient(sch, angle=0)
        assert at(sch) == (["100", "50", "0"], None)
        got = fields(placed(sch)[0])
        assert got["Reference"][1] == ["102.032", "48.5", "90"]
        assert got["Value"][1] == ["100", "52", "90"]

    def test_the_form_that_kicad_saves(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, angle=90)
        answer = orient(sch, angle=180, mirror="x")
        assert "the same orientation as 0°, mirror y: KiCad saves it so" in answer
        assert at(sch) == (["100", "50", "0"], "y")
        assert fields(placed(sch)[0])["Reference"][1] == ["97.968", "48.5", "90"]

    def test_no_change(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, angle=180, mirror="x")
        before = sch.read_bytes()
        # 0 degrees with the mirror y is the same transform.
        answer = orient(sch, angle=0, mirror="y")
        assert answer.startswith("✅ No change") and sch.read_bytes() == before


class TestWires:
    def test_clean_up_at_the_old_pin(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        # Pin 1 is at (100, 46.19): two collinear wires meet there with the pin (a
        # junction), and a wire goes down from pin 2 at (100, 53.81).
        for points in ([[95, 46.19], [100, 46.19]], [[100, 46.19], [105, 46.19]]):
            assert "✅" in asyncio.run(
                schematic_editor.add_wire(str(sch), points, snap_to_grid=False)
            )
        assert "✅" in asyncio.run(
            schematic_editor.add_wire(str(sch), [[100, 53.81], [100, 60]], snap_to_grid=False)
        )
        assert junctions(sch) == ["100,46.19"]
        answer = orient(sch, angle=90)
        # CleanUp: the junction goes, and the two wires merge (no pin between them).
        assert "**Junctions removed:** 1" in answer
        assert junctions(sch) == []
        assert wires(sch) == [("100,53.81", "100,60"), ("95,46.19", "105,46.19")]
        assert "these pins leave a connection point" in answer
        assert "pin 1 at (100, 46.19)" in answer and "pin 2 at (100, 53.81)" in answer

    def test_a_pin_at_a_wire_end_and_in_the_middle_of_a_wire(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        # At 90 degrees pin 1 is at (96.19, 50) and pin 2 at (103.81, 50).
        for points in ([[103.81, 50], [110, 50]], [[90, 50], [97, 50]]):
            assert "✅" in asyncio.run(
                schematic_editor.add_wire(str(sch), points, snap_to_grid=False)
            )
        before = wires(sch)
        answer = orient(sch, angle=90)
        assert "now on a connection point of the sheet" in answer
        assert "pin 2 at (103.81, 50)" in answer
        assert "now in the middle of a wire: they do not connect" in answer
        assert "pin 1 at (96.19, 50)" in answer
        # The dialog cuts no wire and adds no junction.
        assert wires(sch) == before and junctions(sch) == []


class TestRefusals:
    def test_a_unit_is_necessary(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        assert "✅" in add(sch, unit=2, x=150)
        before = sch.read_bytes()
        answer = orient(sch)
        assert answer.startswith("❌") and "R1 has the units 1, 2: give the unit" in answer
        assert sch.read_bytes() == before
        answer = orient(sch, unit=2)
        assert answer.startswith("✅ Orientation of R1B changed")
        units = {n.first("unit").value(0): n.first("at").value(2) for n in placed(sch)}
        assert units == {"1": "0", "2": "90"}

    def test_unknown_reference(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        assert orient(sch, reference="R9") == "❌ The project has no symbol with the reference R9."

    @pytest.mark.parametrize(
        "kwargs, message",
        [
            ({"angle": 45}, "The angle 45 is not 0, 90, 180 or 270."),
            ({"mirror": "z"}, "The mirror 'z' is not"),
            ({"unit": -1}, "The unit -1 is not a unit"),
        ],
    )
    def test_bad_arguments(self, tmp_path, lib, kwargs, message):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        answer = orient(sch, **kwargs)
        assert answer.startswith("❌") and message in answer

    def test_installed_kicad_9(self, tmp_path, lib, monkeypatch):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)

        async def version():
            return "9.0.9"

        monkeypatch.setattr(symbol_orientation, "get_kicad_version", version)
        answer = asyncio.run(
            symbol_orientation.set_symbol_orientation.__wrapped__(str(sch), "R1", 90)
        )
        assert answer.startswith("❌") and "the rules of KiCad 10.0 only" in answer
