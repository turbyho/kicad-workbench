"""Tests of the references to the fields of other symbols in a text, as the dialogs of
the schematic editor of KiCad 10 save them (SCHEMATIC::ConvertRefsToKIIDs), and of the
text of the new labels (DIALOG_LABEL_PROPERTIES, SCH_DRAWING_TOOLS::createNewLabel)."""

import asyncio
import json
from pathlib import Path

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.parsers.cross_references import (
    cross_references,
    refs_to_kiids,
    symbol_paths,
)
from kicad_workbench.parsers.sch_instances import placed_instances
from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools.schematic_editor import (
    add_global_label,
    add_hierarchical_label,
    add_label,
)

ROOT = "11111111-1111-4111-8111-111111111111"
SUB = "22222222-2222-4222-8222-222222222222"
R1 = "33333333-3333-4333-8333-333333333333"
U1 = "44444444-4444-4444-8444-444444444444"
SUB_FILE = "55555555-5555-4555-8555-555555555555"
KICAD10, KICAD9 = "20260306", "20250114"
PATHS = {"R1": "/a/b", "U1A": "/a/c"}


def convert(text: str) -> str:
    return refs_to_kiids(text, PATHS.get)


class TestRefsToKiids:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("${R1:VALUE}", "${/a/b:VALUE}"),
            ("x ${R1:VALUE} y ${R1:Footprint}", "x ${/a/b:VALUE} y ${/a/b:Footprint}"),
            # The part after the first colon stays (a field and a variant).
            ("${R1:MPN:Lite}", "${/a/b:MPN:Lite}"),
            # No colon: a text variable, not a cross reference.
            ("${R1}", "${R1}"),
            # A reference that no symbol has stays.
            ("${R2:VALUE}", "${R2:VALUE}"),
            # The unit is part of the reference of a symbol of more than one unit.
            ("${U1A:VALUE} ${U1:VALUE}", "${/a/c:VALUE} ${U1:VALUE}"),
            # Escaped expressions stay, with their nested braces.
            ("\\${R1:VALUE}", "\\${R1:VALUE}"),
            ("\\@{${R1:VALUE}} ${R1:VALUE}", "\\@{${R1:VALUE}} ${/a/b:VALUE}"),
            # A "{" after a markup character opens one more level.
            ("${R1:A_{1}}", "${/a/b:A_{1}}"),
            # A plain "{" opens no level: the first "}" closes the name.
            ("${R1:A{1}}", "${/a/b:A{1}}"),
            # With no closing brace, the name ends at the end, and KiCad adds the "}".
            ("${R1:VALUE", "${/a/b:VALUE}"),
            ("${", "${}"),
            ("$ {R1:VALUE}", "$ {R1:VALUE}"),
            ("", ""),
        ],
    )
    def test_conversion(self, text, expected):
        assert convert(text) == expected

    def test_cross_references(self):
        assert cross_references("${R1:VALUE} ${A} \\${U1:X} ${U1A:B:C}") == ["R1", "U1A"]
        assert cross_references("no variable") == []


def _symbol(reference: str, uuid: str, unit: int, paths: list[tuple[str, str]], lib="A:R"):
    instances = "".join(
        f'\t\t\t\t(path "{path}"\n\t\t\t\t\t(reference "{ref}")\n\t\t\t\t\t(unit {unit})\n\t\t\t\t)\n'
        for path, ref in paths
    )
    return (
        f'\t(symbol\n\t\t(lib_id "{lib}")\n\t\t(at 100 50 0)\n\t\t(unit {unit})\n'
        f'\t\t(property "Reference" "{reference}"\n\t\t\t(at 100 45 0)\n\t\t)\n'
        f'\t\t(property "Value" "1k"\n\t\t\t(at 100 55 0)\n\t\t)\n'
        f'\t\t(uuid "{uuid}")\n'
        f'\t\t(instances\n\t\t\t(project "board"\n{instances}\t\t\t)\n\t\t)\n\t)\n'
    )


LIB = (
    '\t(lib_symbols\n\t\t(symbol "A:R"\n\t\t\t(symbol "R_1_1")\n\t\t)\n'
    '\t\t(symbol "A:LM358"\n\t\t\t(symbol "LM358_1_1")\n\t\t\t(symbol "LM358_2_1")\n\t\t)\n\t)\n'
)


