"""Tests of the change of a schematic (utils/schematic_edit.py) and of set_symbol_fields."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import schematic_edit as tools
from kicad_workbench.utils import schematic_edit
from kicad_workbench.utils.component_attributes import AttributeWrite
from kicad_workbench.utils.component_fields import FieldWrite
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.session import OpenDocument, Source

NEW = 20261130


def sheet(filename, *children):
    return SimpleNamespace(name=filename, filename=filename, children=children)


class FakeSchematic:
    def __init__(self, root):
        self.root, self.saves, self.variants = root, 0, {"Lite": ""}
        self.others = []  # More top-level sheets.
        self.drawing_sheet = None

    def get_hierarchy(self):
        return SimpleNamespace(top_level_sheets=[self.root, *self.others])

    def iter_sheets(self):
        yield self.root

    def get_page_settings(self):
        return SimpleNamespace(drawing_sheet="")

    def set_page_settings(self, settings):
        self.drawing_sheet = settings.drawing_sheet

    def save(self):
        self.saves += 1

    def get_variants(self):
        return [SimpleNamespace(name=n, description=d) for n, d in self.variants.items()]

    def add_variant(self, name, description=None):
        assert description != ""  # KiCad then loses the variant at the save.
        self.variants[name] = description or ""


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project with a sheet in a subfolder, and a way to open it."""

    def write(name, version=NEW):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(f'(kicad_sch\n\t(version {version})\n\t(paper "A4"))')

    for name in ("demo.kicad_pro", "demo.kicad_sch", "sub/a.kicad_sch", "sub/b.kicad_sch"):
        write(name)
    root = sheet("demo.kicad_sch", sheet("sub/a.kicad_sch", sheet("b.kicad_sch")))
    found = SimpleNamespace(
        project=Project(tmp_path, "demo"),
        write=write,
        schematic=FakeSchematic(root),
        source=Source(False),
        locked=False,
    )

    @contextmanager
    def open_schematic(project):
        yield OpenDocument(found.schematic, found.source)

    monkeypatch.setattr(schematic_edit, "open_schematic", open_schematic)
    monkeypatch.setattr(schematic_edit, "is_locked", lambda file: found.locked)
    return found


def test_the_path_of_a_sheet_starts_at_its_parent(project):
    folder = project.project.folder
    assert schematic_edit.schematic_files(project.project, project.schematic) == {
        folder / "demo.kicad_sch",
        folder / "sub/a.kicad_sch",
        folder / "sub/b.kicad_sch",
    }
    project.schematic.root = sheet("demo.kicad_sch", sheet("no.kicad_sch"))
    with (
        pytest.raises(InputError, match="is not there"),
        schematic_edit.edit_schematic(project.project),
    ):
        pass


@pytest.mark.parametrize("source", [Source(False), Source(True)])
def test_an_old_sheet_file_is_refused(project, source):
    project.source = source
    project.write("sub/b.kicad_sch", schematic_edit.KICAD_10_FORMAT)
    with (
        pytest.raises(InputError, match=r"KiCad 10 or older \(b.kicad_sch\)"),
        schematic_edit.edit_schematic(project.project),
    ):
        pass


def test_an_old_second_top_level_sheet_is_refused(project):
    project.write("second.kicad_sch", schematic_edit.KICAD_10_FORMAT)
    project.schematic.others = [sheet("second.kicad_sch")]
    with (
        pytest.raises(InputError, match=r"KiCad 10 or older \(second.kicad_sch\)"),
        schematic_edit.edit_schematic(project.project),
    ):
        pass


def test_a_window_with_no_api_is_refused(project):
    project.locked = True
    with (
        pytest.raises(InputError, match="its API does not answer"),
        schematic_edit.edit_schematic(project.project),
    ):
        pass


@pytest.mark.parametrize(
    ("content", "sent"),
    [
        ('{"schematic": {"page_layout_descr_file": "own.kicad_wks"}}', "own.kicad_wks"),
        ('{"schematic": {"page_layout_descr_file": ""}}', None),
        ("{}", None),
    ],
)
def test_the_save_keeps_the_own_drawing_sheet(project, content, sent):
    (project.project.folder / "demo.kicad_pro").write_text(content)
    schematic_edit.save_schematic(project.project, project.schematic)
    assert (project.schematic.drawing_sheet, project.schematic.saves) == (sent, 1)


