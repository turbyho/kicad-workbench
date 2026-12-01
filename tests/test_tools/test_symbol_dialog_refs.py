"""Tests of the references to other symbols in the fields after the tools of the Symbol
Properties dialog of KiCad 10 (set_symbol_fields, set_symbol_attributes,
set_symbol_orientation): the dialog shows each text with ConvertKIIDsToRefs and the
tools save the texts with ConvertRefsToKIIDs, also with no variant (user decision,
2026-12-01: the dialog of KiCad 10.0.8 with no variant saves the shown text, a defect of
KiCad 10 that the tools do not copy). spike/kicad-versions/symbol_dialog_check.py
compares the KIID paths with the GUI of KiCad 10.0.8 and 10.0.7."""

import asyncio
import json
from pathlib import Path

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.parsers.cross_references import kiids_to_refs, symbol_references
from kicad_workbench.parsers.sch_instances import placed_instances
from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import symbol_fields, symbol_orientation
from kicad_workbench.tools.symbol_fields import (
    AttributeChange,
    FieldChange,
    SymbolAttributes,
    set_symbol_attributes,
    set_symbol_fields,
)

ROOT = "11111111-1111-4111-8111-111111111111"
SUB = "22222222-2222-4222-8222-222222222222"
R1 = "33333333-3333-4333-8333-333333333333"
R2 = "44444444-4444-4444-8444-444444444444"
U1 = "55555555-5555-4555-8555-555555555555"
KIID = f"${{/{ROOT}/{R1}:VALUE}}"
LIB = (
    '\t(lib_symbols\n\t\t(symbol "A:R"\n\t\t\t(symbol "R_1_1")\n\t\t)\n'
    '\t\t(symbol "A:LM358"\n\t\t\t(symbol "LM358_1_1")\n\t\t\t(symbol "LM358_2_1")\n\t\t)\n\t)\n'
)


def symbol(reference: str, uuid: str, note: str = "", lib="A:R", unit=1, variant="") -> str:
    note_text = f'\t\t(property "Note" "{note}"\n\t\t\t(at 100 60 0)\n\t\t)\n' if note else ""
    return (
        f'\t(symbol\n\t\t(lib_id "{lib}")\n\t\t(at 100 50 0)\n\t\t(unit {unit})\n'
        "\t\t(exclude_from_sim no)\n\t\t(in_bom yes)\n\t\t(on_board yes)\n"
        "\t\t(in_pos_files yes)\n\t\t(dnp no)\n"
        f'\t\t(uuid "{uuid}")\n'
        f'\t\t(property "Reference" "{reference}"\n\t\t\t(at 100 45 0)\n\t\t)\n'
        '\t\t(property "Value" "1k"\n\t\t\t(at 100 55 0)\n\t\t)\n'
        f"{note_text}"
        f'\t\t(instances\n\t\t\t(project "board"\n\t\t\t\t(path "/{ROOT}"\n'
        f'\t\t\t\t\t(reference "{reference}")\n\t\t\t\t\t(unit {unit})\n{variant}'
        "\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)\n"
    )


def write_project(folder: Path, items: str) -> Path:
    path = folder / "board.kicad_sch"
    path.write_text(
        f'(kicad_sch\n\t(version 20260306)\n\t(generator "eeschema")\n\t(uuid "{ROOT}")\n'
        f"{LIB}{items})\n",
        encoding="utf-8",
    )
    settings = {"schematic": {"variants": [{"name": "Lite", "description": ""}]}}
    (folder / "board.kicad_pro").write_text(json.dumps(settings), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch, tmp_path, kicad_version):
    async def version():
        return kicad_version

    monkeypatch.setattr(symbol_fields, "get_kicad_version", version)
    monkeypatch.setattr(symbol_orientation, "get_kicad_version", version)
    monkeypatch.setattr(symbol_orientation, "kicad_cli_version_sync", lambda: kicad_version)
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad-config"))


def note_and_variants(path: Path) -> tuple[str, list[str]]:
    content = path.read_text(encoding="utf-8")
    for node in parse(content).children("symbol"):
        props = {p.value(0, ""): p.value(1, "") for p in node.children("property")}
        if props["Reference"] == "R2":
            variants = [" ".join(content[v.start : v.end].split()) for v in node.walk("variant")]
            return props.get("Note", ""), variants
    raise AssertionError("no R2")


