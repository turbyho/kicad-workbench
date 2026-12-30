"""Tests of the conversion of a project (utils/project_conversion.py) and of its tool."""

import zipfile
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools.conversion import convert_project as tool
from kicad_workbench.utils import project_conversion
from kicad_workbench.utils.schematic_reader import Net, Netlist
from kicad_workbench.utils.session import KicadError, OpenDocument, Source

OLD, NEW = 20250114, 20261230
FILES = (
    "demo.kicad_sch",
    "sub/a.kicad_sch",
    "demo.kicad_pcb",
    "libs/parts.kicad_sym",
    "libs/pads.pretty/R.kicad_mod",
)


def row(uri, plugin_type="KiCad"):
    return SimpleNamespace(nickname="lib", uri=str(uri), plugin_type=plugin_type)


@pytest.fixture
def kicad(tmp_path, monkeypatch):
    """A project in the old format, and a KiCad that converts it."""
    folder = tmp_path / "p"

    def write(name, version):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(f"(file (version {version}))")

    for name in FILES:
        write(name, OLD)
    (folder / "demo.kicad_pro").write_text("old project")
    child = SimpleNamespace(name="a", filename="sub/a.kicad_sch", children=[])
    root = SimpleNamespace(name="demo", filename="demo.kicad_sch", children=[child])
    fake = SimpleNamespace(
        folder=folder,
        write=write,
        child=child,
        rows=[row(folder / "libs/parts.kicad_sym"), row(folder / "libs/pads.pretty")],
        netlists=[Netlist(), Netlist()],
        locked=set(),
        in_window=False,
        fail="",
        log=[],
    )

    def save():
        fake.log.append("save")
        write("demo.kicad_sch", NEW)
        write("sub/a.kicad_sch", NEW)
        (folder / "demo.kicad_pro").write_text("new project")
        (folder / "demo.kicad_prl").write_text("new settings")

    def run(command, **options):
        _, kind, _, path = command
        fake.log.append(kind)
        if kind == fake.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr="no reason")
        name = {"pcb": FILES[2], "sym": FILES[3], "fp": FILES[4]}[kind]
        write(name, NEW)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    @contextmanager
    def open_schematic(project):
        hierarchy = SimpleNamespace(top_level_sheets=[root])
        api = SimpleNamespace(get_hierarchy=lambda: hierarchy, save=save)
        yield OpenDocument(api, Source(fake.in_window))

    @contextmanager
    def open_board(project):
        yield OpenDocument(SimpleNamespace(), Source(fake.in_window))

    monkeypatch.setattr(project_conversion, "open_schematic", open_schematic)
    monkeypatch.setattr(project_conversion, "open_board", open_board)
    monkeypatch.setattr(project_conversion, "read_netlist", lambda api: fake.netlists.pop(0))
    monkeypatch.setattr(project_conversion, "_library_rows", lambda api: fake.rows)
    monkeypatch.setattr(project_conversion, "find_kicad_cli", lambda: "kicad-cli")
    monkeypatch.setattr(project_conversion, "is_locked", lambda file: file.name in fake.locked)
    monkeypatch.setattr(project_conversion.subprocess, "run", run)
    return fake


def state(folder):
    return {
        file.relative_to(folder).as_posix(): file.read_bytes()
        for file in folder.rglob("*")
        if file.is_file()
    }


async def test_all_files_are_converted_and_saved_in_a_zip_file(kicad):
    before = state(kicad.folder)
    text = await tool(str(kicad.folder))
    assert "✅" in text and "2 sheet files, 1 board, 1 symbol library, 1 footprint." in text
    assert "call fill_zones, then run_drc" in text and kicad.log == ["save", "pcb", "sym", "fp"]
    assert all(not project_conversion.is_old(kicad.folder / name) for name in FILES)
    (backup,) = kicad.folder.glob("demo-before-kicad-11-*.zip")
    with zipfile.ZipFile(backup) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == before


async def test_a_project_with_only_a_board_is_converted(kicad):
    for name in FILES[:2]:
        (kicad.folder / name).unlink()
    before = state(kicad.folder)
    text = await tool(str(kicad.folder))
    assert "KiCad 11: 1 board, 1 symbol library, 1 footprint. KiCad 10 cannot open" in text
    assert kicad.log == ["pcb", "sym", "fp"] and "schematic" not in text
    with zipfile.ZipFile(next(kicad.folder.glob("*.zip"))) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == before


async def test_a_board_in_a_window_is_refused_with_no_schematic(kicad):
    for name in FILES[:2]:
        (kicad.folder / name).unlink()
    before, kicad.in_window = state(kicad.folder), True
    assert "KiCad has the project open: demo.kicad_pcb" in await tool(str(kicad.folder))
    assert state(kicad.folder) == before


