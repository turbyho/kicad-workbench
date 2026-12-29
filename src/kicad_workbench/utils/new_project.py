"""A new project with an empty schematic, made by KiCad."""

import re
from pathlib import Path

from ..errors import InputError
from .documents import Project
from .session import KicadError, open_server

# Windows does not permit these characters and these names. A project can go to each computer.
NOT_PERMITTED = re.compile(r'[<>:"/\\|?*\x00-\x1f]|^[ .]|[ .]$')
DEVICES = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)


def create_project(folder: str, name: str) -> Project:
    """Make a project with the default settings of KiCad and an empty schematic, and save it.

    Raises:
        InputError: The name is not possible, the folder above the project does not exist, or the
            folder has a project.
        KicadError: KiCad refuses a request.
    """
    from kipy.proto.common.types import DocumentType

    name = name.removesuffix(".kicad_pro")
    if not name or NOT_PERMITTED.search(name) or DEVICES.fullmatch(name):
        raise InputError(
            f"{name!r} is no name for a project: the files of the project get this name. Nothing "
            "changed."
        )
    path = Path(folder).expanduser()
    if not path.is_absolute():
        raise InputError(f"Give the full path of the project folder, not {folder!r}.")
    project = Project(path.resolve(), name)
    if project.folder.exists() and not project.folder.is_dir():
        raise InputError(f"The project folder is a file: {project.folder}. Nothing changed.")
    if not project.folder.parent.is_dir():
        raise InputError(
            f"The folder above the project does not exist: {project.folder.parent}. Nothing changed."
        )
    files = sorted(project.folder.glob("*.kicad_*")) if project.folder.is_dir() else []
    if files:
        raise InputError(
            f"The folder has files of KiCad already: {', '.join(file.name for file in files[:5])}. "
            "Give an other folder: each project has its own. Nothing changed."
        )
    new_folder = not project.folder.exists()
    project.folder.mkdir(exist_ok=True)
    try:
        with open_server(None) as kicad:
            kicad.create_document(str(project.schematic), DocumentType.DOCTYPE_SCHEMATIC)
            kicad.get_schematic().save()
        missing = [
            file.name
            for file in (project.schematic, project.schematic.with_suffix(".kicad_pro"))
            if not file.is_file()
        ]
        if missing:
            raise KicadError(f"KiCad did not make {' and '.join(missing)} in {project.folder}.")
    except KicadError:
        if new_folder and not any(project.folder.iterdir()):
            project.folder.rmdir()
        raise
    return project
