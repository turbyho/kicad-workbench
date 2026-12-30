"""A new item in a library of a project: a copy of a library item, or an item that the server draws.

KiCad writes the library, in a temporary project whose tables have the libraries of the user. Thus
an error leaves the tables of the user as they were. The path of each change:

1. Refuse a library that KiCad cannot change correctly, or that an editor has open.
2. KiCad copies the item into the library (with its parents, for a derived symbol).
3. A new KiCad reads the library again, for the comparison with the source.
4. A new library gets its row in the project table, and an open window loads the library again.
"""

import functools
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project, is_locked
from .library_reader import (
    SUFFIX,
    Kind,
    LibraryFootprint,
    Symbol,
    footprint_of,
    library_type,
    load_libraries,
    open_libraries,
    orphans,
    project_file,
    read_item,
    read_items,
    split_id,
    symbol_of,
    table_rows,
)
from .schematic_edit import check_format
from .session import KicadError, edited_library_items, open_server, open_window
from .shared_lock import SharedLock

DRAFT = "kicad_workbench_draft"
# The characters that a file name or a library ID cannot have.
_BAD = re.compile(r'[\\/:*?"<>|{}$\x00-\x1f]|^\s|\s$|^$')

_one_change = SharedLock("libraries")

Item = Symbol | LibraryFootprint


