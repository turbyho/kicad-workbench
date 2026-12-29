"""The change of the stackup of a board.

The API of KiCad 11 gives the stackup, but it cannot change it ("not yet implemented"). Thus this
module writes the section "stackup" of the board file, in the format that KiCad documents. It
writes only a copy of the board. KiCad reads the copy, and the API must give the new values. KiCad
saves the copy, and all other text of the board must be the same. Only then the copy replaces the
board.

KiCad does not calculate the thickness of the board from the stackup of a file, thus the module
also writes the total.
"""

import math
import os
import re
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .documents import Project
from .library_text import quoted
from .schematic_edit import check_format, check_lock
from .session import KicadError, open_board, open_window

TYPES = ("core", "prepreg")
MASK, SILK, PASTE = "Solder Mask", "Silk Screen", "Solder Paste"
MASK_THICKNESS = 0.01  # The default of KiCad, in mm.


@dataclass(frozen=True)
class Dielectric:
    """A layer between two copper layers. The thickness is in mm."""

    type: str
    thickness: float
    epsilon_r: float
    loss_tangent: float = 0.02
    material: str = "FR4"


@dataclass(frozen=True)
class Stackup:
    """The layers from the top to the bottom. An empty finish and None for the control of the
    impedance: no change."""

    copper: tuple[float, ...]
    dielectrics: tuple[Dielectric, ...]
    finish: str = ""
    impedance_control: bool | None = None


def check_stackup(new: Stackup) -> None:
    """Raise an InputError when a value of a stackup is not possible."""
    if len(new.copper) < 2 or len(new.dielectrics) != len(new.copper) - 1:
        raise InputError(
            f"A stackup has one dielectric layer between each two copper layers, not "
            f"{len(new.dielectrics)} for {len(new.copper)} copper layers. Nothing changed."
        )
    sizes = [*new.copper, *(item.thickness for item in new.dielectrics)]
    if not all(math.isfinite(size) and 0 < size < 10 for size in sizes):
        raise InputError("A thickness of the stackup is not possible (mm). Nothing changed.")
    for item in new.dielectrics:
        if item.type not in TYPES:
            raise InputError(f"{item.type!r} is not core or prepreg. Nothing changed.")
        if not (1 <= item.epsilon_r < 100 and 0 <= item.loss_tangent < 1):
            raise InputError(
                "The epsilon r (1 or more) or the loss tangent (0 to 1) of a layer is not "
                "possible. Nothing changed."
            )


def _end(text: str, start: int) -> int:
    """The index after the parenthesis that closes the one at "start"."""
    depth = 0
    for match in re.compile(r'"(?:[^"\\]|\\.)*"|[()]', re.S).finditer(text, start):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if depth == 0:
            return match.end()
    raise InputError("The text of the board file is not complete. Nothing changed.")


def _children(text: str, start: int) -> Iterator[tuple[int, int]]:
    """The places of the lists that are directly in the list at "start"."""
    end = _end(text, start) - 1
    place = text.find("(", start + 1)
    while 0 <= place < end:
        close = _end(text, place)
        yield place, close
        place = text.find("(", close)


def _child(text: str, start: int, name: str) -> tuple[int, int] | None:
    for place, close in _children(text, start):
        if re.match(rf"\({name}[\s)]", text[place:close]):
            return place, close
    return None


def _number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _layer(name: str, *rows: str) -> str:
    return f"(layer {quoted(name)} {' '.join(f'({row})' for row in rows)})"


def _copper_names(count: int) -> list[str]:
    return ["F.Cu", *(f"In{number}.Cu" for number in range(1, count - 1)), "B.Cu"]


def _new_section(count: int) -> str:
    """A stackup with the layers of a board that has none in its file."""

    def outer(side: str, word: str) -> list[str]:
        return [
            _layer(f"{side}.SilkS", f'type "{word} {SILK}"'),
            _layer(f"{side}.Paste", f'type "{word} {PASTE}"'),
            _layer(f"{side}.Mask", f'type "{word} {MASK}"', f"thickness {MASK_THICKNESS}"),
        ]

    copper = [_layer(name, 'type "copper"', "thickness 0") for name in _copper_names(count)]
    layers = [*outer("F", "Top"), *copper, *reversed(outer("B", "Bottom"))]
    return f'(stackup {" ".join(layers)} (copper_finish "None") (dielectric_constraints no))'


def _dielectric(index: int, item: Dielectric) -> str:
    return _layer(
        f"dielectric {index}",
        f"type {quoted(item.type)}",
        f"thickness {_number(item.thickness)}",
        f"material {quoted(item.material)}",
        f"epsilon_r {_number(item.epsilon_r)}",
        f"loss_tangent {_number(item.loss_tangent)}",
    )


def new_section(old: str, new: Stackup) -> str:
    """The section "stackup" with the new copper and dielectric layers. The other layers and the
    other values of the old section stay."""
    names, found, parts = _copper_names(len(new.copper)), [], []
    for place, close in _children(old, 0):
        part = old[place:close]
        name = re.match(r'\(layer\s+"([^"]*)"', part)
        if name and name[1].startswith("dielectric"):
            continue
        if name and name[1].endswith(".Cu"):
            thickness = f"(thickness {_number(new.copper[len(found) % len(names)])})"
            part = re.sub(r"\(thickness [^()]*\)", thickness, part)
            found.append(name[1])
        if new.finish and part.startswith("(copper_finish"):
            continue
        if new.impedance_control is not None and part.startswith("(dielectric_constraints"):
            continue
        parts.append(part)
        if name and name[1].endswith(".Cu") and len(found) <= len(new.dielectrics):
            parts.append(_dielectric(len(found), new.dielectrics[len(found) - 1]))
    if found != names:
        raise InputError(
            f"The stackup of the board file has the copper layers {', '.join(found)}, not "
            f"{', '.join(names)}. The user opens the board setup of KiCad and saves the board. "
            "Nothing changed."
        )
    if new.finish:
        parts.append(f"(copper_finish {quoted(new.finish)})")
    if new.impedance_control is not None:
        parts.append(f"(dielectric_constraints {'yes' if new.impedance_control else 'no'})")
    return f"(stackup {' '.join(parts)})"