def write_project(folder: Path, root_items: str, sub_items: str = "", version=KICAD10, size=None):
    sheet = ""
    if sub_items:
        sheet = (
            f'\t(sheet\n\t\t(at 1 1)\n\t\t(size 2 2)\n\t\t(uuid "{SUB}")\n'
            '\t\t(property "Sheetname" "S"\n\t\t\t(at 0 0 0)\n\t\t)\n'
            '\t\t(property "Sheetfile" "sub.kicad_sch"\n\t\t\t(at 0 0 0)\n\t\t)\n\t)\n'
        )
        (folder / "sub.kicad_sch").write_text(
            f'(kicad_sch\n\t(version {version})\n\t(generator "eeschema")\n\t(uuid "{SUB_FILE}")\n'
            f"{LIB}{sub_items})\n",
            encoding="utf-8",
        )
    path = folder / "board.kicad_sch"
    path.write_text(
        f'(kicad_sch\n\t(version {version})\n\t(generator "eeschema")\n\t(uuid "{ROOT}")\n'
        f"{LIB}{root_items}{sheet})\n",
        encoding="utf-8",
    )
    settings = {} if size is None else {"schematic": {"drawing": {"default_text_size": size}}}
    (folder / "board.kicad_pro").write_text(json.dumps(settings), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def no_app_settings(monkeypatch, tmp_path, kicad_version):
    """KiCad with no application settings: the default text size is 50 mils."""
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad-config"))


class TestSymbolPaths:
    def test_paths_of_the_hierarchy(self, tmp_path, kicad_version):
        root = _symbol("R1", R1, 1, [(f"/{ROOT}", "R1")])
        sub = _symbol("U1", U1, 1, [(f"/{ROOT}/{SUB}", "U1")], lib="A:LM358")
        path = write_project(tmp_path, root, sub)
        placed, _screens, problems = placed_instances(
            path.with_suffix(".kicad_pro"), kicad_version, "gui"
        )
        assert problems == []
        paths = symbol_paths(placed)
        assert paths("R1") == f"/{ROOT}/{R1}"
        assert paths("U1A") == f"/{ROOT}/{SUB}/{U1}"
        assert paths("U1") is None

    def test_a_duplicate_reference_is_refused(self, tmp_path, kicad_version):
        other = "66666666-6666-4666-8666-666666666666"
        root = _symbol("R1", R1, 1, [(f"/{ROOT}", "R1")]) + _symbol(
            "R1", other, 1, [(f"/{ROOT}", "R1")]
        )
        path = write_project(tmp_path, root)
        placed, _screens, _problems = placed_instances(
            path.with_suffix(".kicad_pro"), kicad_version, "gui"
        )
        with pytest.raises(InputError, match="2 symbols have this reference"):
            symbol_paths(placed)("R1")


def _label_texts(path: Path, kind: str) -> list[tuple[str, str]]:
    root = parse(path.read_text(encoding="utf-8"))
    return [
        (node.value(0, ""), node.first("effects").first("font").first("size").value(0, ""))
        for node in root.children(kind)
    ]


class TestLabels:
    def test_label_text_as_the_dialog_saves_it(self, tmp_path):
        path = write_project(tmp_path, _symbol("R1", R1, 1, [(f"/{ROOT}", "R1")]))
        out = asyncio.run(add_label(str(path), "SPI/MOSI ${R1:VALUE}", 50.8, 50.8))
        assert out.startswith("✅ Label 'SPI/MOSI ${R1:VALUE}' added"), out
        saved = f"SPI{{slash}}MOSI ${{/{ROOT}/{R1}:VALUE}}"
        assert f"The file has the text {saved!r}" in out
        assert _label_texts(path, "label") == [(saved, "1.27")]

    def test_default_text_size_of_the_project(self, tmp_path):
        path = write_project(tmp_path, "", size=60)
        out = asyncio.run(add_label(str(path), "NET", 50.8, 50.8))
        assert out.startswith("✅ Label 'NET' added"), out
        assert "The file has the text" not in out
        assert _label_texts(path, "label") == [("NET", "1.524")]

    def test_global_and_hierarchical_label(self, tmp_path):
        path = write_project(tmp_path, _symbol("R1", R1, 1, [(f"/{ROOT}", "R1")]), size=60)
        out = asyncio.run(add_global_label(str(path), "", "", "A/B", x=50.8, y=50.8))
        assert out.startswith("✅ Global label 'A/B'"), out
        out = asyncio.run(add_hierarchical_label(str(path), "", "", "${R1:VALUE}", x=50.8, y=63.5))
        assert out.startswith("✅ Hierarchical label '${R1:VALUE}'"), out
        assert _label_texts(path, "global_label") == [("A{slash}B", "1.524")]
        assert _label_texts(path, "hierarchical_label") == [(f"${{/{ROOT}/{R1}:VALUE}}", "1.524")]

    def test_a_file_of_kicad_9_keeps_the_text(self, tmp_path):
        path = write_project(tmp_path, "", version=KICAD9, size=60)
        out = asyncio.run(add_label(str(path), "A/B", 50.8, 50.8))
        assert out.startswith("✅"), out
        assert _label_texts(path, "label") == [("A/B", "1.27")]

    def test_a_duplicate_reference_writes_no_label(self, tmp_path):
        other = "66666666-6666-4666-8666-666666666666"
        root = _symbol("R1", R1, 1, [(f"/{ROOT}", "R1")]) + _symbol(
            "R1", other, 1, [(f"/{ROOT}", "R1")]
        )
        path = write_project(tmp_path, root)
        before = path.read_text(encoding="utf-8")
        out = asyncio.run(add_label(str(path), "${R1:VALUE}", 50.8, 50.8))
        assert out.startswith("❌ The text refers to R1, and 2 symbols have this reference"), out
        assert path.read_text(encoding="utf-8") == before
