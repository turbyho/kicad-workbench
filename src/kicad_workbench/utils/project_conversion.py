"""The conversion of a project of KiCad 10 or older to the format of KiCad 11.

KiCad writes all files. The API saves the schematic: "kicad-cli sch upgrade" converts only the
root sheet, and it does not write the data that KiCad 11 keeps in the project file (for example
the bus aliases), thus the nets can change. kicad-cli converts the board and the libraries.
"""

import subprocess
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project, is_locked
from .kicad_cli import find_kicad_cli
from .schematic_edit import KICAD_10_FORMAT, format_of, save_schematic, schematic_files
from .schematic_reader import Netlist, read_netlist
from .session import KicadError, open_board, open_schematic

# The last formats of KiCad 10 for each type of file.
KICAD_10_FORMATS = {
    ".kicad_sch": KICAD_10_FORMAT,
    ".kicad_pcb": 20260206,
    ".kicad_mod": 20260206,
    ".kicad_sym": 20251024,
}
CONVERT_LIMIT = 600
# The files that KiCad locks, and the window that has each of them open.
WINDOWS = {
    ".kicad_sch": "schematic editor",
    ".kicad_pcb": "board editor",
    ".kicad_pro": "project",
}


@dataclass(frozen=True)
class Library:
    """A library of a project table: a .kicad_sym file or a .pretty folder."""

    nickname: str
    path: Path

    def files(self) -> list[Path]:
        """The files of the library."""
        return sorted(self.path.glob("*.kicad_mod")) if self.path.is_dir() else [self.path]


@dataclass(frozen=True)
class Content:
    """The files of a project that a conversion changes, and the libraries that it leaves."""

    sheets: list[Path]
    boards: list[Path]
    libraries: list[Library]
    left: list[str]
    netlist: Netlist | None  # None: a project with only a board.

    def files(self) -> list[Path]:
        """All files that a conversion can change, without the settings of the project."""
        files = [*self.sheets, *self.boards]
        files += [file for library in self.libraries for file in library.files()]
        return list(dict.fromkeys(files))


@dataclass(frozen=True)
class Conversion:
    """The result of a conversion. With no backup, the project had the new format already."""

    converted: list[Path] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    backup: Path | None = None


def is_old(file: Path) -> bool:
    """True when a file has the format of KiCad 10 or older."""
    return format_of(file) <= KICAD_10_FORMATS[file.suffix]


def convert_project(project: Project, shared: tuple[str, ...] = ()) -> Conversion:
    """Convert the schematic, the board and the project libraries, all or nothing.

    shared: the names of the libraries to convert although they are in an other git repository (a
    submodule). An other project can use them with KiCad 10. KiCad 11 can read the old format.

    Raises:
        InputError: A window has the project open, or a sheet file is outside the project.
        KicadError: KiCad did not convert a file, or the schematic has other components or
            nets after the conversion. The project has its files from before again.
    """
    _check_closed(project)
    content = _read(project, shared)
    old = [file for file in content.files() if is_old(file)]
    if not old:
        return Conversion(left=content.left)
    settings = [project.folder / f"{project.name}{end}" for end in (".kicad_pro", ".kicad_prl")]
    files = [*content.files(), *settings]
    _check_closed(project)  # The user can open a window while KiCad reads the project.
    originals = {file: file.read_bytes() for file in files if file.is_file()}
    backup = _write_backup(project, originals)
    try:
        _convert(project, content, set(old))
        _check(project, content, old)
    except BaseException:
        _restore(files, originals)
        backup.unlink()
        raise
    return Conversion(old, content.left, backup)


def _check_closed(project: Project) -> None:
    """Refuse a project that KiCad has open. The lock of KiCad tells it, not the user."""
    files = [project.folder / f"{project.name}{end}" for end in WINDOWS]
    if found := [file for file in files if is_locked(file)]:
        raise _open_error(found)


def _open_error(files: list[Path]) -> InputError:
    names = ", ".join(f"{file.name} ({WINDOWS[file.suffix]})" for file in files)
    return InputError(
        f"KiCad has the project open: {names}. The tool changed nothing. An open window would "
        "write its old content over the converted files.\n\n"
        "Ask the user to save the project and to close it in KiCad, and wait for the answer. "
        "Then call this tool again: it does the check again. When the project is still open, "
        "tell the user which window is open, and ask again. Do not go around this check: do not "
        "end KiCad, do not delete its lock files, and do not convert the files in a different way."
    )


