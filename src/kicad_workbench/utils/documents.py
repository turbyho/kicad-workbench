"""The files of a project, and the lock that a window of KiCad holds on them."""

import os
from dataclasses import dataclass
from pathlib import Path

from ..errors import InputError

if os.name == "posix":
    import fcntl


@dataclass(frozen=True)
class Project:
    """A KiCad project: its folder and its name (the project file with no extension)."""

    folder: Path
    name: str

    @property
    def schematic(self) -> Path:
        """The root schematic. KiCad gives it the name of the project."""
        return self.folder / f"{self.name}.kicad_sch"


def find_project(path: str) -> Project:
    """Return the project of a project file, a schematic, a board or a project folder.

    A file belongs to the project with its name. A sheet file has a different name, thus it
    belongs to the only project of its folder.

    Raises:
        InputError: The path is not there, is no KiCad file, or its project is not clear.
    """
    file = Path(path).expanduser().resolve()
    if not file.exists():
        raise InputError(f"The file does not exist: {file}")
    folder = file if file.is_dir() else file.parent
    if file.is_file():
        if file.suffix not in (".kicad_pro", ".kicad_sch", ".kicad_pcb"):
            raise InputError(
                f"{file.name} is not a project, a schematic or a board of KiCad (.kicad_pro, "
                ".kicad_sch or .kicad_pcb)."
            )
        if file.with_suffix(".kicad_pro").is_file():
            return _with_schematic(Project(folder, file.stem))
    names = sorted(project.stem for project in folder.glob("*.kicad_pro"))
    if len(names) == 1:
        return _with_schematic(Project(folder, names[0]))
    if names:
        raise InputError(
            f"The folder {folder} has more than one project: {', '.join(names)}. Give the "
            "project file (.kicad_pro)."
        )
    raise InputError(f"The folder {folder} has no project file (.kicad_pro).")


def _with_schematic(project: Project) -> Project:
    if not project.schematic.is_file():
        raise InputError(f"The project {project.name} has no schematic {project.schematic}.")
    return project


def is_locked(file: Path) -> bool:
    """True when a window of KiCad has the file open.

    KiCad 11 holds flock(2) on the lock file "~<file>.lck" while the document is open. The
    system releases it when the process ends, thus a lock file with no flock is from a crash.
    Windows has no flock: there, each lock file counts.
    """
    lock = file.with_name(f"~{file.name}.lck")
    if os.name != "posix":
        return lock.exists()
    try:
        descriptor = os.open(lock, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False
