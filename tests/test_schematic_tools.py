"""Tests of the read tools (tools/schematic.py) with a netlist in the format of KiCad 11."""

from dataclasses import replace

import pytest

from kicad_workbench.tools import schematic as tools
from kicad_workbench.utils import tables
from kicad_workbench.utils.schematic_reader import Net, Pin, parse_netlist
from kicad_workbench.utils.session import Source
from kicad_workbench.utils.violations import CheckResult, Violation

NETLIST = """<?xml version="1.0" encoding="utf-8"?>
<export version="E">
  <design>
    <sheet number="1" name="/" tstamps="/"><title_block><title>Main | A</title>
      <company>ACME</company><rev>1.2</rev><date>2027-01-31</date>
      <comment number="1" value="" /><comment number="3" value="Test" />
      <source>demo.kicad_sch</source></title_block></sheet>
    <sheet number="2" name="/power/" tstamps="/1/"><title_block><title />
      <source>power.kicad_sch</source></title_block></sheet>
  </design>
  <components>
    <comp ref="R10"><value>10k</value><footprint>R:0603</footprint>
      <fields><field name="Footprint">R:0603</field><field name="Datasheet" />
        <field name="Description">Resistor</field><field name="MPN">RC0603</field></fields>
      <libsource lib="Device" part="R" description="" />
      <property name="exclude_from_bom" /><property name="dnp" />
      <sheetpath names="/power/" tstamps="/1/" /></comp>
    <comp ref="R2"><value>~</value>
      <fields><field name="Footprint" /></fields>
      <libsource lib="" part="R_1" description="" />
      <property name="exclude_from_board" />
      <sheetpath names="/" tstamps="/" />
      <units><unit name="A"><pins><pin num="2" /><pin num="1" /><pin num="M1" /></pins></unit></units>
    </comp>
  </components>
  <nets>
    <net code="1" name="/power/EN" class="Default">
      <node ref="R10" pin="1" pintype="passive" /><node ref="R2" pin="2" pinfunction="B_2" pintype="passive" />
    </net>
    <net code="2" name="GND" class="Power"><node ref="R2" pin="1" pinfunction="1" pintype="passive" /></net>
  </nets>
</export>
"""


@pytest.fixture
def read(monkeypatch):
    def use(source=None, message=""):
        netlist = parse_netlist(NETLIST, message)
        monkeypatch.setattr(
            tools, "_read", lambda project: ("demo", source or Source(False), netlist)
        )

    use()
    return use


async def test_the_sheets_and_the_numbers(read):
    text = await tools.get_schematic_info("x")
    assert "2 sheets, 2 components, 2 nets." in text
    assert "- DNP: 1 component\n- not in BOM: 1 component\n- not on board: 1 component" in text
    assert (
        "| / | demo.kicad_sch | Main \\| A | 1.2 | 2027-01-31 | ACME | 3: Test |" in text
        and "variants" not in text
    )


async def test_the_variants_of_the_design(monkeypatch):
    netlist = replace(parse_netlist(NETLIST), variants={"Lite": "", "Pro": "With GPS"})
    monkeypatch.setattr(tools, "_read", lambda project: ("demo", Source(False), netlist))
    text = await tools.get_schematic_info("x")
    assert "- The variants of the design: Lite, Pro (With GPS)" in text


async def test_the_components_are_in_the_natural_order(read):
    text = await tools.list_components("x")
    assert text.index("| R2 |") < text.index("| R10 |")
    assert "| R2 |  |  | R_1 | / | not on board |" in text
    assert "| R10 | 10k | R:0603 | Device:R | /power/ | DNP, not in BOM |" in text


async def test_a_match_is_for_the_full_text(read):
    assert "1 with a match" in await tools.list_components("x", match="r2")
    assert "1 with a match" in await tools.list_components("x", match="*0603")
    assert "No match in 2 components." in await tools.list_components("x", match="060")


def test_a_bracket_is_a_normal_character():
    assert tables.matches("Symbol U3 [LM358]", "Symbol U3 [LM358]")
    assert tables.matches("/d[?]", "/D[7]") and not tables.matches("/D[0-9]", "/D7")


async def test_the_answer_tells_what_a_variant_changes_and_the_wrong_references(monkeypatch):
    netlist = parse_netlist(NETLIST)
    changed = {"Lite": ["Value: 77k", "dnp: yes"]}
    netlist = replace(
        netlist,
        components=[replace(item, variants=changed) for item in netlist.components],
        wrong_references="References with no number: R?.",
    )
    monkeypatch.setattr(tools, "_read", lambda project: ("demo", Source(False), netlist))
    text = await tools.get_component("demo", netlist.components[0].reference)
    assert "- Variant Lite: Value: 77k; dnp: yes" in text
    assert "⚠️ The annotation is not complete. References with no number: R?." in text