def _read(project: Project, shared: tuple[str, ...]) -> Content:
    sheets, netlist = [], None
    if project.schematic.is_file():
        with open_schematic(project) as opened:
            if opened.source.in_window:
                raise _open_error([project.schematic])
            sheets = sorted(schematic_files(project, opened.api))
            tables = _library_rows(opened.api)
            netlist = read_netlist(opened.api)
    else:
        with open_board(project) as opened:
            if opened.source.in_window:
                raise _open_error([project.board])
            tables = _library_rows(opened.api)
    folder = project.folder.resolve()
    outside = [str(sheet) for sheet in sheets if _is_shared(sheet, folder)]
    if outside:
        raise InputError(
            f"The project uses sheet files outside its folder or its git repository: "
            f"{', '.join(outside)}. An other "
            "project can use them too, thus the tool does not convert them. The user opens the "
            "schematic in KiCad 11 and saves it. The tool changed nothing."
        )
    if unknown := set(shared) - {row.nickname for row in tables}:
        raise InputError(
            f"The project tables have no library {', '.join(sorted(unknown))}. Nothing changed."
        )
    libraries, left = [], []
    for row in tables:
        path = Path(row.uri).resolve()
        if row.plugin_type != "KiCad" or path.suffix not in (".kicad_sym", ".pretty"):
            left.append(f"{row.nickname}: the type {row.plugin_type} ({row.uri})")
        elif not path.is_relative_to(folder):
            left.append(f"{row.nickname}: outside the project folder ({row.uri})")
        elif not path.exists():
            left.append(f"{row.nickname}: the library is not there ({row.uri})")
        elif _is_shared(path, folder) and row.nickname not in shared:
            found = Library(row.nickname, path)
            if any(is_old(file) for file in found.files()):
                left.append(
                    f"{row.nickname}: in an other git repository, thus other projects can use it "
                    f"({row.uri}). KiCad 11 reads the old format, but the tools cannot change the "
                    "library"
                )
        else:
            libraries.append(Library(row.nickname, path))
    board = project.folder / f"{project.name}.kicad_pcb"
    return Content(sheets, [board] if board.is_file() else [], libraries, left, netlist)


def _is_shared(path: Path, folder: Path) -> bool:
    """True for a path outside the project folder, or in an other git repository below it."""
    if not path.is_relative_to(folder):
        return True
    between = [place for place in (path, *path.parents) if place.is_relative_to(folder)]
    return any((place / ".git").exists() for place in between if place != folder)


def _library_rows(document: Any) -> list[Any]:
    """The rows of the library tables of the project, with the full paths."""
    from kipy.kicad import KiCad
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType

    kicad = KiCad.from_client(document.client)
    rows = []
    for kind in (LibraryType.LT_SYMBOL, LibraryType.LT_FOOTPRINT, LibraryType.LT_DESIGN_BLOCK):
        table = kicad.get_library_table(kind, LibraryTableScope.LTS_PROJECT, substituted=True)
        rows += table.rows
    return rows


def _write_backup(project: Project, originals: dict[Path, bytes]) -> Path:
    time = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = project.folder / f"{project.name}-before-kicad-11-{time}.zip"
    with zipfile.ZipFile(backup, "x", zipfile.ZIP_DEFLATED) as archive:
        for file, content in originals.items():
            archive.writestr(str(file.relative_to(project.folder)), content)
    return backup


def _convert(project: Project, content: Content, old: set[Path]) -> None:
    if old & set(content.sheets):
        with open_schematic(project) as opened:
            if opened.source.in_window:
                raise KicadError("A window opened the schematic during the conversion.")
            save_schematic(project, opened.api)
    for board in content.boards:
        if board in old:
            _run("pcb", board)
    for library in content.libraries:
        if old & set(library.files()):
            _run("fp" if library.path.is_dir() else "sym", library.path)


def _run(kind: str, path: Path) -> None:
    command = [find_kicad_cli(), kind, "upgrade", str(path)]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=CONVERT_LIMIT, check=False
        )
    except subprocess.TimeoutExpired as error:
        raise KicadError(f"kicad-cli did not convert {path.name} in {CONVERT_LIMIT} s.") from error
    if result.returncode:
        reason = (result.stderr or result.stdout).strip()
        raise KicadError(f"kicad-cli did not convert {path.name}: {reason}")


def _check(project: Project, content: Content, old: list[Path]) -> None:
    wrong = [file.name for file in old if is_old(file)]
    if wrong:
        raise KicadError(f"KiCad did not convert: {', '.join(wrong[:10])}.")
    if content.netlist is None:
        return
    with open_schematic(project) as opened:
        netlist = read_netlist(opened.api)
    different = [
        name
        for name in ("components", "nets")
        if getattr(netlist, name) != getattr(content.netlist, name)
    ]
    if different:
        raise KicadError(f"The schematic has other {' and '.join(different)} after the conversion.")


def _restore(files: list[Path], originals: dict[Path, bytes]) -> None:
    for file in files:
        if file not in originals:
            file.unlink(missing_ok=True)
        elif not file.is_file() or file.read_bytes() != originals[file]:
            file.write_bytes(originals[file])
