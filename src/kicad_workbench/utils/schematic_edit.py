"""The change of a schematic: the checks before the first write, and the save.

A change of a schematic that a window has open goes into that window and is not saved: the user
sees it, and saves it or removes it with Ctrl+Z. With no window, the server saves the files.
"""

import json
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project, is_locked, one_change
from .session import OpenDocument, open_schematic

# The format of the last KiCad 10 (10.0.9). KiCad 10 cannot open a file with a later format.
KICAD_10_FORMAT = 20260306


def format_of(file: Path) -> int:
    """The version of the format of a KiCad file, or 0 when the file has none."""
    with file.open("rb") as stream:
        found = re.search(rb"\(version\s+(\d+)\)", stream.read(4096))
    return int(found[1]) if found else 0


def schematic_files(project: Project, schematic: Any, new_sheets: bool = False) -> set[Path]:
    """The files of all sheets of a schematic. It can have more than one top-level sheet.

    Args:
        project: The project.
        schematic: The schematic of kicad-python.
        new_sheets: Leave out a sheet that has no file: a window makes it at the first save.

    Raises:
        InputError: A file is not there.
    """
    files: set[Path] = set()
    for sheet in schematic.get_hierarchy().top_level_sheets:
        files |= _sheet_files(project, sheet, None, new_sheets)
    return files


def _sheet_files(project: Project, sheet: Any, parent: Path | None, new_sheets: bool) -> set[Path]:
    """The files of a sheet and of all sheets below it.

    Args:
        project: The project.
        sheet: A sheet of the hierarchy of kicad-python (SheetInstance).
        parent: The file of the parent sheet. None for a top-level sheet.
        new_sheets: Leave out a sheet that has no file: a window makes it at the first save.

    Raises:
        InputError: A file is not there.
    """
    # The path of a sheet file starts at the folder of its parent sheet.
    folders = [parent.parent, project.folder] if parent else [project.folder]
    places = [folder / sheet.filename for folder in folders]
    file = next((place for place in places if place.is_file()), None)
    if file is None and new_sheets:
        return set()
    if file is None:
        raise InputError(f"The file of the sheet {sheet.name} is not there: {places[0]}")
    files = {file.resolve()}
    for child in sheet.children:
        files |= _sheet_files(project, child, file, new_sheets)
    return files


def check_format(files: Iterable[Path], document: str) -> None:
    """Refuse the files of a document ("schematic", "board") in an older format.

    Raises:
        InputError: A file has the format of KiCad 10 or older.
    """
    old = sorted(file for file in files if format_of(file) <= KICAD_10_FORMAT)
    if not old:
        return
    names = ", ".join(file.name for file in old[:5])
    if len(old) > 5:
        names += f" and {len(old) - 5} more"
    raise InputError(
        f"The {document} has the format of KiCad 10 or older ({names}). A save with KiCad 11 "
        "converts it, and KiCad 10 cannot open it after that. The tool changed nothing. Ask the "
        "user which one is correct:\n"
        "- The project moves to KiCad 11: call convert_project, then call this tool again.\n"
        "- The project stays in KiCad 10: use KiCad 10 with kicad-workbench 0.3 "
        '("kicad-workbench<1"), or work in a copy of the project.'
    )


def check_lock(file: Path) -> None:
    """Refuse a file that a window with no API has open.

    Raises:
        InputError: A window has the file open.
    """
    if is_locked(file):
        raise InputError(
            f"A window of KiCad has {file.name} open, but its API does not answer. "
            "The tool changed nothing, because the window would write over the change. The user "
            "enables the API in KiCad (Preferences, Plugins) or closes each open dialog. The "
            "window can stay open."
        )


@contextmanager
def edit_schematic(project: Project) -> Iterator[OpenDocument]:
    """Give the schematic of a project for a change: from its window, else from the files.

    Raises:
        InputError: The schematic has an older format, or a window has it open and its API does
            not answer.
        KicadError: KiCad refuses a request, or it does not answer.
    """
    with one_change(project), open_schematic(project) as opened:
        if not opened.source.in_window:
            check_lock(project.schematic)
        files = schematic_files(project, opened.api, new_sheets=opened.source.in_window)
        check_format(files, "schematic")
        yield opened


def save_files(project: Project, opened: OpenDocument) -> bool:
    """Save the changed schematic when no window has it open. Return True after a save."""
    if opened.source.in_window:
        return False
    check_lock(project.schematic)
    save_schematic(project, opened.api)
    return True


def own_drawing_sheet(project: Project) -> str:
    """The drawing sheet (.kicad_wks) that the project file gives for the schematic, or an empty
    text for the default one."""
    file = project.folder / f"{project.name}.kicad_pro"
    try:
        settings = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""  # KiCad makes a new project file.
    return settings.get("schematic", {}).get("page_layout_descr_file") or ""


def save_schematic(project: Project, schematic: Any) -> None:
    """Save the files of a schematic that no window has open.

    With no window, KiCad uses the own drawing sheet of the project, but its page settings have no
    path of it, and its save then removes the path from the project file. Thus KiCad gets the path
    before the save.
    """
    if path := own_drawing_sheet(project):
        settings = schematic.get_page_settings()
        if not settings.drawing_sheet:
            settings.drawing_sheet = path
            schematic.set_page_settings(settings)
    schematic.save()
