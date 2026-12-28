"""The change of a schematic: the checks before the first write, and the save.

A change of a schematic that a window has open goes into that window and is not saved: the user
sees it, and saves it or removes it with Ctrl+Z. With no window, the server saves the files.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project, is_locked
from .session import OpenSchematic, open_schematic

# The format of the last KiCad 10 (10.0.9). KiCad 10 cannot open a file with a later format.
KICAD_10_FORMAT = 20260306


def format_of(file: Path) -> int:
    """The version of the file format of a schematic, or 0 when the file has none."""
    with file.open("rb") as stream:
        found = re.search(rb"\(version\s+(\d+)\)", stream.read(4096))
    return int(found[1]) if found else 0


def sheet_files(project: Project, sheet: Any, parent: Path | None = None) -> set[Path]:
    """The files of a sheet and of all sheets below it.

    Args:
        project: The project.
        sheet: A sheet of the hierarchy of kicad-python (SheetInstance).
        parent: The file of the parent sheet. None for the root sheet.

    Raises:
        InputError: A file is not there.
    """
    if parent is None:
        file = project.schematic
    else:
        # The path of a sheet file starts at the folder of its parent sheet.
        places = [folder / sheet.filename for folder in (parent.parent, project.folder)]
        file = next((place for place in places if place.is_file()), None)
        if file is None:
            raise InputError(f"The file of the sheet {sheet.name} is not there: {places[0]}")
    files = {file.resolve()}
    for child in sheet.children:
        files |= sheet_files(project, child, file)
    return files


def _check_format(project: Project, schematic: Any) -> None:
    root = next(iter(schematic.iter_sheets()))
    old = sorted(f for f in sheet_files(project, root) if format_of(f) <= KICAD_10_FORMAT)
    if not old:
        return
    names = ", ".join(file.name for file in old[:5])
    if len(old) > 5:
        names += f" and {len(old) - 5} more"
    raise InputError(
        f"The schematic has the format of KiCad 10 or older ({names}). A save with KiCad 11 "
        "converts it, and KiCad 10 cannot open it after that. The tool changed nothing. Ask the "
        "user which one is correct:\n"
        "- The project moves to KiCad 11: the user makes a backup, opens the schematic and the "
        "board in KiCad 11 and saves them. Then call the tool again.\n"
        "- The project stays in KiCad 10: use KiCad 10 with kicad-workbench 0.3 "
        '("kicad-workbench<1"), or work in a copy of the project.'
    )


def _check_lock(project: Project) -> None:
    if is_locked(project.schematic):
        raise InputError(
            f"A window of KiCad has {project.schematic.name} open, but its API does not answer. "
            "The tool changed nothing, because the window would write over the change. The user "
            "enables the API in KiCad (Preferences, Plugins) or closes each open dialog. The "
            "window can stay open."
        )


@contextmanager
def edit_schematic(project: Project) -> Iterator[OpenSchematic]:
    """Give the schematic of a project for a change: from its window, else from the files.

    Raises:
        InputError: The schematic has an older format, or a window has it open and its API does
            not answer.
        KicadError: KiCad refuses a request, or it does not answer.
    """
    with open_schematic(project) as opened:
        if not opened.source.in_window:
            _check_lock(project)
        _check_format(project, opened.api)
        yield opened


def save_files(project: Project, opened: OpenSchematic) -> bool:
    """Save the changed schematic when no window has it open. Return True after a save."""
    if opened.source.in_window:
        return False
    _check_lock(project)
    opened.api.save()
    return True
