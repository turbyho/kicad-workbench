"""Tests of a new project (utils/new_project.py, tools/project.py)."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools.project import create_project
from kicad_workbench.utils import new_project

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")


@pytest.fixture
def kicad(monkeypatch):
    """A KiCad that writes the files that "makes" names."""
    state = SimpleNamespace(makes=[".kicad_sch", ".kicad_pro"], path=None)

    def create_document(path, kind):
        state.path = path

    def save():
        for suffix in state.makes:
            with open(state.path.removesuffix(".kicad_sch") + suffix, "x"):
                pass

    @contextmanager
    def open_server(file):
        assert file is None
        yield SimpleNamespace(
            create_document=create_document, get_schematic=lambda: SimpleNamespace(save=save)
        )

    monkeypatch.setattr(new_project, "open_server", open_server)
    return state


async def test_a_new_project_can_be_in_a_folder_with_other_files(kicad, tmp_path):
    (tmp_path / "README.md").touch()
    answer = await create_project(str(tmp_path), "tag.kicad_pro")
    assert f"✅ New project, saved: `{tmp_path}`" in answer
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "README.md",
        "tag.kicad_pro",
        "tag.kicad_sch",
    ]


async def test_the_tool_makes_the_folder(kicad, tmp_path):
    assert "✅" in await create_project(str(tmp_path / "tag"), "tag")
    assert "does not exist" in await create_project(str(tmp_path / "a" / "b"), "tag")
    assert not (tmp_path / "a").exists()


async def test_a_folder_with_a_project_is_refused(kicad, tmp_path):
    (tmp_path / "old.kicad_pcb").touch()
    answer = await create_project(str(tmp_path), "tag")
    assert answer.startswith("❌ The folder has files of KiCad already: old.kicad_pcb.")
    assert kicad.path is None


@pytest.mark.parametrize("name", ["", "a/b", "..", " tag", "tag.", "a:b", "CON", "com1.x"])
def test_a_name_must_be_possible_on_each_computer(kicad, tmp_path, name):
    with pytest.raises(InputError, match="is no name for a project"):
        new_project.create_project(str(tmp_path / "new"), name)
    assert not (tmp_path / "new").exists()


async def test_a_relative_folder_is_refused(kicad):
    assert "Give the full path" in await create_project("tag", "tag")


async def test_a_missing_file_is_an_error_and_leaves_no_folder(kicad, tmp_path):
    kicad.makes = []
    answer = await create_project(str(tmp_path / "tag"), "tag")
    assert "KiCad did not make tag.kicad_sch and tag.kicad_pro" in answer
    assert not (tmp_path / "tag").exists()
