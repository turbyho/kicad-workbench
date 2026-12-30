"""The library tables of a project: their rows, a new row, a new empty library, and the removal of a
row.

KiCad writes the table. A window keeps the tables in its memory, thus the change goes through a
window that is open.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project
from .library_edit import (
    Target,
    add_row,
    check_name,
    check_project_format,
    create,
    one_at_a_time,
    publish,
)
from .library_reader import (
    SUFFIX,
    Kind,
    library_type,
    load_libraries,
    open_libraries,
    project_file,
    table_rows,
)
from .schematic_edit import KICAD_10_FORMAT, format_of
from .session import KicadError, open_server, open_window

ROOT = "${KIPRJMOD}/"


@dataclass(frozen=True)
class Row:
    """A library of a table. uri: as the table has it. path: with the values of its variables."""

    nickname: str
    uri: str
    path: Path
    plugin: str
    items: int
    state: str


def files_of_library(path: Path) -> list[Path]:
    return sorted(path.glob("*.kicad_mod")) if path.is_dir() else [path]


def read_table(project: Project, kind: Kind) -> tuple[list[Row], list[str]]:
    """The libraries of the project table, and the names of the libraries of the global table."""
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope

    with open_libraries(project_file(project), kind) as kicad:
        own = table_rows(kicad, kind, project_only=True)
        raw = kicad.get_library_table(library_type(kind), LibraryTableScope.LTS_PROJECT).rows
        uris = {row.nickname: row.uri for row in raw}
        names = {row.nickname for row in own}
        others = [row.nickname for row in table_rows(kicad, kind) if row.nickname not in names]
        counts = {
            row.nickname: len(kicad.get_library_items(library_type(kind), [row.nickname]))
            for row in own
            if not row.disabled
        }
    rows = [
        Row(
            row.nickname,
            uris.get(row.nickname, row.uri),
            Path(row.uri),
            row.plugin_type,
            counts.get(row.nickname, 0),
            _state(row),
        )
        for row in own
    ]
    return rows, others


def _state(row: Any) -> str:
    path = Path(row.uri)
    if row.disabled:
        return "disabled"
    if row.plugin_type != "KiCad":
        return "no library in the format of KiCad"
    if not path.exists():
        return "⚠️ the files are not there"
    if any(format_of(file) <= KICAD_10_FORMAT for file in files_of_library(path)):
        return "format of KiCad 10 or older: only for reading"
    return ""


def uri_of(project: Project, path: str) -> tuple[str, Path]:
    """The text for the table, and the full path. A path in the project folder starts with
    ${KIPRJMOD}: the project can then move to an other place."""
    folder = project.folder.resolve()
    if path.startswith(ROOT):
        return path, (folder / path.removeprefix(ROOT)).resolve()
    if "${" in path:
        raise InputError(
            f"The path {path!r} has a variable. Only ${{KIPRJMOD}} is possible here: the user can "
            "add the library in KiCad (Preferences, Manage Libraries). Nothing changed."
        )
    full = (folder / Path(path).expanduser()).resolve()
    if full.is_relative_to(folder):
        return ROOT + full.relative_to(folder).as_posix(), full
    return str(full), full


@one_at_a_time
def change_table(
    project: Project, kind: Kind, add: dict[str, str], remove: list[str]
) -> tuple[list[Path], list[str]]:
    """Add and remove rows of the project table. The files of a removed library stay.

    Args:
        project: The project.
        kind: "symbol" or "footprint".
        add: The paths by the names of the libraries. A path that is not there gives a new, empty
            library.
        remove: The names of the libraries.

    Returns:
        The paths of the new empty libraries, and the notes for the answer.

    Raises:
        InputError: A name or a path is not possible, the table has the name already, or the
            project has the format of KiCad 10 or older.
    """
    if not add and not remove:
        raise InputError("Give libraries to add or to remove.")
    check_project_format(project)
    with open_libraries(project_file(project), kind) as kicad:
        own = {row.nickname for row in table_rows(kicad, kind, project_only=True)}
        every = {row.nickname for row in table_rows(kicad, kind)}
    if unknown := [name for name in remove if name not in own]:
        raise InputError(
            f"The project table has no {kind} library {', '.join(unknown)}. It has: "
            f"{', '.join(sorted(own)) or 'none'}. Nothing changed."
        )
    targets = [
        _new_target(project, kind, name, path, every - set(remove)) for name, path in add.items()
    ]
    made: list[Path] = []
    try:
        for _, target in targets:
            if not target.path.exists():
                made.append(target.path)
                _make(target)
            elif target.path.is_file() and format_of(target.path) == 0:
                raise InputError(f"{target.path} is no library of KiCad. Nothing changed.")
    except BaseException:
        for path in made:
            _remove_empty(path)
        raise
    for name in remove:
        _delete_row(project, kind, name)
    notes: list[str] = []
    for uri, target in targets:
        notes += publish(project, target, uri)
    return made, list(dict.fromkeys(notes))


def _new_target(
    project: Project, kind: Kind, name: str, path: str, names: set[str]
) -> tuple[str, Target]:
    check_name(name, "name of a library")
    if name in names:
        raise InputError(
            f"The project table or the global table has the {kind} library {name} already. Nothing "
            "changed."
        )
    uri, full = uri_of(project, path)
    if full.suffix != SUFFIX[kind]:
        raise InputError(f"A {kind} library ends with {SUFFIX[kind]}: {path}. Nothing changed.")
    if full.exists() and full.is_dir() != (kind == "footprint"):
        raise InputError(f"{full} is no {kind} library. Nothing changed.")
    if not full.exists() and not full.parent.parent.is_dir():
        raise InputError(f"The folder {full.parent.parent} does not exist. Nothing changed.")
    return uri, Target(kind, name, full, True)


def _make(target: Target) -> None:
    """Let KiCad write an empty library, in a temporary project."""
    target.path.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder).resolve() / "workshop.kicad_pro"
        file.write_text("{}", encoding="utf-8")
        with open_server(file) as kicad:
            add_row(kicad, target.kind, target.nickname, str(target.path))
            load_libraries(kicad, target.kind)  # KiCad makes no library before the load.
            create(kicad, target)
    if not target.path.exists():
        raise KicadError(f"KiCad did not write the library {target.path}.")


def _remove_empty(path: Path) -> None:
    if path.is_dir():
        path.rmdir()
    else:
        path.unlink(missing_ok=True)


def _delete_row(project: Project, kind: Kind, name: str) -> None:
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope

    own, other = ("schematic", "board") if kind == "symbol" else ("board", "schematic")
    arguments = library_type(kind), name, LibraryTableScope.LTS_PROJECT
    with open_window(project, own) as window, open_window(project, other) as second:
        if table := window or second:
            table.delete_library_table_entry(*arguments)
            return
    with open_server(project_file(project)) as kicad:
        kicad.delete_library_table_entry(*arguments)
