"""The change of the pads of a footprint in a library of a project, through the API of KiCad."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..errors import InputError
from .board_edit import to_nm
from .documents import Project
from .footprint_drawing import NewPad, smallest_gap
from .library_edit import (
    Written,
    items_by_name,
    one_at_a_time,
    same,
    target_of,
    write_library,
)
from .library_reader import (
    LibraryFootprint,
    Pad,
    open_libraries,
    pad_order,
    project_file,
    read_items,
    split_id,
)


@dataclass(frozen=True)
class PadChange:
    """The new values of a pad in mm, from the anchor, Y downwards. None: no change."""

    number: str | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None


@one_at_a_time
def edit_footprint(
    project: Project, lib_id: str, pads: Mapping[str, PadChange], removed: tuple[str, ...]
) -> tuple[LibraryFootprint, Written]:
    """Change or remove pads of a footprint in a library of the project, by their numbers.

    Returns:
        The footprint before the change, and the result.

    Raises:
        InputError: The library cannot change, or a value is not possible.
        KicadError: KiCad did not write exactly the change. The library is as before.
    """
    library, name = split_id(lib_id)
    with open_libraries(project_file(project), "footprint") as kicad:
        target, rows = target_of(project, kicad, "footprint", library, is_there=True)
        known = items_by_name("footprint", dict(read_items(kicad, "footprint", [library])))
    if name not in known:
        raise InputError(f"The library {library} has no footprint {name!r}. Nothing changed.")
    before = known[name]
    wanted = changed_footprint(before, pads, removed)
    if wanted == before:
        raise InputError(f"{lib_id} has these values already. Nothing changed.")

    def change(kicad: Any) -> None:
        from kipy.proto.common.types import DocumentType

        kicad.open_document(lib_id, DocumentType.DOCTYPE_FOOTPRINT)
        footprint = kicad.get_footprint()
        _change_pads(footprint, pads, removed)
        footprint.save()
        kicad.close_document(footprint.document)

    written = write_library(project, target, rows, change, lambda item: same(item, wanted), name)
    return before, written


def _change_pads(footprint: Any, pads: Mapping[str, PadChange], removed: tuple[str, ...]) -> None:
    from kipy.geometry import Vector2
    from kipy.proto.common.types import KiCadObjectType

    changed, gone = [], []
    for pad in footprint.get_items([KiCadObjectType.KOT_PCB_PAD]):
        if pad.number in removed:
            gone.append(pad)
        if (new := pads.get(pad.number)) is None:
            continue
        x, y = pad.position.x, pad.position.y
        pad.position = Vector2.from_xy(
            x if new.x is None else to_nm(new.x), y if new.y is None else to_nm(new.y)
        )
        for layer in pad.padstack.copper_layers:
            width = layer.size.x if new.width is None else to_nm(new.width)
            height = layer.size.y if new.height is None else to_nm(new.height)
            layer.size = Vector2.from_xy(width, height)
        if new.number is not None:
            pad.number = new.number
        changed.append(pad)
    if changed:
        footprint.update_items(changed)
    if gone:
        footprint.remove_items(gone)


def changed_footprint(
    before: LibraryFootprint, pads: Mapping[str, PadChange], removed: tuple[str, ...]
) -> LibraryFootprint:
    """The footprint after the change.

    Raises:
        InputError: A number is not there, more than one pad has it, or a value is not possible.
    """
    if not pads and not removed:
        raise InputError("Give a pad to change or to remove. Nothing changed.")
    counts = Counter(pad.number for pad in before.pads if pad.number)
    if missing := [number for number in (*pads, *removed) if number not in counts]:
        raise InputError(
            f"The footprint has no pad {', '.join(map(repr, missing))}. Nothing changed."
        )
    if more := [number for number in pads if counts[number] > 1]:
        raise InputError(
            f"More than one pad has the number {', '.join(more)}. Draw the footprint again with "
            "create_footprint (replace). Nothing changed."
        )
    if both := [number for number in pads if number in removed]:
        raise InputError(f"The pads {', '.join(both)} cannot change and go. Nothing changed.")
    result = []
    for pad in before.pads:
        if pad.number in removed:
            continue
        if new := pads.get(pad.number):
            pad = _changed_pad(pad, new)
        result.append(pad)
    return replace(before, pads=sorted(result, key=pad_order))


def _changed_pad(pad: Pad, new: PadChange) -> Pad:
    values = {
        name: to_nm(value) / 1e6
        for name in ("x", "y", "width", "height")
        if (value := getattr(new, name)) is not None
    }
    if new.number is not None:
        values["number"] = new.number
    result = replace(pad, **values)
    if not result.number.strip():
        raise InputError("A pad needs a number. Nothing changed.")
    if min(result.width, result.height) <= 0:
        raise InputError(
            f"The pad {pad.number} needs a width and a height above 0. Nothing changed."
        )
    if result.shape == "circle" and result.width != result.height:
        raise InputError(
            f"The pad {pad.number} is a circle: the width and the height must be equal. Nothing "
            "changed."
        )
    holes = [float(size) for size in pad.drill.split(" x ") if size]
    if holes and "np" not in pad.type:
        width, height = holes if len(holes) == 2 else holes * 2
        if width >= result.width or height >= result.height:
            raise InputError(
                f"The drill of the pad {pad.number} ({pad.drill} mm) leaves no copper around it. "
                "Nothing changed."
            )
    return result


def pad_warnings(footprint: LibraryFootprint) -> list[str]:
    """The pads that touch, and the pads that are not in the courtyard."""
    pads = [
        NewPad(pad.number, pad.x, pad.y, pad.width, pad.height, rotation=pad.rotation)
        for pad in footprint.pads
        if pad.number
    ]
    found = []
    nearest = smallest_gap(pads)
    if nearest and nearest[0] == 0:
        found.append(f"⚠️ The pads {nearest[1]} and {nearest[2]} touch.")
    if footprint.courtyard:
        left, top, right, bottom = footprint.courtyard
        outside = [
            pad.number
            for pad in pads
            if pad.box()[0] < left
            or pad.box()[1] < top
            or pad.box()[2] > right
            or pad.box()[3] > bottom
        ]
        if outside:
            names = ", ".join(dict.fromkeys(outside))
            found.append(
                f"⚠️ These pads are not fully in the courtyard: {names}. The tool does not change "
                "the courtyard and the silkscreen."
            )
    return found
