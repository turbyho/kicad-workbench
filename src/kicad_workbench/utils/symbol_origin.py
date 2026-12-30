"""The library of each placed symbol.

A schematic can have a copy of a library symbol under an own name ("R_1"). KiCad then gives this name
over the API with no library. The schematic file has the two: "lib_name" is the name of the copy, and
"lib_id" is the library symbol.
"""

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .component_edit import Placed
from .documents import Project
from .file_text import child, children
from .schematic_edit import schematic_files


def library_ids(project: Project, schematic: Any, placed: list[Placed]) -> dict[str, str]:
    """The library ID of each placed symbol by its UUID. It is ":R_1" for a copy that a window did not
    save yet: only the file tells its library."""
    names = {item.symbol.id.value: _name(item.symbol) for item in placed}
    if any(name.startswith(":") for name in names.values()):
        known = _copies(schematic_files(project, schematic, new_sheets=True))
        for key, name in names.items():
            copy, lib_id = known.get(key, ("", ""))
            if name == f":{copy}":
                names[key] = lib_id
    return names


def _name(symbol: Any) -> str:
    lib_id = symbol.proto.lib_id
    if not lib_id.entry_name:
        lib_id = symbol.proto.definition.id
    return f"{lib_id.library_nickname}:{lib_id.entry_name}"


def _copies(files: Iterable[Path]) -> dict[str, tuple[str, str]]:
    """The name of the copy and the library ID of each symbol that has a copy, by its UUID."""
    found = {}
    for file in files:
        text = file.read_text(encoding="utf-8")
        for place, close in children(text, text.index("(")):
            if re.match(r"\(symbol\s", text[place:close]) and child(text, place, "lib_name"):
                name, lib_id, key = (
                    _value(text, place, item) for item in ("lib_name", "lib_id", "uuid")
                )
                found[key] = name, lib_id
    return found


def _value(text: str, start: int, name: str) -> str:
    place = child(text, start, name)
    match = re.search(r'"(?:[^"\\]|\\.)*"', text[slice(*place)]) if place else None
    return json.loads(match[0]) if match else ""
