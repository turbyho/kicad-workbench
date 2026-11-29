"""Tests of add_no_connect (SCH_DRAWING_TOOLS::SingleClickPlace and SCHEMATIC::CleanUp of
KiCad 10.0.8: the flag at the snapped point, no second flag at one point)."""

import asyncio
import shutil
from pathlib import Path

from kicad_workbench.parsers.sch_geometry import to_mm
from kicad_workbench.parsers.sch_junctions import read_sheet
from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools.schematic_editor import add_no_connect

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def schematic(tmp_path: Path) -> Path:
    path = tmp_path / "board.kicad_sch"
    shutil.copy(FIXTURES / "example_schematic.kicad_sch", path)
    return path


def flags(path: Path) -> list[tuple[float, float]]:
    root = parse(path.read_text(encoding="utf-8"))
    return [
        (float(node.first("at").value(0)), float(node.first("at").value(1)))
        for node in root.children("no_connect")
    ]


def a_pin(path: Path) -> tuple[float, float]:
    sheet = read_sheet(parse(path.read_text(encoding="utf-8")))
    point = sheet.symbols[0].points[0]
    return to_mm(point[0]), to_mm(point[1])


def test_a_flag_on_a_pin(tmp_path):
    path = schematic(tmp_path)
    x, y = a_pin(path)
    out = asyncio.run(add_no_connect(str(path), x=x, y=y))
    assert out.startswith("✅ No-connect flag added at"), out
    assert "⚠️" not in out
    assert flags(path) == [(x, y)]
    text = path.read_text(encoding="utf-8")
    assert f"\t(no_connect\n\t\t(at {x:g} {y:g})\n\t\t(uuid " in text


def test_no_second_flag_at_one_point(tmp_path):
    path = schematic(tmp_path)
    x, y = a_pin(path)
    asyncio.run(add_no_connect(str(path), x=x, y=y))
    before = path.read_text(encoding="utf-8")
    out = asyncio.run(add_no_connect(str(path), x=x, y=y))
    assert out.startswith("❌ The sheet has a no-connect flag at"), out
    assert path.read_text(encoding="utf-8") == before


def test_a_flag_that_connects_to_no_item(tmp_path):
    path = schematic(tmp_path)
    out = asyncio.run(add_no_connect(str(path), x=12.7, y=12.7, snap_to_grid=False))
    assert out.startswith("✅"), out
    assert "⚠️ No pin, no sheet pin and no wire end is at the point" in out
    assert flags(path) == [(12.7, 12.7)]


def test_a_position_that_is_not_a_number(tmp_path):
    path = schematic(tmp_path)
    out = asyncio.run(add_no_connect(str(path), x=float("nan"), y=1.0))
    assert out.startswith("❌ The position"), out


def test_a_flag_on_the_pin_of_a_reference(tmp_path):
    """The point of the pin, as add_global_label finds it (_pin_anchor)."""
    from kicad_workbench.tools.schematic_editor import _pin_anchor

    path = schematic(tmp_path)
    text = path.read_text(encoding="utf-8")
    # The first placed symbol whose definition is in lib_symbols (the fixture has only
    # power:GND there).
    for symbol in parse(text).children("symbol"):
        fields = {p.value(0): p.value(1) for p in symbol.children("property")}
        reference, number = fields.get("Reference", ""), symbol.first("pin").value(0)
        if reference and (anchor := _pin_anchor(text, reference, number)) is not None:
            break
    point, _angle = anchor
    out = asyncio.run(add_no_connect(str(path), reference, number))
    assert out.startswith(f"✅ No-connect flag added anchored on {reference}.{number}"), out
    assert flags(path) == [(to_mm(point[0]), to_mm(point[1]))]


def test_the_arguments(tmp_path):
    path = schematic(tmp_path)
    assert asyncio.run(add_no_connect(str(path), x=1.0)).startswith("❌ Give x and y together")
    assert asyncio.run(add_no_connect(str(path), "U1")).startswith("❌ Give the reference and")
    out = asyncio.run(add_no_connect(str(path), "NOPE", "1"))
    assert out.startswith("❌ Pin '1' not found on component 'NOPE'"), out