async def test_a_component_has_its_fields_and_nets(read):
    text = await tools.get_component("x", "r2")
    assert "| 1 |  | passive | GND |  |" in text
    assert "| 2 | B | passive | /power/EN | R10.1 |" in text
    assert "⚠️ These pins of the symbol are not in the netlist of KiCad: M1." in text
    assert "⚠️" not in await tools.get_component("x", "R10")
    assert "- MPN: RC0603" in await tools.get_component("x", "R10")
    assert (await tools.get_component("x", "U1")).startswith(
        "❌ The schematic has no component 'U1'"
    )


async def test_the_nets_of_a_name_a_pin_or_a_component(read):
    assert "| GND | Power | 1 | R2.1 |" in await tools.list_nets("x", match="gnd")
    assert "1 with a match" in await tools.list_nets("x", match="R10.1")
    assert "2 nets.\n" in await tools.list_nets("x", match="R2")


def test_a_large_net_has_a_part_of_its_pins():
    net = Net("GND", "", [Pin(f"C{n}", "2", "", "") for n in range(1, 31)])
    assert tools._pins(net, "").endswith("C20.2 and 10 more")
    assert tools._pins(net, "C30").startswith("C30.2, C1.2, ")
    assert "more" not in tools._pins(net, "gnd") and "more" not in tools._pins(net, "C*")


async def test_a_long_list_tells_the_next_call(read, monkeypatch):
    monkeypatch.setattr(tables, "ROW_LIMIT", 1)
    text = await tools.list_nets("x")
    assert "This answer has the rows 1 to 1" in text and "start=2" in text
    assert "start=" not in await tools.list_nets("x", start=2)
    assert (await tools.list_nets("x", start=3)).startswith("❌ start is 3")
    assert (await tools.list_nets("x", start=0)).startswith("❌ start must be 1")


async def test_the_answer_tells_its_source_and_the_message_of_kicad(read):
    read(Source(True, modified=True), "The schematic has annotation errors")
    text = await tools.list_nets("x")
    assert "the open window of KiCad (with changes that are not saved)" in text
    assert "⚠️ KiCad tells about this schematic: The schematic has annotation errors" in text
    assert "variant" not in text
    read(Source(True, variant="Lite"))
    assert "It shows the variant 'Lite'." in await tools.list_nets("x")
    read(Source(False, locked=True))
    assert "changes that are not saved are not in this result" in await tools.list_nets("x")


async def test_an_error_of_the_path(tmp_path):
    assert (await tools.list_nets(str(tmp_path / "no.kicad_pro"))).startswith(
        "❌ The file does not exist"
    )


@pytest.fixture
def check(monkeypatch):
    def use(*violations, ignored=0):
        result = CheckResult(list(violations), ignored)
        monkeypatch.setattr(tools, "_check", lambda project: ("demo", Source(True, True), result))

    return use


def violation(severity, rule="r", item="Symbol U3 pin 4 [EN]", sheet="/"):
    return Violation(severity, rule, "Text", sheet, (1.27, 100.0), [item, "Wire"])


async def test_the_errors_are_first(check):
    check(violation("excluded"), violation("warning", "w"), violation("error", "e"), ignored=1)
    text = await tools.run_erc("x")
    assert "1 error, 1 warning, 1 excluded violation." in text and "✅" not in text
    assert "The project ignores 1 check (severity Ignore" in text
    assert "the open window of KiCad (with changes that are not saved)" in text
    row = "| error | e | Text | / | 1.27, 100 | Symbol U3 pin 4 [EN]; Wire |"
    assert (
        text.index(row) < text.index("| warning | w | Text") < text.index("| excluded | r | Text")
    )


async def test_a_match_is_for_a_severity_a_rule_or_an_item(check):
    check(violation("error", "e", "Symbol U30 pin 1"), violation("warning", "w"))
    for pattern in ("ERROR", "e", "*symbol u30 *"):
        assert "2 violations, 1 with a match." in await tools.run_erc("x", match=pattern)
    assert "No match in 2 violations." in await tools.run_erc("x", match="U3")


async def test_no_error_and_no_warning(check):
    check(ignored=3)
    text = await tools.run_erc("x")
    assert "✅ 0 errors, 0 warnings, 0 excluded violations." in text and "ignores 3 checks" in text
    check(violation("excluded"))
    assert "✅ 0 errors, 0 warnings, 1 excluded violation." in await tools.run_erc("x")
    check(violation("other"))
    text = await tools.run_erc("x")
    assert "✅" not in text and "⚠️ 1 violation with an unknown severity." in text