def one_at_a_time[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """An agent can call two tools at the same time, also from two sessions, and a library is one
    file: the second change waits for the first one."""

    @functools.wraps(function)
    def wait(*args: P.args, **kwargs: P.kwargs) -> R:
        with _one_change:
            return function(*args, **kwargs)

    return wait


@dataclass(frozen=True)
class Target:
    """A library that gets an item. is_new: the project table has no row for it."""

    kind: Kind
    nickname: str
    path: Path
    is_new: bool


@dataclass(frozen=True)
class Written:
    """The result: the item as KiCad reads it from the library, and the notes for the answer."""

    item: Item
    target: Target
    parents: list[str] = field(default_factory=list)
    replaced: bool = False
    notes: list[str] = field(default_factory=list)


def check_name(name: str, noun: str) -> None:
    """Refuse a name that a library cannot have."""
    if _BAD.search(name):
        raise InputError(
            f"{name!r} is not a possible {noun}: it is empty, or it has a space at an end or one "
            'of the characters \\ / : * ? " < > | { } $.'
        )


def convert(kind: Kind, lib_id: str, message: Any) -> Item:
    """An item from its message."""
    return symbol_of(lib_id, message) if kind == "symbol" else footprint_of(lib_id, message)


@one_at_a_time
def copy_item(
    project: Project, kind: Kind, lib_id: str, library: str, new_name: str = ""
) -> Written:
    """Copy an item of a library into a library of the project, with the parents of a symbol.

    new_name: the name of the copy. Only with it, the two libraries can be the same.

    Raises:
        InputError: The library cannot get the item, or it has a different item of that name.
        KicadError: KiCad did not copy the item, or the copy is not equal to its source.
    """
    source_library, old_name = split_id(lib_id)
    name = new_name or old_name
    check_name(name, f"name of a {kind}")
    if source_library == library and name == old_name:
        raise InputError("The source and the target are the same: give the copy a new name.")
    file = project_file(project)
    with open_libraries(file, kind) as kicad:
        target, rows = target_of(project, kicad, kind, library)
        source = convert(kind, lib_id, read_item(kicad, kind, lib_id))
        chain = [source]
        while kind == "symbol" and chain[-1].parent:
            parent = f"{source_library}:{chain[-1].parent}"
            chain.append(convert(kind, parent, read_item(kicad, kind, parent)))
        content = {} if target.is_new else dict(read_items(kicad, kind, [library]))
    known = items_by_name(kind, content)
    if name in known:
        raise InputError(f"The library {library} has a {kind} {name!r} already. Nothing changed.")
    needed = []
    for parent in reversed(chain[1:]):
        entry = split_id(parent.lib_id)[1]
        if entry not in known:
            needed.append(parent.lib_id)
        elif not same(known[entry], parent):
            raise InputError(
                f"{lib_id} is derived from {parent.lib_id}, and the library {library} has a "
                f"different symbol with the name {entry!r}. Copy it into an other library. Nothing "
                "changed."
            )

    def copy(kicad: Any) -> None:
        for item in needed:
            save_copy(kicad, kind, item, f"{library}:{split_id(item)[1]}")
        save_copy(kicad, kind, lib_id, f"{library}:{name}")

    written = write_library(project, target, rows, copy, lambda item: same(item, source), name)
    return replace(written, parents=[split_id(parent)[1] for parent in needed])


@one_at_a_time
def add_item(
    project: Project, kind: Kind, library: str, name: str, text: str, overwrite: bool
) -> Written:
    """Add an item that the server draws to a library of the project.

    Args:
        project: The project.
        kind: "symbol" or "footprint".
        library: The library of the project. A new one is possible.
        name: The name of the item.
        text: The item in the file format of KiCad: a library with only this symbol, or a
            footprint.
        overwrite: Replace an item with this name.

    Raises:
        InputError: The library cannot get the item, or it has an item of that name.
        KicadError: KiCad did not write the item.
    """
    check_name(name, f"name of a {kind}")
    with open_libraries(project_file(project), kind) as kicad:
        target, rows = target_of(project, kicad, kind, library)
        content = {} if target.is_new else dict(read_items(kicad, kind, [library]))
    replaced = name in items_by_name(kind, content)
    if replaced and not overwrite:
        raise InputError(
            f"The library {library} has a {kind} {name!r} already. Nothing changed. Ask the user "
            "before you replace it (replace=True)."
        )
    draft: list[Item] = []

    def add(kicad: Any) -> None:
        draft.append(convert(kind, name, read_item(kicad, kind, f"{DRAFT}:{name}")))
        save_copy(kicad, kind, f"{DRAFT}:{name}", f"{library}:{name}", overwrite)

    written = write_library(
        project, target, rows, add, lambda item: same(item, draft[0]), name, text
    )
    return replace(written, replaced=replaced)


def items_by_name(kind: Kind, content: dict[str, Any]) -> dict[str, Item]:
    """The items of the target library, by name. Refuse a library that KiCad cannot change."""
    if kind == "symbol" and (lost := orphans(content.items())):
        names = ", ".join(f"{name} (parent {parent})" for name, parent in lost.items())
        raise InputError(
            f"The library has derived symbols with no parent: {names}. KiCad refuses each change "
            "of such a library, and kicad-cli cannot load it. Bring back the library from a "
            "backup or from the version control. Nothing changed."
        )
    return {split_id(key)[1]: convert(kind, key, item) for key, item in content.items()}


def same(one: Item, two: Item) -> bool:
    """True when two items are equal, with no comparison of the library."""
    return replace(one, lib_id="") == replace(two, lib_id="")


def check_project_format(project: Project) -> None:
    """Refuse a project with a schematic or a board of KiCad 10 or older."""
    documents = (project.schematic, project.board)
    check_format([file for file in documents if file.is_file()], "project")


def target_of(
    project: Project, kicad: Any, kind: Kind, library: str, is_there: bool = False
) -> tuple[Target, list[Any]]:
    """The library that gets the item, and the rows of the project table.

    is_there: the change is for an item that the library has already.
    """
    from kipy.proto.common.types import DocumentType

    rows = table_rows(kicad, kind, project_only=True)
    row = next((row for row in rows if row.nickname == library), None)
    if row is None and is_there:
        raise InputError(
            f"The project has no library {library!r} of its own. For a {kind} of KiCad, call "
            "copy_to_project_library first, and change the copy. Nothing changed."
        )
    if row is None:
        check_name(library, "name of a library")
        if any(other.nickname == library for other in table_rows(kicad, kind)):
            raise InputError(
                f"{library} is a library of the global table. The tool writes only to a library "
                "of the project. Give an other name: the tool makes a new library."
            )
        path = project.folder / f"{library}{SUFFIX[kind]}"
        if path.exists():
            raise InputError(
                f"{path} is there, but the library table of the project does not have it. "
                "change_library_table adds it. Or give an other name."
            )
    else:
        path = Path(row.uri)
        if row.disabled or row.plugin_type != "KiCad" or path.suffix != SUFFIX[kind]:
            raise InputError(
                f"The library {library} is disabled, or it is no library in the format of KiCad."
            )
        if not path.exists():
            raise InputError(f"The files of the library {library} are not there: {path}")
        check_format(path.glob("*.kicad_mod") if path.is_dir() else [path], "library")
    check_project_format(project)
    editor = "SYMBOL" if kind == "symbol" else "FOOTPRINT"
    for document in edited_library_items(DocumentType.Value(f"DOCTYPE_{editor}")):
        if document.lib_id.library_nickname == library:
            raise InputError(
                f"The {kind} editor of KiCad has {library}:{document.lib_id.entry_name} open. Ask "
                "the user to save it and to close the editor: the editor can write its old "
                "content over the change. Nothing changed."
            )
    return Target(kind, library, path, row is None), rows


def write_library(
    project: Project,
    target: Target,
    rows: list[Any],
    change: Callable[[Any], None],
    is_correct: Callable[[Item], bool],
    name: str,
    draft: str = "",
) -> Written:
    """Change a library, read it again, and give a new library its row in the project table."""
    kind = target.kind
    old = {file: file.read_bytes() for file in files_of(target)}
    try:
        with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
            file = Path(folder).resolve() / "workshop.kicad_pro"
            file.write_text("{}", encoding="utf-8")
            with open_server(file) as kicad:
                for row in rows:
                    if not row.disabled:
                        add_row(kicad, kind, row.nickname, row.uri, row.plugin_type)
                if target.is_new:
                    add_row(kicad, kind, target.nickname, str(target.path))
                if draft:
                    add_row(kicad, kind, DRAFT, str(_write_draft(file.parent, kind, name, draft)))
                load_libraries(kicad, kind)
                if target.is_new:
                    create(kicad, target)
                change(kicad)
            with open_libraries(file, kind) as kicad:  # A new server reads the library again.
                content = dict(read_items(kicad, kind, [target.nickname]))
        lib_id = f"{target.nickname}:{name}"
        if lib_id not in content:
            raise KicadError(f"KiCad did not write the {kind} {name}. Nothing changed.")
        item = convert(kind, lib_id, content[lib_id])
        if not is_correct(item) or (kind == "symbol" and orphans(content.items())):
            raise KicadError(
                f"The library did not get the same {kind} {name}. The library is as before."
            )
        return Written(item, target, notes=publish(project, target))
    except BaseException:
        restore(target, old)
        raise


def files_of(target: Target) -> list[Path]:
    if target.path.is_dir():
        return sorted(target.path.glob("*.kicad_mod"))
    return [target.path] if target.path.is_file() else []


def restore(target: Target, old: dict[Path, bytes]) -> None:
    """Bring back the files of the library, and remove the files that this call made."""
    for file in files_of(target):
        if file not in old:
            file.unlink()
    for file, content in old.items():
        file.write_bytes(content)
    if target.is_new and target.path.is_dir():
        target.path.rmdir()


def _write_draft(folder: Path, kind: Kind, name: str, text: str) -> Path:
    path = folder / f"{DRAFT}{SUFFIX[kind]}"
    if kind == "symbol":
        path.write_text(text, encoding="utf-8", newline="\n")
    else:
        path.mkdir()
        (path / f"{name}.kicad_mod").write_text(text, encoding="utf-8", newline="\n")
    return path


def add_row(kicad: Any, kind: Kind, nickname: str, uri: str, plugin: str = "KiCad") -> None:
    from kipy.common_types import LibraryTableEntry
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope

    row = LibraryTableEntry()
    row.type, row.nickname, row.uri, row.plugin_type = library_type(kind), nickname, uri, plugin
    kicad.add_library_table_entry(row, LibraryTableScope.LTS_PROJECT)


def create(kicad: Any, target: Target) -> None:
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope

    kicad.create_library(library_type(target.kind), LibraryTableScope.LTS_PROJECT, target.nickname)


def save_copy(kicad: Any, kind: Kind, source: str, new: str, overwrite: bool = False) -> None:
    from kipy.proto.common.types import DocumentType

    document = DocumentType.Value(f"DOCTYPE_{kind.upper()}")
    kicad.open_document(source, document)
    item = kicad.get_symbol() if kind == "symbol" else kicad.get_footprint()
    item.save_as(new, overwrite=overwrite)
    kicad.close_document(item.document)


def publish(project: Project, target: Target, uri: str = "") -> list[str]:
    """Give a new library its row in the project table, and let an open window read the library.

    A window keeps the tables in its memory. Thus the row goes through a window that is open.
    uri: the path for the row. Default: the library is in the project folder.
    """
    from kipy.errors import KiCadError
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope

    own, other = ("schematic", "board") if target.kind == "symbol" else ("board", "schematic")
    uri = uri or "${KIPRJMOD}/" + target.path.name
    with open_window(project, own) as window, open_window(project, other) as second:
        if target.is_new:
            if table := window or second:
                add_row(table, target.kind, target.nickname, uri)
            else:
                with open_server(project_file(project)) as kicad:
                    add_row(kicad, target.kind, target.nickname, uri)
        if window is None and second is None:
            if is_locked(project.schematic) or is_locked(project.board):
                return [
                    "⚠️ A window of KiCad has the project open, and its API is off. The window does "
                    "not know the change: tell the user to close the project and to open it again."
                ]
            return []
        if window is None:
            return []
        try:
            window.reload_library(
                library_type(target.kind), LibraryTableScope.LTS_PROJECT, [target.nickname]
            )
        except KiCadError as error:
            return [
                f"⚠️ The open window did not load the library again ({error}). Tell the user to "
                "close the project and to open it again."
            ]
    return ["The open window of KiCad loaded the library again."]
