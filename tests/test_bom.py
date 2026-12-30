"""Tests of the BOM (utils/bom.py, tools/bom.py) with a CSV file as KiCad writes it."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.tools import bom as tools
from kicad_workbench.utils import bom
from kicad_workbench.utils.bom import Bom
from kicad_workbench.utils.session import KicadError, Source

CSV = '"Reference","Value","DNP","MPN","${QUANTITY}"\n"R1","10k\u2028x","","","1"\n"U2","A,B","DNP","","1"\n'


def symbol(reference, value="", mpn=None):
    def item(name, text):
        return SimpleNamespace(name=name, text=SimpleNamespace(value=text))

    return SimpleNamespace(
        reference=reference,
        value=value,
        footprint_field=item("Footprint", ""),
        datasheet_field=item("Datasheet", ""),
        user_fields=[] if mpn is None else [item("MPN", mpn)],
    )


class FakeSchematic:
    def __init__(self, text=CSV, symbols=()):
        self.text, self.symbols = text, symbols

    def get_variants(self):
        return [SimpleNamespace(name="Lite", description="")]

    def get_symbols(self):
        return self.symbols

    def export_bom(self, file, settings, **options):
        self.fields = [(f.name, f.label, f.group_by) for f in settings.fields]
        self.options = options
        if self.text:
            Path(file).write_text(self.text, encoding="utf-8", newline="")
        return SimpleNamespace(message="a reason" if not self.text else "")


@pytest.fixture
def needs_kipy():
    pytest.importorskip("kipy.schematic_jobs", reason="needs kicad-python for KiCad 11")


def test_the_generated_fields_have_labels_with_no_sign(needs_kipy):
    schematic = FakeSchematic()
    found = bom.export_bom(schematic, ["Reference", "${DNP}", "DNP", "QUANTITY", "*"], ["DNP"])
    assert schematic.fields == [
        ("Reference", "Reference", False),
        ("${DNP}", "DNP", True),
        ("${QUANTITY}", "QUANTITY", False),
        ("*", "*", False),
    ]
    assert schematic.options["group_symbols"] is True
    assert found.header == ["Reference", "Value", "DNP", "MPN", "QUANTITY"]
    assert found.rows[0][1] == "10k\u2028x" and len(found.rows) == 2


def test_a_wrong_group_or_variant_is_refused(needs_kipy):
    with pytest.raises(bom.InputError, match="add MPN to fields"):
        bom.export_bom(FakeSchematic(), ["Reference", "*"], ["MPN"])
    with pytest.raises(bom.InputError, match="no variant 'lite'. Its variants: Lite"):
        bom.export_bom(FakeSchematic(), ["Reference"], [], variant="lite")


def test_no_file_from_kicad_is_an_error(needs_kipy):
    with pytest.raises(KicadError, match="a reason"):
        bom.export_bom(FakeSchematic(text=""), ["Reference"], [])


def test_the_units_with_different_fields():
    symbols = [
        symbol("U2", "A", "X"),
        symbol("U2", "B"),
        symbol("U1", "A", "X"),
        symbol("U1", "A", "Y"),
    ]
    symbols += [symbol("U?", "C"), symbol("U?", "D"), symbol("#PWR1", "E"), symbol("#PWR1", "F")]
    assert bom.unit_conflicts(FakeSchematic(symbols=symbols)) == [
        "U1 MPN: 'X' | 'Y'",
        "U2 Value: 'A' | 'B'",
    ]


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project, and an export that gives always the same BOM."""
    for suffix in (".kicad_pro", ".kicad_sch"):
        (tmp_path / f"demo{suffix}").touch()
    result = SimpleNamespace(
        bom=Bom(b"data", ["Reference", "MPN"], [["R1", ""], ["R2", ""]]), called=None
    )

    class Opened:
        api, source = None, Source(True)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    def export(api, *arguments):
        result.called = arguments
        return result.bom

    monkeypatch.setattr(tools, "open_schematic", lambda project: Opened())
    monkeypatch.setattr(tools, "export", export)
    result.path = tmp_path
    return result


async def test_the_csv_file_is_in_the_project_folder(project):
    text = await tools.export_bom(str(project.path), output_path="bom.csv")
    assert (project.path / "bom.csv").read_bytes() == b"data"
    assert f"The CSV file is written: `{project.path / 'bom.csv'}`" in text
    assert project.called == (list(tools.DEFAULT_FIELDS), [], False, "")
    assert "is replaced" in await tools.export_bom(str(project.path), output_path="bom.csv")


async def test_the_answer_is_short_when_the_file_has_all_rows(project):
    project.bom.rows[:] = [[f"R{number}", ""] for number in range(1, 13)]
    text = await tools.export_bom(str(project.path), output_path="bom.csv")
    assert "12 rows. The file has all of them, this answer the first 10." in text
    assert "| R10 |" in text and "| R11 |" not in text and "not complete" not in text
    assert "| R12 |" in await tools.export_bom(str(project.path))


async def test_an_output_that_is_no_csv_file_is_refused(project):
    text = await tools.export_bom(str(project.path), output_path="demo.kicad_sch")
    assert text.startswith("❌ The output must be a .csv file")
    text = await tools.export_bom(str(project.path), output_path="no/way/bom.csv")
    assert text.startswith("❌ The folder of the output does not exist")
    assert project.called is None


async def test_the_folder_of_the_file_is_made(project):
    text = await tools.export_bom(str(project.path), output_path="out/bom.csv")
    assert "The CSV file is written" in text
    assert [file.name for file in project.path.glob("out/*")] == ["bom.csv"]


async def test_the_warnings(project):
    text = await tools.export_bom(str(project.path))
    assert "No file is written" in text and "2 rows." in text and "⚠️" not in text
    text = await tools.export_bom(str(project.path), fields=["Reference", "MPN"])
    assert "⚠️ No row has a value in MPN. Make sure that the name is the name of a field." in text
    many = [f"U{n} MPN: 'X' | 'Y'" for n in range(25)]
    project.bom = Bom(b"", ["Reference"], [], ["Lite"], many, "a message")
    text = await tools.export_bom(str(project.path))
    assert "This is the default variant. The variants of the design: Lite." in text
    assert "⚠️ KiCad tells about this BOM: a message" in text
    assert "- U19 MPN" in text and "- U20 MPN" not in text and "- and 5 more" in text
    assert "The BOM has no rows." in text
