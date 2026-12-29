"""The title block and the format of the page, with a schematic in the memory in place of KiCad."""

from types import SimpleNamespace

import pytest
from kipy.common_types import PageSettings, TitleBlockInfo
from kipy.proto.common.types.base_types_pb2 import PageSettings as Message

from kicad_workbench.errors import InputError
from kicad_workbench.utils import page_format
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.drawing_sheet import DrawingSheet
from kicad_workbench.utils.page_format import change_page, covered_text
from kicad_workbench.utils.session import KicadError
from kicad_workbench.utils.sheet_page import USER
from kicad_workbench.utils.title_block import TitleValues, change_board_title, change_titles

NM = 1_000_000


class FakeEditor:
    """The title block and the page of a sheet file. KiCad gives and takes copies."""

    def __init__(self, **values):
        self.block = TitleBlockInfo()
        for name, value in values.items():
            setattr(self.block, name, value)
        self.page = Message(page_size="PS_A4", orientation="PO_LANDSCAPE")
        self.writes, self.largest = 0, 3000 * NM

    def get_title_block(self):
        return TitleBlockInfo(self.block.proto)

    def set_title_block(self, block):
        self.block, self.writes = TitleBlockInfo(block.proto), self.writes + 1

    get_title_block_info, set_title_block_info = get_title_block, set_title_block

    def get_page_settings(self):
        return PageSettings(self.page)

    def set_page_settings(self, settings):
        self.page = Message()
        self.page.CopyFrom(settings.proto)
        size = self.page.user_page_size
        for axis in ("x_nm", "y_nm"):
            mils = min(getattr(size, axis), self.largest) // 25_400
            setattr(size, axis, mils * 25_400)


class FakeSchematic:
    """A root sheet, and two sheets with one file."""

    def __init__(self, root, child):
        self.editors = {"demo.kicad_sch": root, "amp.kicad_sch": child}
        amps = [
            SimpleNamespace(name=name, filename="amp.kicad_sch", children=[])
            for name in ("left", "right")
        ]
        self.root = SimpleNamespace(name="demo", filename="demo.kicad_sch", children=amps)

    def get_hierarchy(self):
        return SimpleNamespace(top_level_sheets=[self.root])

    def for_sheet(self, sheet):
        return self.editors[sheet.filename]


def test_all_sheets_get_a_revision_and_each_file_one_time():
    schematic = FakeSchematic(FakeEditor(revision="1", comments={2: "x"}), FakeEditor())
    done = change_titles(schematic, TitleValues(revision="2", comments={9: "y"}), None)
    assert [change.sheets for change in done] == [["/"], ["/left/", "/right/"]]
    assert done[0].values == [("revision", "1", "2"), ("comment 9", "", "y")]
    root, child = schematic.editors.values()
    assert (root.block.comments[2], root.block.comments[9], child.writes) == ("x", "y", 1)


def test_equal_values_are_no_change():
    schematic = FakeSchematic(FakeEditor(company="ACME"), FakeEditor(company="ACME"))
    assert change_titles(schematic, TitleValues(company="ACME"), None) == []
    assert not any(editor.writes for editor in schematic.editors.values())


def test_different_titles_need_the_names_of_the_sheets():
    schematic = FakeSchematic(FakeEditor(title="Main"), FakeEditor(title="Amplifier"))
    for sheets in (None, []):
        with pytest.raises(InputError, match="demo.kicad_sch: 'Main', amp.kicad_sch: 'Amplifier'"):
            change_titles(schematic, TitleValues(title="New"), sheets)
    assert not any(editor.writes for editor in schematic.editors.values())
    done = change_titles(schematic, TitleValues(title=""), ["/left/"])
    assert done[0].values == [("title", "Amplifier", "")]
    assert schematic.editors["demo.kicad_sch"].block.title == "Main"


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        (TitleValues(), "Give a title"),
        (TitleValues(comments={10: "x"}), "no comment 10"),
        (TitleValues(title="a\nb"), "more than one line"),
    ],
)
def test_wrong_values(values, problem):
    with pytest.raises(InputError, match=problem):
        change_board_title(FakeEditor(), values)


def test_a_value_that_kicad_does_not_take_is_an_error():
    board = FakeEditor()
    board.set_title_block_info = lambda block: None
    with pytest.raises(KicadError, match="did not take all values"):
        change_board_title(board, TitleValues(title="A"))


@pytest.fixture
def sheet(tmp_path, monkeypatch):
    """A sheet with an own drawing sheet, and one item with a box in mm."""
    (tmp_path / "demo.kicad_pro").write_text(
        '{"schematic": {"page_layout_descr_file": "own.kicad_wks"}}'
    )
    editor = FakeEditor()

    def change(name, box=(20, 20, 50, 50), portrait=False, size=(0, 0)):
        part = SimpleNamespace(name="R1", boxes=[tuple(value * NM for value in box)])
        monkeypatch.setattr(page_format, "parts_of", lambda *args: [part])
        opened = SimpleNamespace(kicad=None, api=FakeSchematic(editor, FakeEditor()))
        return change_page(Project(tmp_path, "demo"), opened, opened.api.root, name, portrait, size)

    places = DrawingSheet((12, 12, 400, 280), [(300, 250, 400, 280)])
    monkeypatch.setattr(page_format, "drawing_sheet_of", lambda *args: places)
    return SimpleNamespace(change=change, editor=editor)


def test_a_new_format_keeps_the_own_drawing_sheet(sheet):
    done = sheet.change("A3")
    assert (done.old.name, done.new.text()) == ("A4", "Page: A3, 420 x 297 mm")
    assert sheet.editor.page.drawing_sheet == "own.kicad_wks" and covered_text(done) == ""
    assert sheet.change("A3", portrait=True).new.height == 420
    with pytest.raises(InputError, match="has this page already"):
        sheet.change("A3", portrait=True)


def test_an_item_over_the_title_block_is_a_warning(sheet):
    assert "R1" in covered_text(sheet.change("A3", box=(290, 240, 310, 260)))


def test_an_item_outside_of_the_new_page_is_refused(sheet):
    with pytest.raises(InputError, match="outside of the page A5 .*: R1"):
        sheet.change("A5", box=(200, 20, 220, 50))
    assert sheet.editor.get_page_settings().page_size == Message(page_size="PS_A4").page_size
    # An item that is outside of the old page too does not stop the change.
    sheet.change("A5", box=(400, 20, 420, 50))


def test_kicad_rounds_an_own_size_to_mils(sheet):
    done = sheet.change(USER, size=(320, 240))
    assert done.new.width == pytest.approx(320, abs=0.0254) and done.new.width != 320


def test_a_size_that_kicad_does_not_take_brings_back_the_old_page(sheet):
    with pytest.raises(KicadError, match="has its old page again"):
        sheet.change(USER, size=(5000, 240))
    assert sheet.editor.get_page_settings().page_size == Message(page_size="PS_A4").page_size


@pytest.mark.parametrize(("name", "problem"), [("B4", "no format 'B4'"), (USER, "needs a width")])
def test_a_wrong_format(sheet, name, problem):
    with pytest.raises(InputError, match=problem):
        sheet.change(name)
