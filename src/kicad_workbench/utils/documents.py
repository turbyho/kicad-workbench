"""The files of a project, and the lock that a window of KiCad holds on them."""

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..errors import InputError
from .shared_lock import SharedLock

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

    @property
    def board(self) -> Path:
        """The board. KiCad gives it the name of the project."""
        return self.folder / f"{self.name}.kicad_pcb"


_changes: dict[Project, SharedLock] = {}
_changes_guard = threading.Lock()


@contextmanager
def one_change(project: Project) -> Iterator[None]:
    """Let one change of a project wait for the end of the other one.

    An agent can call two tools at the same time, and two sessions have a server each. With no
    window, each call has its own KiCad: it reads the files, changes them in its memory and saves
    them, thus the second save would remove the first change. The schematic and the board have one
    lock, because the two write the project file.
    """
    with _changes_guard:
        lock = _changes.setdefault(project, SharedLock(f"project {project.folder / project.name}"))
    with lock:
        yield


def find_project(path: str) -> Project:
    """Return the project of a project file, a schematic, a board or a project folder.

    A file belongs to the project with its name. A sheet file has a different name, thus it
    belongs to the only project of its folder.

    Raises:
        InputError: The path is not there, is no KiCad file, or its project is not clear, or the
            project has no schematic.
    """
    project = _find(path)
    if not project.schematic.is_file():
        raise InputError(f"The project {project.name} has no schematic {project.schematic}.")
    return project


def find_board(path: str) -> Project:
    """Return the project of a board, a project file, a schematic or a project folder.

    A board with no project of its name is a project of its own, as in the board editor.

    Raises:
        InputError: The path is not there, is no KiCad file, or its project is not clear, or the
            project has no board.
    """
    file = Path(path).expanduser().resolve()
    if file.suffix == ".kicad_pcb" and file.is_file():
        return Project(file.parent, file.stem)
    project = _find(path)
    if not project.board.is_file():
        raise InputError(
            f"The project {project.name} has no board {project.board}. The tool "
            "create_board makes one."
        )
    return project


def find_any_project(path: str) -> Project:
    """Return the project of a file or a folder. It can have only a schematic or only a board.

    Raises:
        InputError: The path is not there, is no KiCad file, or its project is not clear.
    """
    return _find(path)


def _find(path: str) -> Project:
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
            return Project(folder, file.stem)
    names = sorted(project.stem for project in folder.glob("*.kicad_pro"))
    if len(names) == 1:
        return Project(folder, names[0])
    if names:
        raise InputError(
            f"The folder {folder} has more than one project: {', '.join(names)}. Give the "
            "project file (.kicad_pro)."
        )
    raise InputError(f"The folder {folder} has no project file (.kicad_pro).")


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
