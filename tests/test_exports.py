"""Tests of the STEP file and the PDF file (utils/exports.py, tools/exports.py)."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import exports as tools
from kicad_workbench.utils import exports
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.exports import is_dnp, references_in, shown_names
from kicad_workbench.utils.new_board import Outline
from kicad_workbench.utils.session import KicadError, OpenDocument, Source

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

BOX = Outline(100, 60, 56, 36)


def text(value):
    return SimpleNamespace(text=SimpleNamespace(value=value))


def footprint(reference, *models, dnp=False, hidden=(), lite=None):
    records = []
    if lite is not None:
        records = [SimpleNamespace(name="Lite", proto=SimpleNamespace(do_not_populate=lite))]
    return SimpleNamespace(
        reference_field=text(reference),
        value_field=text("10k"),
        definition=SimpleNamespace(
            models=[SimpleNamespace(filename=m, visible=m not in hidden) for m in models]
        ),
        attributes=SimpleNamespace(do_not_populate=dnp),
        variants=records,
    )


class FakeDocument:
    """A board or a schematic. "names" are the references that KiCad writes into the STEP file."""

    def __init__(self, footprints=(), names=()):
        self.footprints, self.names, self.job, self.makes = footprints, names, None, True

    def get_variants(self):
        return [SimpleNamespace(name="Lite", description="")]

    def get_footprints(self):
        return self.footprints

    def export_3d(self, file, settings):
        self.job = settings.proto
        rows = [f"#1=NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','{name}','',#2);" for name in self.names]
        if self.makes:
            Path(file).write_text("\n".join(rows))
        return SimpleNamespace(message="")

    def export_pdf(self, file, settings, **options):
        self.job = settings.proto
        if self.makes:
            Path(file).write_bytes(b"<< /Type /Pages >> << /Type /Page >> << /Type /Page\n>>")
        return SimpleNamespace(message="no font")


@pytest.fixture
def opened(monkeypatch, tmp_path):
    """Open a fake document in a project folder."""

    def use(document):
        project = Project(tmp_path, "demo")

        @contextmanager
        def open_document(found):
            yield OpenDocument(document, Source(False))

        for name in ("find_board", "find_project"):
            monkeypatch.setattr(tools, name, lambda path: project)
        for name in ("open_board", "open_schematic"):
            monkeypatch.setattr(tools, name, open_document)
        shape = SimpleNamespace(outline=SimpleNamespace(box=lambda: BOX))
        monkeypatch.setattr(exports, "read_shape", lambda board: shape)
        return tmp_path

    return use


def test_the_references_come_from_the_file():
    data = (
        b"#1=NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','=>[0:1:1:3]','',#2,#3,$);\n"
        b"#4=NEXT_ASSEMBLY_USAGE_OCCURRENCE('2','J3','J3',#5,#6,$);\n"
        b"#7=NEXT_ASSEMBLY_USAGE_OCCURRENCE('3','J3','J3',#8,#9,$);"
    )
    assert references_in(data)["J3"] == 2


def test_a_variant_has_its_own_dnp():
    part = footprint("R1", "r.step", dnp=True, lite=False)
    assert is_dnp(part, "") and not is_dnp(part, "Lite") and is_dnp(part, "Pro")


async def test_the_components_that_are_not_in_the_file_are_told(opened):
    parts = [
        footprint("R1", "r.step"),
        footprint("J1", "usb.step"),
        footprint("M1", "socket.step", "module.step"),
        footprint("M2", "socket.step", "old.wrl", hidden=("old.wrl",)),
        footprint("H1"),
        footprint("R9", "r.step", dnp=True),
    ]
    board = FakeDocument(parts, ["R1", "M1", "M2"])
    folder = opened(board)
    answer = await tools.export_step("demo")

    assert "⚠️ The file is not complete: 2 components have no body" in answer
    assert "2 components with the 3D model." in answer
    assert "- `usb.step`: J1" in answer
    assert "- `module.step`: M1" in answer
    assert "not in the file: H1 (10k)." in answer
    assert "because of DNP: R9." in answer
    assert (folder / "export" / "demo.step").is_file()


async def test_footprints_with_one_reference_are_counted_together(opened):
    parts = [footprint("REF**", "logo.step"), footprint("REF**", "nut.step")]
    opened(FakeDocument(parts, ["REF**"]))
    answer = await tools.export_step("demo")
    assert "- `logo.step`: REF**" in answer and "- `nut.step`: REF**" in answer
    opened(FakeDocument(parts, ["REF**", "REF**"]))
    assert "2 components with the 3D model." in await tools.export_step("demo")


async def test_the_zero_point_is_the_lower_left_corner(opened):
    board = FakeDocument([footprint("R1", "r.step")], ["R1"])
    opened(board)
    answer = await tools.export_step("demo")

    assert (board.job.origin.x_nm, board.job.origin.y_nm) == (100_000_000, 96_000_000)
    assert board.job.has_user_origin and not board.job.include_dnp
    assert "x 0 to 56, y 0 to 36 mm" in answer
    assert "⚠️" not in answer


async def test_an_own_zero_point_moves_the_board(opened):
    board = FakeDocument()
    opened(board)
    assert "x -10 to 46, y -26 to 10 mm" in await tools.export_step("demo", origin=[110, 70])
    assert (await tools.export_step("demo", origin=[1])).startswith("❌")


async def test_a_board_with_no_outline_needs_a_zero_point(opened, monkeypatch):
    opened(FakeDocument())

    def no_shape(board):
        raise InputError("The board has no outline on Edge.Cuts.")

    monkeypatch.setattr(exports, "read_shape", no_shape)
    assert "Give origin" in await tools.export_step("demo")
    assert "Zero point: (0, 0) mm" in await tools.export_step("demo", origin=[0, 0])


async def test_an_unknown_variant_makes_no_file(opened):
    folder = opened(FakeDocument())
    for tool in (tools.export_step, tools.export_schematic_pdf):
        assert "❌ There is no variant 'Pro'. The variants: Lite." in await tool(
            "demo", variant="Pro"
        )
    assert not list(folder.iterdir())


async def test_the_pdf_file_has_all_pages(opened):
    schematic = FakeDocument()
    folder = opened(schematic)
    answer = await tools.export_schematic_pdf("demo", variant="Lite", black_and_white=True)

    assert "The file has 2 pages." in answer
    assert (folder / "export" / "demo-Lite-schematic.pdf").is_file()
    assert schematic.job.plot_all and schematic.job.black_and_white
    assert schematic.job.variant == "Lite"


def test_no_file_is_an_error_of_kicad():
    schematic = FakeDocument()
    schematic.makes = False
    with pytest.raises(KicadError, match="no PDF file: no font"):
        exports.make_pdf(schematic, "", False)


def test_a_long_list_of_names_is_short():
    assert shown_names(["a", "b", "c"], 2) == "a, b, … (3 in all)"
