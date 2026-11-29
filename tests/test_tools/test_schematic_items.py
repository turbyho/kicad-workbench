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
        assert answer.startswith("✅ Deleted 1 items")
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
        assert (
            answer.startswith("❌ Cannot delete the items")
            and "near the connection point" in answer
        )
        assert sch.read_bytes() == before
