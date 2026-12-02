"""Tests of compare_netlists (tools/netlist.py) and parsers/netlist_compare.py.

The netlists are XML netlists in the form of kicad-cli 10.0.8 (kicadxml).
spike/kicad-versions/compare_netlists_check.py compares the tool with the netlists of
the installed kicad-cli after real edits.
"""

import asyncio

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.parsers.netlist_compare import compare, read_netlist
from kicad_workbench.tools import netlist

UUIDS = {"R1": "a1", "R2": "a2", "U1": "a3", "C1": "a4"}


def comp(ref, value="10K", uuid=None, footprint="R:R", dnp=False):
    prop = '<property name="dnp" value="" />' if dnp else ""
    return (
        f'<comp ref="{ref}"><value>{value}</value><footprint>{footprint}</footprint>'
        f'<fields><field name="Footprint">{footprint}</field></fields>'
        f'<libsource lib="Device" part="R" description="" />{prop}'
        f'<sheetpath names="/" tstamps="/" /><tstamps>{uuid or UUIDS[ref]}</tstamps></comp>'
    )


def node(ref, pin, function="", pintype="passive"):
    attr = f' pinfunction="{function}"' if function else ""
    return f'<node ref="{ref}" pin="{pin}"{attr} pintype="{pintype}" />'


def xml(comps, nets, tool="Eeschema 10.0.8"):
    net_text = "".join(
        f'<net code="{i}" name="{name}" class="Default">{"".join(nodes)}</net>'
        for i, (name, nodes) in enumerate(nets.items(), 1)
    )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><export version="E"><design><tool>{tool}'
        f"</tool></design><components>{''.join(comps)}</components><nets>{net_text}</nets>"
        "</export>"
    ).encode()


BASE_COMPS = [comp("R1"), comp("R2"), comp("U1", "MCU")]
BASE_NETS = {
    "/VCC": [node("R1", "1"), node("U1", "1", "VDD_1", "power_in")],
    "/SDA": [node("R1", "2"), node("R2", "1"), node("U1", "2", "SDA_2", "bidirectional")],
    "unconnected-(R2-Pad2)": [node("R2", "2")],
}


def result(comps, nets):
    return compare(
        read_netlist(xml(BASE_COMPS, BASE_NETS), "a"), read_netlist(xml(comps, nets), "b")
    )


def test_no_change():
    r = result(BASE_COMPS, BASE_NETS)
    assert r.same_nets == 3 and not r.net_changes and not r.changed and not r.renamed


def test_new_reference_is_the_same_component():
    # R2 -> R5 (the same UUID): a new reference, the net with no label gets a new name.
    comps = [comp("R1"), comp("R5", uuid="a2"), comp("U1", "MCU")]
    nets = {
        "/VCC": BASE_NETS["/VCC"],
        "/SDA": [node("R1", "2"), node("R5", "1"), node("U1", "2", "SDA_2", "bidirectional")],
        "unconnected-(R5-Pad2)": [node("R5", "2")],
    }
    r = result(comps, nets)
    assert r.renamed == [("R2", "R5")] and not r.added and not r.removed
    assert r.net_renames == [("unconnected-(R2-Pad2)", "unconnected-(R5-Pad2)")]
    assert not r.net_changes and r.same_nets == 2


def test_a_pin_to_an_other_net():
    # R2-2 joins /SDA, R2-1 leaves it.
    nets = {
        "/VCC": BASE_NETS["/VCC"],
        "/SDA": [node("R1", "2"), node("R2", "2"), node("U1", "2", "SDA_2", "bidirectional")],
        "unconnected-(R2-Pad1)": [node("R2", "1")],
    }
    r = result(BASE_COMPS, nets)
    assert len(r.net_changes) == 1 and r.same_nets == 1
    group = r.net_changes[0]
    assert group.before == {"/SDA": ["R1-2", "R2-1", "U1-2"], "unconnected-(R2-Pad2)": ["R2-2"]}
    assert group.after == {"/SDA": ["R1-2", "R2-2", "U1-2"], "unconnected-(R2-Pad1)": ["R2-1"]}