async def test_a_converted_project_does_not_change(kicad):
    for name in FILES:
        kicad.write(name, NEW)
    before = state(kicad.folder)
    assert "No change: the project has the format of KiCad 11" in await tool(str(kicad.folder))
    assert state(kicad.folder) == before and kicad.log == []


async def test_only_the_old_files_are_converted(kicad):
    for name in FILES[:3]:
        kicad.write(name, NEW)
    before = state(kicad.folder)
    text = await tool(str(kicad.folder))
    with zipfile.ZipFile(next(kicad.folder.glob("*.zip"))) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == before
    assert kicad.log == ["sym", "fp"] and "zones" not in text


@pytest.mark.parametrize("command", ["pcb", "sym", "fp"])
def test_an_error_gives_the_old_files_back(kicad, command):
    before, kicad.fail = state(kicad.folder), command
    with pytest.raises(KicadError, match="did not convert .*: no reason"):
        project_conversion.convert_project(project(kicad))
    assert state(kicad.folder) == before


def test_other_nets_give_the_old_files_back(kicad):
    before, kicad.netlists[1] = state(kicad.folder), Netlist(nets=[Net("GND", "", [])])
    with pytest.raises(KicadError, match="has other nets after the conversion"):
        project_conversion.convert_project(project(kicad))
    assert state(kicad.folder) == before


@pytest.mark.parametrize("name", ["demo.kicad_sch", "demo.kicad_pcb", "demo.kicad_pro"])
async def test_an_open_project_is_refused_until_it_is_closed(kicad, name):
    before, kicad.locked = state(kicad.folder), {name}
    for _ in range(2):
        text = await tool(str(kicad.folder))
        assert text.startswith(f"❌ KiCad has the project open: {name} (")
        assert "Ask the user to save the project and to close it" in text
    assert state(kicad.folder) == before and kicad.log == []
    kicad.locked = set()
    assert "✅" in await tool(str(kicad.folder))


def test_all_open_windows_are_named(kicad):
    kicad.locked = {"demo.kicad_sch", "demo.kicad_pcb"}
    names = r"demo.kicad_sch \(schematic editor\), demo.kicad_pcb \(board editor\)"
    with pytest.raises(InputError, match=names):
        project_conversion.convert_project(project(kicad))


def test_a_window_that_opens_during_the_read_is_refused(kicad, monkeypatch):
    before = state(kicad.folder)

    def read(api):
        kicad.locked = {"demo.kicad_pcb"}
        return Netlist()

    monkeypatch.setattr(project_conversion, "read_netlist", read)
    with pytest.raises(InputError, match="KiCad has the project open"):
        project_conversion.convert_project(project(kicad))
    assert state(kicad.folder) == before and kicad.log == []


def test_a_window_with_no_lock_is_refused(kicad):
    kicad.in_window = True
    with pytest.raises(InputError, match="KiCad has the project open: demo.kicad_sch"):
        project_conversion.convert_project(project(kicad))


def test_a_sheet_outside_the_project_is_refused(kicad):
    (kicad.folder.parent / "shared.kicad_sch").write_text(f"(kicad_sch (version {OLD}))")
    kicad.child.filename = "../shared.kicad_sch"
    before = state(kicad.folder.parent)
    with pytest.raises(InputError, match="sheet files outside its folder"):
        project_conversion.convert_project(project(kicad))
    assert state(kicad.folder.parent) == before


async def test_the_answer_names_the_libraries_and_projects_that_stay(kicad):
    outside = kicad.folder.parent / "other.kicad_sym"
    kicad.rows += [
        row(outside),
        row(kicad.folder / "no.pretty"),
        row(kicad.folder / "a.lib", "Legacy"),
    ]
    (kicad.folder / "second.kicad_pro").write_text("")
    text = await tool(str(kicad.folder / "demo.kicad_pro"))
    assert f"- lib: outside the project folder ({outside})" in text
    assert "- lib: the library is not there" in text and "- lib: the type Legacy" in text
    assert "other projects, which the tool did not convert: second." in text


def project(kicad):
    return project_conversion.Project(kicad.folder, "demo")


async def test_a_library_of_an_other_git_repository_keeps_its_format(kicad):
    (kicad.folder / ".git").mkdir()
    (kicad.folder / "libs/.git").write_text("gitdir: ../.git/modules/libs")
    text = await tool(str(kicad.folder))
    assert kicad.log == ["save", "pcb"]
    assert "✅" in text and text.count("in an other git repository") == 2
    kicad.netlists[:] = [Netlist(), Netlist()]
    assert "no library no" in await tool(str(kicad.folder), ["no"])
    kicad.netlists[:] = [Netlist(), Netlist()]
    next(kicad.folder.glob("*.zip")).unlink()  # The name has the time in seconds.
    assert "✅" in await tool(str(kicad.folder), ["lib"])
    assert kicad.log == ["save", "pcb", "sym", "fp"]