def change_text(text: str, new: Stackup) -> str:
    """The text of a board with a new stackup and with the thickness of the board."""
    setup = _child(text, 0, "setup")
    general = _child(text, 0, "general")
    if not setup or not general:
        raise InputError("The board file has no setup section. Nothing changed.")
    old = _child(text, setup[0], "stackup")
    section = new_section(text[slice(*old)] if old else _new_section(len(new.copper)), new)
    start, end = old or (setup[0] + len("(setup"),) * 2
    text = f"{text[:start]}{'' if old else ' '}{section}{text[end:]}"
    total = sum(float(value) for value in re.findall(r"\(thickness ([\d.]+)", section))
    thickness = _child(text, general[0], "thickness")
    if not thickness:
        raise InputError("The board file has no thickness. Nothing changed.")
    return f"{text[: thickness[0]]}(thickness {_number(total)}){text[thickness[1] :]}"


def _other_text(text: str) -> str:
    """The text of a board with no stackup and no thickness."""
    for parent, name in (("setup", "stackup"), ("general", "thickness")):
        outer = _child(text, 0, parent)
        if outer and (inner := _child(text, outer[0], name)):
            text = text[: inner[0]].rstrip() + text[inner[1] :]
    return text


def read_stackup(board: Any) -> Stackup:
    """The stackup that KiCad gives. A dielectric layer with parts has the sum of their thickness
    and the values of the first part."""
    from kipy.proto.board.board_pb2 import BoardStackupDielectricType, BoardStackupLayerType

    copper, dielectrics = [], []
    stackup = board.get_stackup()
    for layer in stackup.layers:
        if layer.type == BoardStackupLayerType.BSLT_COPPER and layer.enabled:
            copper.append(layer.thickness / 1e6)
        elif layer.type == BoardStackupLayerType.BSLT_DIELECTRIC:
            first = layer.dielectric.layers[0]
            core = layer.dielectric.type == BoardStackupDielectricType.BSDT_CORE
            dielectrics.append(
                Dielectric(
                    "core" if core else "prepreg",
                    layer.thickness / 1e6,
                    first.epsilon_r,
                    first.loss_tangent,
                    first.material_name,
                )
            )
    return Stackup(
        tuple(copper),
        tuple(dielectrics),
        stackup.finish.proto.type_name,
        stackup.impedance.proto.is_controlled,
    )


def _same(one: Stackup, two: Stackup) -> bool:
    def values(item: Stackup) -> list[float]:
        return [
            *item.copper,
            *(v for d in item.dielectrics for v in (d.thickness, d.epsilon_r, d.loss_tangent)),
        ]

    def words(item: Stackup) -> list[str]:
        return [word for d in item.dielectrics for word in (d.type, d.material)]

    a, b = values(one), values(two)
    return (
        len(a) == len(b)
        and all(math.isclose(x, y, abs_tol=1e-5) for x, y in zip(a, b, strict=True))
        and words(one) == words(two)
        and (not one.finish or one.finish == two.finish)
        and one.impedance_control in (None, two.impedance_control)
    )


def change_stackup(project: Project, new: Stackup, test_only: bool) -> tuple[Stackup, Stackup]:
    """Write a new stackup into the board file, and return the old and the new one.

    Raises:
        InputError: A value is not possible, the board has an older format or a different number of
            copper layers, or a window has the board open.
        KicadError: KiCad does not keep the new values.
    """
    check_stackup(new)
    with open_window(project, "board") as window:
        if window is not None:
            raise InputError(
                f"KiCad has {project.board.name} open. Its API cannot change the stackup, and the "
                "window would write over a change of the file. Nothing changed. The user saves and "
                "closes the board editor, or sets the stackup in the board setup."
            )
    check_lock(project.board)
    check_format([project.board], "board")
    content = project.board.read_bytes()
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        copy = Project(Path(folder).resolve(), project.name)
        with open_board(project, window=False) as opened:
            old = read_stackup(opened.api)
            if len(old.copper) != len(new.copper):
                raise InputError(
                    f"The board has {len(old.copper)} copper layers, not {len(new.copper)}. "
                    "Nothing changed."
                )
            opened.api.save_as(str(copy.board), overwrite=True, include_project=True)
        before = copy.board.read_text(encoding="utf-8")
        copy.board.write_text(change_text(before, new), encoding="utf-8", newline="\n")
        with open_board(copy, window=False) as opened:
            result = read_stackup(opened.api)
            opened.api.save()
        after = copy.board.read_text(encoding="utf-8")
        if not _same(new, result) or _other_text(before) != _other_text(after):
            raise KicadError("KiCad does not keep the new stackup. Nothing changed.")
        if not test_only:
            check_lock(project.board)
            if project.board.read_bytes() != content:
                raise InputError("The board file changed at the same time. Nothing changed.")
            _replace(project.board, after)
    return old, result


def _replace(file: Path, text: str) -> None:
    """Write a file in one step: an error leaves the old one."""
    target = file.resolve()
    draft = target.with_name(f".{target.name}.new")
    try:
        draft.write_text(text, encoding="utf-8", newline="\n")
        draft.chmod(target.stat().st_mode)
        os.replace(draft, target)
    finally:
        draft.unlink(missing_ok=True)
