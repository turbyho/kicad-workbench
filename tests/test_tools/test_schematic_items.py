"""Tests for list_schematic_items (tools/schematic_items.py).
spike/kicad-versions/list_items_check.py compares the symbols with the netlist of
kicad-cli."""

import asyncio

import pytest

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