def test_added_removed_and_changed_components():
    comps = [
        comp("R1", "4k7", footprint="R:R0603", dnp=True),
        comp("U1", "MCU"),
        comp("C1", "100n"),
    ]
    nets = {
        "/VCC": [node("R1", "1"), node("U1", "1", "VCC_1", "power_out"), node("C1", "1")],
        "/SDA": [node("R1", "2"), node("U1", "2", "SDA_2", "bidirectional")],
        "unconnected-(C1-Pad2)": [node("C1", "2")],
    }
    r = result(comps, nets)
    assert [c.reference for c in r.added] == ["C1"] and [c.reference for c in r.removed] == ["R2"]
    assert r.added_pins == {"C1": [("1", "/VCC"), ("2", "unconnected-(C1-Pad2)")]}
    assert r.removed_pins == {"R2": [("1", "/SDA"), ("2", "unconnected-(R2-Pad2)")]}
    assert r.changed == [
        (
            "R1",
            [
                ("value", "10K", "4k7"),
                ("footprint", "R:R", "R:R0603"),
                ("field Footprint", "R:R", "R:R0603"),
                ("property dnp", "(none)", ""),
            ],
        )
    ]
    # The pin name and type of KiCad 10 ("<name>_<number>": the name VDD).
    assert r.pins == [("U1-1", "name", "VDD", "VCC"), ("U1-1", "type", "power_in", "power_out")]
    # The pins of the components of the two netlists keep their nets: no group.
    assert not r.net_changes and r.same_nets == 2


def test_two_nets_become_one():
    nets = {
        "/VCC": [
            node("R1", "1"),
            node("U1", "1", "VDD_1", "power_in"),
            node("R1", "2"),
            node("R2", "1"),
            node("U1", "2", "SDA_2", "bidirectional"),
        ],
        "unconnected-(R2-Pad2)": [node("R2", "2")],
    }
    r = result(BASE_COMPS, nets)
    assert len(r.net_changes) == 1
    assert set(r.net_changes[0].before) == {"/VCC", "/SDA"} and set(r.net_changes[0].after) == {
        "/VCC"
    }


def test_refusals():
    with pytest.raises(InputError, match="not valid XML"):
        read_netlist(b"<export", "x")
    with pytest.raises(InputError, match="not an XML netlist of KiCad"):
        read_netlist(b"<other/>", "x")
    with pytest.raises(InputError, match="annotation of the netlist x is not complete"):
        read_netlist(xml([comp("R?", uuid="b1"), comp("R?", uuid="b2")], {}), "x")
    with pytest.raises(InputError, match="pins of R9 but no component"):
        read_netlist(xml([comp("R1")], {"/A": [node("R9", "1")]}), "x")


def test_the_tool_with_two_files(tmp_path):
    before, after = tmp_path / "a.xml", tmp_path / "b.xml"
    before.write_bytes(xml(BASE_COMPS, BASE_NETS))
    after.write_bytes(xml(BASE_COMPS, BASE_NETS))
    answer = asyncio.run(netlist.compare_netlists(str(before), str(after)))
    assert answer.startswith("✅ **No difference**"), answer
    after.write_bytes(xml([comp("R1", "1K"), comp("R2"), comp("U1", "MCU")], BASE_NETS))
    answer = asyncio.run(netlist.compare_netlists(str(before), str(after)))
    assert answer.startswith("# Netlist changes"), answer
    assert "| Changed components | 1 |" in answer and "| R1 | value | 10K | 1K |" in answer


def test_the_tool_refuses(tmp_path):
    before, after = tmp_path / "a.xml", tmp_path / "b.net"
    before.write_bytes(xml(BASE_COMPS, BASE_NETS, tool="Eeschema 9.0.9"))
    after.write_bytes(b"")
    answer = asyncio.run(netlist.compare_netlists(str(before), str(before)))
    assert answer.startswith("❌") and "KiCad 9.0.9" in answer, answer
    answer = asyncio.run(netlist.compare_netlists(str(after), str(after)))
    assert answer.startswith("❌") and ".kicad_sch or an .xml netlist" in answer, answer
    answer = asyncio.run(netlist.compare_netlists(str(tmp_path / "x.xml"), str(after)))
    assert answer.startswith("❌ File not found"), answer


def test_generate_netlist_refuses_an_output_that_is_not_xml(tmp_path):
    sch = tmp_path / "a.kicad_sch"
    sch.write_text("(kicad_sch)", encoding="utf-8")
    answer = asyncio.run(netlist.generate_netlist(str(sch), str(tmp_path / "a.net")))
    assert answer.startswith("❌ output_path must be an .xml file"), answer


def multi(ref, uuids, sheet="/", units=4):
    unit_text = "".join(f'<unit name="{chr(65 + i)}"><pins /></unit>' for i in range(units))
    return (
        f'<comp ref="{ref}"><value>LM324</value><footprint>P:SO14</footprint>'
        '<libsource lib="Amp" part="LM324" description="" />'
        f'<sheetpath names="{sheet}" tstamps="{sheet}" /><tstamps>{" ".join(uuids)}</tstamps>'
        f"<units>{unit_text}</units></comp>"
    )


