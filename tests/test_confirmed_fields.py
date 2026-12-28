"""Tests of the comparison with the last confirmation (utils/confirmed_fields.py) and its tool."""

from types import SimpleNamespace

import pytest

from kicad_workbench.tools import field_check as tools
from kicad_workbench.utils import confirmed_fields
from kicad_workbench.utils.bom import Bom
from kicad_workbench.utils.confirmed_fields import Check, Finding, check_fields, items
from kicad_workbench.utils.session import Source

OWN = {
    "Value": "value_field",
    "Footprint": "footprint_field",
    "Datasheet": "datasheet_field",
    "Description": "description_field",
}


def item(name, text):
    return SimpleNamespace(name=name, text=SimpleNamespace(value=text))


def symbol(reference, unit=1, variants=None, **fields):
    """A symbol of kicad-python. variants: the own fields of each variant."""
    records = [SimpleNamespace(name=n, fields=texts) for n, texts in (variants or {}).items()]
    own = {attribute: item(name, fields.pop(name, "")) for name, attribute in OWN.items()}
    return SimpleNamespace(
        reference=reference,
        unit=unit,
        user_fields=[item(name, text) for name, text in fields.items()],
        proto=SimpleNamespace(variants=SimpleNamespace(variants=records)),
        **own,
    )


def run(monkeypatch, symbols, rows=None, names=()):
    """check_fields with a BOM that has the first unit of each symbol, or the given rows."""

    def texts(found, variant):
        placed = SimpleNamespace(
            reference=found.reference, **{a: getattr(found, a) for a in OWN.values()}
        )
        fields = {n: getattr(placed, a).text.value for n, a in OWN.items()}
        fields |= {f.name: f.text.value for f in found.user_fields}
        for record in found.proto.variants.variants:
            if record.name == variant:
                fields |= record.fields
        return {"Reference": found.reference, **fields}

    def export(schematic, fields, group_by, variant=""):
        lines = rows or list({s.reference: texts(s, variant) for s in reversed(symbols)}.values())
        header = list(dict.fromkeys(name for line in lines for name in line))
        cells = [[line.get(name, "") for name in header] for line in lines]
        return Bom(b"", header, cells, list(names))

    monkeypatch.setattr(confirmed_fields, "export_bom", export)
    schematic = SimpleNamespace(iter_sheets=lambda: [1], get_symbols=lambda sheet_path: symbols)
    return check_fields(schematic)


def parts(value="10k", mpn="A", value_confirmed="10k", mpn_confirmed="A"):
    texts = {"MPN": mpn, "Value_Confirmed": value_confirmed, "MPN_Confirmed": mpn_confirmed}
    return {"Value": value, **texts}


@pytest.mark.parametrize(
    ("fields", "state", "text"),
    [
        (parts(), "confirmed", ""),
        (parts("10k  1%", value_confirmed="10k 1%"), "confirmed", ""),
        (parts(mpn='"A"; B', mpn_confirmed="A, B"), "confirmed", ""),
        (parts(mpn="BC847B,215", mpn_confirmed='"BC847B,215"'), "confirmed", ""),
        (parts(mpn="-", mpn_confirmed="-"), "confirmed", ""),
        (parts(mpn="B"), "changed", "MPN 'A' → 'B'"),
        (parts(mpn="a"), "changed", "MPN 'A' → 'a'"),
        (parts(mpn="B, A", mpn_confirmed="A, B"), "changed", "MPN 'A, B' → 'B, A'"),
        (parts(mpn=""), "changed", "MPN 'A' → ''"),
        (
            parts("10 k"),
            "changed",
            "Value '10k' → '10 k'; MPN 'A' is the same: is it still correct?",
        ),
        (parts("1k", "B"), "changed", "Value '10k' → '1k'; MPN 'A' → 'B'"),
        (parts("1k", mpn_confirmed=""), "changed", "Value '10k' → '1k'"),
        (parts(value_confirmed="", mpn_confirmed=""), "not confirmed", ""),
        (parts(mpn_confirmed="~"), "not confirmed", ""),
        ({"Value": "10k", "MPN": "A"}, "not confirmed", ""),
        ({"Value": "10k"}, "no MPN", ""),
        (parts(mpn="TBD", mpn_confirmed=""), "no MPN", ""),
    ],
)
def test_the_state_of_a_component(monkeypatch, fields, state, text):
    (finding,) = run(monkeypatch, [symbol("R1", **fields)]).findings
    assert (finding.reference, finding.state, finding.text) == ("R1", state, text)
    if state in ("changed", "not confirmed"):
        assert finding.write == {"MPN_Confirmed": fields["MPN"], "Value_Confirmed": fields["Value"]}
    else:
        assert finding.write == {}


