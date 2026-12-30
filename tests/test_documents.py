"""Tests of utils/documents.py: the project of a file, and the lock of a window."""

import os
import sys
import threading
import time
from unicodedata import normalize

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils.documents import (
    Project,
    find_any_project,
    find_board,
    find_project,
    is_locked,
    one_change,
)


def make(folder, *names):
    for name in names:
        (folder / name).write_text("", encoding="utf-8")


@pytest.mark.parametrize(
    "name", ["a.kicad_pro", "a.kicad_sch", "a.kicad_pcb", "sheet.kicad_sch", ""]
)
def test_each_file_of_the_folder_gives_its_project(tmp_path, name):
    make(tmp_path, "a.kicad_pro", "a.kicad_sch", "a.kicad_pcb", "sheet.kicad_sch")
    project = find_project(str(tmp_path / name))
    assert (project.folder, project.name) == (tmp_path.resolve(), "a")
    assert project.schematic.name == "a.kicad_sch"


def test_a_file_with_the_name_of_a_project_is_clear_with_two_projects(tmp_path):
    make(tmp_path, "a.kicad_pro", "a.kicad_sch", "b.kicad_pro", "b.kicad_sch", "sheet.kicad_sch")
    assert find_project(str(tmp_path / "b.kicad_sch")).name == "b"
    with pytest.raises(InputError, match="more than one project: a, b"):
        find_project(str(tmp_path / "sheet.kicad_sch"))


@pytest.mark.parametrize(
    ("names", "asked", "message"),
    [
        ([], "x.kicad_sch", "does not exist"),
        (["a.txt"], "a.txt", "is not a project"),
        (["a.kicad_sch"], "a.kicad_sch", "has no project file"),
        (["a.kicad_pro"], "a.kicad_pro", "has no schematic"),
    ],
)
def test_the_error_tells_what_is_missing(tmp_path, names, asked, message):
    make(tmp_path, *names)
    with pytest.raises(InputError, match=message):
        find_project(str(tmp_path / asked))


@pytest.mark.parametrize("asked", ["", "štítek.kicad_pro", "štítek.kicad_pcb"])
def test_macos_gives_the_name_in_the_form_of_kicad(tmp_path, monkeypatch, asked):
    folder = tmp_path / normalize("NFD", "štítek")
    folder.mkdir()
    make(folder, *(normalize("NFD", f"štítek.kicad_{kind}") for kind in ("pro", "pcb")))
    monkeypatch.setattr(sys, "platform", "darwin")
    project = find_any_project(str(folder / normalize("NFD", asked)))
    assert project == Project(tmp_path / normalize("NFC", "štítek"), normalize("NFC", "štítek"))


def test_only_a_lock_that_a_process_holds_counts(tmp_path):
    file = tmp_path / "a.kicad_sch"
    assert not is_locked(file)
    with open(tmp_path / "~a.kicad_sch.lck", "w", encoding="utf-8") as lock:
        assert not is_locked(file)  # A lock file that a crash left.
        if sys.platform == "win32":
            import msvcrt

            os.lseek(lock.fileno(), 0x40000000, os.SEEK_SET)  # As KiCad does it.
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        assert is_locked(file)
    assert not is_locked(file)


def test_a_board_needs_no_project_and_no_schematic(tmp_path):
    for name in ("a.kicad_pro", "a.kicad_pcb", "old.kicad_pcb", "a.kicad_sch"):
        (tmp_path / name).touch()
    assert find_board(str(tmp_path / "old.kicad_pcb")).board == tmp_path / "old.kicad_pcb"
    for name in ("", "a.kicad_pro", "a.kicad_sch", "a.kicad_pcb"):
        assert find_board(str(tmp_path / name)).name == "a"
    (tmp_path / "a.kicad_pcb").unlink()
    with pytest.raises(InputError, match="has no board"):
        find_board(str(tmp_path))
    with pytest.raises(InputError, match="does not exist"):
        find_board(str(tmp_path / "a.kicad_pcb"))


def test_a_second_change_of_a_project_waits_for_the_first(tmp_path):
    events, first_is_in = [], threading.Event()

    def first():
        with one_change(Project(tmp_path, "a")), one_change(Project(tmp_path, "a")):
            first_is_in.set()
            time.sleep(0.05)
            events.append("first")

    thread = threading.Thread(target=first)
    thread.start()
    first_is_in.wait()
    with one_change(Project(tmp_path, "b")):
        events.append("other project")
    with one_change(Project(tmp_path, "a")):
        events.append("second")
    thread.join()
    assert events == ["other project", "first", "second"]