class TestKiidsToRefs:
    PATHS = {f"/{ROOT}/{R1}": "R1"}

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (KIID, "${R1:VALUE}"),
            (f"a {KIID} b ${{R1}}", "a ${R1:VALUE} b ${R1}"),
            # A path that names no symbol, and a reference text, stay.
            ("${/x/y:VALUE} ${R1:VALUE}", "${/x/y:VALUE} ${R1:VALUE}"),
            # Escaped expressions stay.
            (f"\\{KIID}", f"\\{KIID}"),
            # The name ends at the first "}" (no levels): the second "}" is plain text.
            (f"${{/{ROOT}/{R1}:A_{{1}}}}", "${R1:A_{1}}"),
            # With no "}", the name ends at the end, and KiCad adds the "}".
            (f"${{/{ROOT}/{R1}:VALUE", "${R1:VALUE}"),
        ],
    )
    def test_conversion(self, text, expected):
        assert kiids_to_refs(text, self.PATHS.get) == expected

    def test_references_of_the_project(self, tmp_path, kicad_version):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("U1", U1, lib="A:LM358", unit=2))
        placed, _screens, _problems = placed_instances(
            path.with_suffix(".kicad_pro"), kicad_version, "gui"
        )
        reference_of = symbol_references(placed)
        assert reference_of(f"/{ROOT}/{R1}") == "R1"
        assert reference_of(f"/{ROOT}/{U1}") == "U1B"  # with the unit (GetRef)
        assert reference_of(R1) == "R1"  # one KIID: the only sheet path of the symbol
        assert reference_of("/x/y") is None
        with pytest.raises(InputError, match="do not hold the symbol"):
            reference_of(f"/{SUB}/{R1}")
        with pytest.raises(InputError, match="no KIID"):
            reference_of("")


def fields(path: Path, variant: str = "", **values: str) -> str:
    change = FieldChange(reference="R2", fields=values, variant=variant)
    return asyncio.run(set_symbol_fields(str(path), [change]))


class TestSymbolProperties:
    def test_no_variant_keeps_the_kiid_path(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, KIID))
        out = fields(path, Value="2k")
        assert "| R2 | - | - | Note | " not in out, out
        assert "KIID path" not in out
        assert note_and_variants(path) == (KIID, [])

    def test_no_variant_converts_a_reference_text(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "${R1:VALUE}"))
        out = fields(path, Value="2k")
        assert "| R2 | - | - | Note | " in out, out
        assert "as the KIID path of that symbol (Note)" in out
        assert note_and_variants(path) == (KIID, [])

    def test_a_given_text_gets_the_kiid_path(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "x"))
        out = fields(path, Note="R1 is ${R1:VALUE}")
        assert "as the KIID path of that symbol (Note)" in out, out
        assert note_and_variants(path) == (f"R1 is {KIID}", [])

    def test_an_unknown_reference_stays(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "${R9:VALUE}"))
        out = fields(path, Value="2k", MPN="${R8:VALUE}")
        assert "KIID path" not in out, out
        content = path.read_text(encoding="utf-8")
        assert '"${R9:VALUE}"' in content and '"${R8:VALUE}"' in content

    def test_a_variant_converts_the_texts(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "${R1:VALUE}"))
        out = fields(path, "Lite", Value="1k")
        assert out.startswith("# Fields"), out
        # The text of the symbol gets the KIID path; the variant has no differential.
        assert note_and_variants(path) == (KIID, [])

    def test_a_variant_value_gets_the_kiid_path(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "x"))
        fields(path, "Lite", Note="R1 is ${R1:VALUE}")
        note, variants = note_and_variants(path)
        assert note == "x"
        assert variants == [
            f'(variant (name "Lite") (field (name "Note") (value "R1 is {KIID}") ) )'
        ]

    def test_attributes_with_no_variant(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "${R1:VALUE}"))
        change = AttributeChange(reference="R2", attributes=SymbolAttributes(dnp=True))
        out = asyncio.run(set_symbol_attributes(str(path), [change]))
        assert "as the KIID path of that symbol (Note)" in out, out
        assert note_and_variants(path) == (KIID, [])

    def test_orientation_converts_a_reference_text(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, "${R1:VALUE}"))
        out = asyncio.run(symbol_orientation.set_symbol_orientation(str(path), "R2", 0))
        assert out.startswith("✅ R2 has the orientation already"), out
        assert "as the KIID path of that symbol (Note)" in out
        assert note_and_variants(path) == (KIID, [])

    def test_orientation_keeps_the_kiid_path(self, tmp_path):
        path = write_project(tmp_path, symbol("R1", R1) + symbol("R2", R2, KIID))
        before = path.read_text(encoding="utf-8")
        out = asyncio.run(symbol_orientation.set_symbol_orientation(str(path), "R2", 0))
        assert out.startswith("✅ No change"), out
        assert path.read_text(encoding="utf-8") == before
