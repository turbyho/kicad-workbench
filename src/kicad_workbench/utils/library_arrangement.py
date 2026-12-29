"""The removal and the new names of items in a library of a project.

The API of KiCad has no command for the two. Thus KiCad writes a symbol library again, with the
symbols that stay: the text of each one is the same as before. A footprint is a file of its own: KiCad
writes the one with the new name, and the old file goes.
"""

import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_reader import read_footprints
from .component_edit import placed_symbols
from .documents import Project
from .library_edit import (
    Item,
    Target,
    add_row,
    check_name,
    convert,
    create,
    files_of,
    items_by_name,
    one_at_a_time,
    publish,
    restore,
    same,
    save_copy,
    target_of,
)
from .library_reader import (
    SUFFIX,
    Kind,
    load_libraries,
    open_libraries,
    project_file,
    read_items,
    split_id,
)
from .schematic_reader import natural_key
from .session import KicadError, open_board, open_schematic, open_server
from .symbol_placement import name_of

RESULT = "kicad_workbench_result"


@dataclass(frozen=True)
class Arranged:
    """The library after the change, and the notes for the answer."""

    target: Target
    names: list[str]
    notes: list[str]


@one_at_a_time
def arrange_items(
    project: Project, kind: Kind, library: str, removed: Sequence[str], renamed: Mapping[str, str]
) -> Arranged:
    """Remove items of a library of the project, and give items a new name.

    Args:
        project: The project.
        kind: "symbol" or "footprint".
        library: The library of the project.
        removed: The names of the items to remove.
        renamed: The new names by the old names.

    Raises:
        InputError: A name is not there or not possible, or a derived symbol needs its parent.
        KicadError: KiCad did not write the library. It is as before.
    """
    with open_libraries(project_file(project), kind) as kicad:
        target, _ = target_of(project, kicad, kind, library)
        if target.is_new:
            raise InputError(f"The project has no library {library!r}. Nothing changed.")
        old = items_by_name(kind, dict(read_items(kicad, kind, [library])))
    check_names(kind, old, removed, renamed)
    new = {renamed.get(name, name): name for name in old if name not in removed}
    files = {file: file.read_bytes() for file in files_of(target)}
    try:
        with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
            write = _write_symbols if kind == "symbol" else _write_footprints
            write(Path(folder).resolve(), target, old, new)
            with open_libraries(
                project_file(project), kind
            ) as kicad:  # A new server reads the library again.
                written = {
                    split_id(key)[1]: convert(kind, key, item)
                    for key, item in read_items(kicad, kind, [library])
                }
        if set(written) != set(new) or not all(same(written[n], old[new[n]]) for n in new):
            raise KicadError("KiCad did not write the same items. The library is as before.")
        return Arranged(target, sorted(new, key=natural_key), publish(project, target))
    except BaseException:
        restore(target, files)
        raise


def check_names(
    kind: Kind, old: Mapping[str, Item], removed: Sequence[str], renamed: Mapping[str, str]
) -> None:
    """Refuse names that are not possible, before the first write."""
    if not removed and not renamed:
        raise InputError("Give a name to remove, or a new name. Nothing changed.")
    if missing := [name for name in (*removed, *renamed) if name not in old]:
        raise InputError(
            f"The library has no {kind} {', '.join(map(repr, missing))}. Nothing changed."
        )
    if both := [name for name in renamed if name in removed]:
        raise InputError(f"{', '.join(both)} cannot go and get a new name. Nothing changed.")
    for name in renamed.values():
        check_name(name, f"name of a {kind}")
    # Two files with names that differ only in the case are one file on some computers.
    counts = Counter(renamed.get(name, name).casefold() for name in old if name not in removed)
    if double := [name for name in renamed.values() if counts[name.casefold()] > 1]:
        raise InputError(f"The library would have two items {', '.join(double)}. Nothing changed.")
    for name in (*removed, *renamed):
        children = [
            child
            for child, item in old.items()
            if getattr(item, "parent", "") == name and child not in removed
        ]
        if children:
            raise InputError(
                f"{name} gives its pins to the derived symbols {', '.join(children)}, thus it cannot "
                "go or get a new name before them. Nothing changed."
            )


def _write_symbols(
    folder: Path, target: Target, old: Mapping[str, Item], new: Mapping[str, str]
) -> None:
    """Let KiCad make a library with the symbols that stay, and take its text."""
    result = folder / f"{RESULT}{SUFFIX['symbol']}"
    with _workshop(folder, target) as kicad:
        add_row(kicad, "symbol", RESULT, str(result))
        load_libraries(kicad, "symbol")
        create(kicad, Target("symbol", RESULT, result, True))
        # A parent comes before the symbols that are derived from it.
        for name in sorted(new, key=lambda name: _depth(old, new[name])):
            save_copy(kicad, "symbol", f"{target.nickname}:{new[name]}", f"{RESULT}:{name}")
    target.path.write_bytes(result.read_bytes())


def _depth(items: Mapping[str, Any], name: str) -> int:
    parent = items[name].parent
    return 1 + _depth(items, parent) if parent else 0


def _write_footprints(
    folder: Path, target: Target, old: Mapping[str, Item], new: Mapping[str, str]
) -> None:
    files = {name: target.path / f"{name}.kicad_mod" for name in old if new.get(name) != name}
    if missing := [str(file) for file in files.values() if not file.is_file()]:
        raise InputError(f"The files are not there: {', '.join(missing)}. Nothing changed.")
    if moved := {name: source for name, source in new.items() if name != source}:
        with _workshop(folder, target) as kicad:
            load_libraries(kicad, "footprint")
            for name, source in moved.items():
                save_copy(
                    kicad,
                    "footprint",
                    f"{target.nickname}:{source}",
                    f"{target.nickname}:{name}",
                )
    for file in files.values():
        file.unlink()


@contextmanager
def _workshop(folder: Path, target: Target) -> Iterator[Any]:
    """A KiCad with a temporary project that has only the library."""
    file = folder / "workshop.kicad_pro"
    file.write_text("{}", encoding="utf-8")
    with open_server(file) as kicad:
        add_row(kicad, target.kind, target.nickname, str(target.path))
        yield kicad


def users_of(
    project: Project, kind: Kind, library: str, names: Sequence[str]
) -> dict[str, list[str]]:
    """The components of the schematic and of the board that name the items of a library."""
    ids = {f"{library}:{name}": name for name in names}
    found: dict[str, set[str]] = {}
    pairs = []
    if project.schematic.is_file():
        with open_schematic(project) as opened:
            for item in placed_symbols(opened.api):
                symbol = item.symbol
                text = name_of(symbol) if kind == "symbol" else symbol.footprint_field.text.value
                pairs.append((text, symbol.reference))
    if kind == "footprint" and project.board.is_file():
        with open_board(project) as opened:
            pairs += [(item.name, item.reference) for item in read_footprints(opened.api)]
    for text, reference in pairs:
        if text in ids:
            found.setdefault(ids[text], set()).add(reference)
    return {name: sorted(found[name], key=natural_key) for name in names if name in found}