def test_the_items_of_an_mpn():
    assert items('A , "B" ;; TBD') == ["A", "B"] and items(" ~ ") == []


def test_other_names_of_the_fields(monkeypatch):
    fields = {"Value": "10k", "Manufacturer_Part_Number": "A", "Value Confirmed": "", "MP": "A"}
    (finding,) = run(monkeypatch, [symbol("R1", **fields)]).findings
    assert finding.state == "not confirmed"
    assert finding.write == {"MPN_Confirmed": "A", "Value Confirmed": "10k"}


def test_two_mpn_fields_that_are_not_equal(monkeypatch):
    check = run(monkeypatch, [symbol("R1", Value="10k", MP="B", MPN="A")])
    assert check.conflicts == ["R1: MPN is 'A', MP is 'B'"] and check.findings == []


def test_units_with_different_fields(monkeypatch):
    units = [symbol("U1", 1, Value="X", MPN="A"), symbol("U1", 2, Value="X")]
    check = run(monkeypatch, units, names=["Lite"])
    assert check.conflicts == ["U1: MPN is 'A' | '' in its units"] and check.findings == []


def test_units_that_are_different_only_in_a_variant(monkeypatch):
    units = [symbol("U1", 1, {"Lite": {"MPN": "B"}}, **parts()), symbol("U1", 2, **parts())]
    check = run(monkeypatch, units, names=["Lite"])
    assert check.conflicts == ["U1 (variant 'Lite'): MPN is 'B' | 'A' in its units"]
    assert [f.state for f in check.findings] == ["confirmed"]


def test_a_variant_is_there_only_with_a_difference(monkeypatch):
    symbols = [
        symbol("R1", variants={"Lite": {"MPN": "B"}}, **parts()),
        symbol("R2", variants={"Lite": {"MPN": "B", "MPN_Confirmed": "B"}}, **parts()),
        symbol("R10", **parts(mpn="C")),
    ]
    check = run(monkeypatch, symbols, names=["Lite"])
    assert [(f.reference, f.variant, f.state) for f in check.findings] == [
        ("R1", "", "confirmed"),
        ("R1", "Lite", "changed"),
        ("R2", "", "confirmed"),
        ("R10", "", "changed"),
    ]


def test_references_that_are_not_one_component(monkeypatch):
    symbols = [symbol("R?", Value="1k"), symbol("C1"), symbol("C1"), symbol("#PWR01")]
    check = run(monkeypatch, symbols)
    assert check.findings == [] and check.skipped == []
    assert "C1: more than one component" in check.conflicts[0]
    assert "R?: it is not annotated" in check.conflicts[1]


def test_a_component_that_is_not_in_the_bom(monkeypatch):
    symbols = [symbol("H1", Value="Hole"), symbol("R1", **parts())]
    rows = [{"Reference": "R1", **parts()}]
    check = run(monkeypatch, symbols, rows)
    assert check.skipped == ["H1"] and [f.reference for f in check.findings] == ["R1"]


async def answer(monkeypatch, **values):
    fields = {"findings": [], "conflicts": [], "skipped": [], "variants": [], "messages": []}
    check = Check(**(fields | values))
    monkeypatch.setattr(tools, "_check", lambda project: ("demo", Source(True), check))
    return await tools.check_symbol_fields("x")


async def test_the_answer_is_good_only_when_all_is_confirmed(monkeypatch):
    good = Finding("R1", "", "confirmed")
    text = await answer(monkeypatch, findings=[good], skipped=["H1"])
    assert "✅ 1 component checked" in text and "Not in the BOM, not checked: H1." in text
    assert "✅" not in await answer(monkeypatch, findings=[good], conflicts=["U1: a"])
    assert "✅" not in await answer(monkeypatch, findings=[good, Finding("R2", "", "no MPN")])
    assert "The BOM has no components." in await answer(monkeypatch)


async def test_the_answer_has_the_fields_to_write(monkeypatch):
    changed = Finding("R1", "Lite", "changed", "MPN 'A' → 'B'", {"MPN_Confirmed": "B"})
    text = await answer(monkeypatch, findings=[changed], variants=["Lite"])
    assert "changed: 1, not confirmed: 0, no MPN: 0, confirmed: 0, with a conflict: 0" in text
    row = "| R1 (variant 'Lite') | changed | MPN 'A' → 'B' | {\"MPN_Confirmed\": \"B\"} |"
    assert row in text and "only after the user confirmed them" in text