def test_only_a_schematic_with_no_window_is_saved(project):
    with schematic_edit.edit_schematic(project.project) as opened:
        assert schematic_edit.save_files(project.project, opened) is True
        project.locked = True  # The user opened the window after the first check.
        with pytest.raises(InputError, match="The tool changed nothing"):
            schematic_edit.save_files(project.project, opened)
    assert project.schematic.saves == 1
    project.source = Source(True)
    with schematic_edit.edit_schematic(project.project) as opened:
        assert schematic_edit.save_files(project.project, opened) is False
    assert project.schematic.saves == 1


async def call(project, monkeypatch, *writes):
    monkeypatch.setattr(tools, "set_fields", lambda api, changes, variant: list(writes))
    return await tools.set_symbol_fields(str(project.project.folder), {"R1": {"Value": "1k"}})


async def test_the_answer_for_the_files(project, monkeypatch):
    same, new = FieldWrite("R1", "Value", "1k", "1k"), FieldWrite("R1", "MPN", None, "X")
    text = await call(project, monkeypatch, same, new)
    assert "✅ 1 field changed and saved" in text and project.schematic.saves == 1
    assert "| R1 | Value | 1k | (no change) |" in text and "| R1 | MPN | (new field) | X |" in text
    text = await call(project, monkeypatch, same)
    assert "No change: each field already has its value." in text and project.schematic.saves == 1


async def test_the_answer_for_a_window(project, monkeypatch):
    project.source = Source(True, variant="Lite")
    text = await call(project, monkeypatch, FieldWrite("R1", "Value", "2k", "1k"))
    assert "The change is not saved: tell the user to save the schematic." in text
    assert (
        "⚠️ The window shows the variant 'Lite'. The tool changed the default variant." in text
        and project.schematic.saves == 0
    )


async def test_no_change_is_an_error():
    for changes in ({}, {"R1": {}}):
        assert (await tools.set_symbol_fields("x", changes)).startswith("❌ Give one or more")


async def test_the_answer_for_attributes_of_a_variant(project, monkeypatch):
    project.source = Source(True, variant="Lite")
    writes = [AttributeWrite("R1", "dnp", False, True), AttributeWrite("U1", "dnp", None, True)]
    monkeypatch.setattr(tools, "set_attributes", lambda api, changes, variant: writes)
    changes = {"R1": {"dnp": True}, "U1": {"dnp": True}}
    text = await tools.set_symbol_attributes(str(project.project.folder), changes, "Lite")
    assert "✅ 2 attributes of the variant 'Lite' changed in the open window" in text
    assert "| R1 | dnp | no | yes |" in text and "(different in the units)" in text
    assert "⚠️" not in text


async def test_the_answer_names_the_variants_that_keep_their_value(project, monkeypatch):
    text = await call(project, monkeypatch, FieldWrite("R1", "Value", "2k", "1k", ["Lite"]))
    assert "⚠️ The variant 'Lite' keeps its own, different value: R1 Value." in text


async def test_a_new_variant_is_saved_only_with_no_window(project):
    folder = str(project.project.folder)
    text = await tools.add_variant(folder, "Pro", " With GPS ")
    assert "✅ Variant 'Pro' added and saved: `" in text and "demo.kicad_pro`" in text
    assert "| Lite |  |\n| Pro | With GPS |" in text and project.schematic.saves == 1
    project.source = Source(True)
    text = await tools.add_variant(folder, "Max", " ")
    assert "✅ Variant 'Max' added in the open window" in text and "is not saved" in text
    assert project.schematic.variants["Max"] == "" and project.schematic.saves == 1


@pytest.mark.parametrize("name", ["", " Pro", "a\nb", "LITE"])
async def test_a_wrong_name_of_a_variant_is_refused(project, name):
    text = await tools.add_variant(str(project.project.folder), name)
    assert text.startswith("❌") and list(project.schematic.variants) == ["Lite"]
    assert ("has the variant 'Lite'" in text) == (name == "LITE")
    assert project.schematic.saves == 0


async def test_a_variant_that_kicad_does_not_add_is_an_error(project):
    project.schematic.add_variant = lambda name, description: None
    text = await tools.add_variant(str(project.project.folder), "Pro")
    assert "KiCad did not add the variant 'Pro'" in text and project.schematic.saves == 0
