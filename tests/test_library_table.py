"""Tests of the library table of a project (utils/library_table.py)."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils import library_table
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.library_table import change_table, uri_of


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project with the library "own", and a global library "Device"."""
    folder = tmp_path / "p"
    folder.mkdir()
    (folder / "p.kicad_pro").touch()
    work = SimpleNamespace(files=Project(folder, "p"), log=[], fail="")

    def rows(kicad, kind, project_only=False):
        names = ["own"] if project_only else ["own", "Device"]
        return [SimpleNamespace(nickname=name) for name in names]

    @contextmanager
    def open_libraries(file, kind):
        yield None

    def make(target):
        target.path.parent.mkdir(exist_ok=True)
        target.path.write_text("(kicad_symbol_lib (version 20270101))")
        if target.nickname == work.fail:
            raise InputError("no")

    monkeypatch.setattr(library_table, "open_libraries", open_libraries)
    monkeypatch.setattr(library_table, "table_rows", rows)
    monkeypatch.setattr(library_table, "_make", make)
    monkeypatch.setattr(library_table, "_delete_row", lambda *x: work.log.append(("gone", x[2])))
    monkeypatch.setattr(
        library_table, "publish", lambda _, target, uri: work.log.append(uri) or ["note"]
    )
    return work


def test_the_paths_of_the_table(project, tmp_path):
    files = project.files
    lib = files.folder / "lib/a.kicad_sym"
    for text in ("lib/a.kicad_sym", str(lib), "${KIPRJMOD}/lib/a.kicad_sym"):
        assert uri_of(files, text) == ("${KIPRJMOD}/lib/a.kicad_sym", lib)
    other = tmp_path / "x/a.kicad_sym"
    assert uri_of(files, "../x/a.kicad_sym") == (str(other), other)
    with pytest.raises(InputError, match="has a variable"):
        uri_of(files, "${LIBS}/a.kicad_sym")


def test_a_new_library_and_an_old_one(project):
    old = project.files.folder / "old.kicad_sym"
    old.write_text("(kicad_symbol_lib (version 20251024))")
    add = {"new": "lib/new.kicad_sym", "old": "old.kicad_sym"}
    made, notes = change_table(project.files, "symbol", add, ["own"])
    assert made == [project.files.folder / "lib/new.kicad_sym"] and notes == ["note"]
    assert project.log == [
        ("gone", "own"),
        "${KIPRJMOD}/lib/new.kicad_sym",
        "${KIPRJMOD}/old.kicad_sym",
    ]


@pytest.mark.parametrize(
    ("add", "remove", "message"),
    [
        ({}, [], "Give libraries"),
        ({}, ["Device"], "has no symbol library Device. It has: own"),
        ({"own": "a.kicad_sym"}, [], "has the symbol library own already"),
        ({"Device": "a.kicad_sym"}, [], "has the symbol library Device already"),
        ({"a/b": "a.kicad_sym"}, [], "is not a possible name of a library"),
        ({"a": "a.pretty"}, [], "ends with .kicad_sym"),
        ({"a": "no/way/a.kicad_sym"}, [], "does not exist"),
        ({"a": "bad.kicad_sym"}, [], "is no library of KiCad"),
    ],
)
def test_wrong_changes_are_refused(project, add, remove, message):
    (project.files.folder / "bad.kicad_sym").write_text("text")
    with pytest.raises(InputError, match=message):
        change_table(project.files, "symbol", add, remove)
    assert project.log == []


def test_an_error_leaves_no_new_file(project):
    project.fail = "b"
    with pytest.raises(InputError):
        change_table(project.files, "symbol", {"a": "a.kicad_sym", "b": "b.kicad_sym"}, [])
    assert project.log == [] and not list(project.files.folder.glob("*.kicad_sym"))


def test_a_project_of_kicad_10_does_not_change(project):
    (project.files.folder / "p.kicad_sch").write_text("(kicad_sch (version 20260101))")
    with pytest.raises(InputError, match="has the format of KiCad 10 or older"):
        change_table(project.files, "symbol", {"a": "a.kicad_sym"}, ["own"])
    assert project.log == [] and not list(project.files.folder.glob("*.kicad_sym"))