def test_a_pin_on_two_nets():
    # U1-4 is on +5V and on GND (the common pin of two units on different nets). The
    # +5V side of U1-4 goes to +3V3: a change, also with the pin on two nets.
    comps = [multi("U1", ["u1"]), comp("R1"), comp("C1", "100n")]
    nets_a = {
        "+5V": [node("U1", "4"), node("R1", "1")],
        "GND": [node("U1", "4"), node("C1", "2")],
        "+3V3": [node("C1", "1")],
    }
    nets_b = {
        "+5V": [node("R1", "1")],
        "GND": [node("U1", "4"), node("C1", "2")],
        "+3V3": [node("C1", "1"), node("U1", "4")],
    }
    a = read_netlist(xml(comps, nets_a), "a")
    r = compare(a, read_netlist(xml(comps, nets_b), "b"))
    assert len(r.net_changes) == 1, r
    group = r.net_changes[0]
    assert group.before == {"+3V3": ["C1-1"], "+5V": ["R1-1", "U1-4"], "GND": ["C1-2", "U1-4"]}
    assert group.after == {"+3V3": ["C1-1", "U1-4"], "+5V": ["R1-1"], "GND": ["C1-2", "U1-4"]}
    # The same netlist: no change, three nets.
    same = compare(a, a)
    assert not same.net_changes and same.same_nets == 3


def test_units_on_more_sheets_keep_the_reference():
    # U1A on /s1/ and U1B on /s2/: KiCad writes the comp of the first sheet. After the
    # delete of U1A, the comp of U1 comes from /s2/ with other UUIDs.
    nets = {"/A": [node("U1", "1")]}
    before = read_netlist(xml([multi("U1", ["u1a"], "/s1/")], nets), "a")
    after = read_netlist(xml([multi("U1", ["u1b"], "/s2/")], nets), "b")
    r = compare(before, after)
    assert not r.added and not r.removed and not r.renamed
    assert r.changed == [("U1", [("sheet", "/s1/", "/s2/")])]


def test_a_new_reference_is_not_taken_twice():
    # R1 (UUID a1) becomes R2, and a new component takes R1: no match by the reference.
    before = read_netlist(xml([comp("R1")], {"/A": [node("R1", "1")]}), "a")
    after = read_netlist(
        xml(
            [comp("R2", uuid="a1"), comp("R1", uuid="z9")],
            {"/A": [node("R2", "1"), node("R1", "1")]},
        ),
        "b",
    )
    r = compare(before, after)
    assert r.renamed == [("R1", "R2")] and [c.reference for c in r.added] == ["R1"]


def test_an_annotation_that_is_not_complete():
    # Two "R?" on one sheet are one comp with two UUIDs (makeSymbols); a reference with
    # more UUIDs than units is two symbols with one reference on one sheet.
    with pytest.raises(InputError, match=r"not complete: R\?"):
        read_netlist(xml([comp("R?", uuid="b1 b2")], {}), "x")
    with pytest.raises(InputError, match="not complete: U1"):
        read_netlist(xml([multi("U1", ["a", "b", "c"], units=2)], {}), "x")
    # All units of a package on one sheet: no error.
    read_netlist(xml([multi("U1", ["a", "b", "c", "d"])], {}), "x")


def test_the_order_of_the_groups_and_the_renames():
    # StrNumCmp: /N2 before /N10.
    comps = [comp("R1"), comp("R2"), comp("C1")]
    nets_a = {"/N10": [node("R1", "1")], "/N2": [node("R2", "1")], "x": [node("C1", "1")]}
    nets_b = {"/N10b": [node("R1", "1")], "/N2b": [node("R2", "1")], "x": [node("C1", "1")]}
    r = compare(read_netlist(xml(comps, nets_a), "a"), read_netlist(xml(comps, nets_b), "b"))
    assert r.net_renames == [("/N2", "/N2b"), ("/N10", "/N10b")]


def test_the_tool_refuses_a_nightly_netlist(tmp_path):
    before = tmp_path / "a.xml"
    before.write_bytes(xml(BASE_COMPS, BASE_NETS, tool="Eeschema 10.99.0-100-gabc"))
    answer = asyncio.run(netlist.compare_netlists(str(before), str(before)))
    assert answer.startswith("❌") and "KiCad 10.99.0-100-gabc" in answer, answer
