"""The tool for the 3D model of a component."""

import asyncio
from typing import Any

from mcp.server.fastmcp import Image

from ..errors import InputError
from ..server import mcp
from ..utils.board_edit import commit, edit_board, find_footprints, save_board
from ..utils.board_reader import number
from ..utils.component_models import (
    Body,
    Fit,
    Found,
    Placing,
    check_fit,
    draw_component,
    find_place,
    model_path,
    set_model,
)
from ..utils.counts import count_of
from ..utils.documents import Project, find_board
from ..utils.session import copy_of
from ..utils.tool_errors import error_answer


def _vector(values: list[float] | None, name: str) -> tuple[float, float, float]:
    if values is None:
        return 0, 0, 0
    if len(values) != 3:
        raise InputError(f"{name} must have three numbers: [x, y, z].")
    return values[0], values[1], values[2]


def _items(board: Any, references: list[str]) -> list[Any]:
    """The footprints of kicad-python with these references. All must be the same footprint."""
    if not references:
        raise InputError('Give one reference or more, for example ["J1"].')
    found = find_footprints(board, references)
    if len(names := {item.name for item in found.values()}) > 1:
        raise InputError(
            f"The components have different footprints: {', '.join(sorted(names))}. Give the model "
            "for the components of one footprint."
        )
    ids = {item.id for item in found.values()}
    return [item for item in board.get_footprints() if item.id.value in ids]


def _change(items: list[Any], board: Any, path: str, placing: Placing) -> None:
    for item in items:
        set_model(item, path, placing)
    with commit(board, "Set the 3D model"):
        board.update_items(items)


def _set(
    project: str,
    references: list[str],
    model: str,
    offset: list[float] | None,
    rotation: list[float] | None,
) -> list[Image | str]:
    found = find_board(project)
    path = model_path(found, model)
    given = None
    if offset is not None or rotation is not None:
        given = Placing(_vector(offset, "offset"), _vector(rotation, "rotation"))
    with edit_board(found) as opened:
        items = _items(opened.api, references)
        # The copy is in an other folder, thus it needs the full path of the file.
        full = path.replace("${KIPRJMOD}", str(found.folder.resolve()))
        first = items[0].reference_field.text.value
        with copy_of(found, opened) as copy:

            def current() -> Any:
                return _items(copy, [first])[0]

            def place(placing: Placing) -> None:
                _change([current()], copy, full, placing)

            result = None
            if given is None:
                result = find_place(copy, current(), place)
                given = result.placing
            place(given)
            fit, body = check_fit(copy, current())
            pictures = draw_component(copy, current(), body)
        _change(items, opened.api, path, given)
        saved = save_board(found, opened)
    text = _answer(found, references, path, given, fit, body, result, saved)
    return [*(Image(data=png, format="png") for png in pictures), text]


def _answer(
    project: Project,
    references: list[str],
    path: str,
    placing: Placing,
    fit: Fit,
    body: Body,
    found: Found | None,
    saved: bool,
) -> str:
    names = ", ".join(references)
    if saved:
        state = f"The 3D model of {names} is set and saved: `{project.board}`"
    else:
        state = (
            f"The 3D model of {names} is set in the open window of KiCad, as one step of Ctrl+Z. "
            "The change is not saved: tell the user to save the board."
        )
    left, back, right, front = body.box
    lines = [
        f"- Model: `{path}`",
        f"- Offset: {_numbers(placing.offset)} mm, rotation: {_numbers(placing.rotation)}°",
        f"- Size: {number(right - left)} x {number(front - back)} mm, "
        f"{number(body.top)} mm above the board",
        f"- Legs in a hole: {fit.legs_in_holes} of {fit.legs}",
        f"- Pads with a contact: {fit.pads_with_contact} of {fit.pads}",
        f"- Mean distance from the centers of the {'holes' if fit.legs_in_holes else 'pads'}: "
        f"{fit.miss:.2f} mm",
    ]
    notes = []
    if not fit.legs and not fit.pads:
        notes.append(
            "⚠️ Nothing to compare: the model has no leg below the face of the board, and the "
            "footprint has no pads. Look at the pictures: the model can stand on its side."
        )
    elif not fit.good:
        notes.append(
            "⚠️ The model does not agree with all pads and holes. Look at the pictures: the model "
            "can be a different part or a different package, or it needs an other offset or "
            "rotation."
        )
    if fit.compared < 2 and (fit.legs or fit.pads):
        notes.append(
            "⚠️ The underside of the model is flat, or the model does not touch the pads: the "
            "comparison does not show if the place is correct. Look at the pictures, and give the "
            "offset and the rotation when the place is not correct."
        )
    if found and found.others:
        notes.append(
            f"⚠️ The model also agrees with the pads after {count_of(found.others, 'other turn')}. Find "
            "pin 1 or the polarity mark in the picture, and compare it with the footprint."
        )
    return "\n\n".join([state, "\n".join(lines), *notes])


def _numbers(values: tuple[float, float, float]) -> str:
    return ", ".join(number(value) for value in values)


@mcp.tool()
async def set_component_model(
    project: str,
    references: list[str],
    model: str,
    offset: list[float] | None = None,
    rotation: list[float] | None = None,
) -> str | list[Image | str]:
    """Give components of the board a 3D model from a STEP file. It replaces their 3D models.

    Use it for a component that export_step reports as missing, or whose model is a different
    part. The model must be in the project folder: copy it there first, and look at its license.
    Then the project has the model on each computer.

    With no offset and no rotation, the tool finds the place: it turns the model by 90 degrees and
    puts its legs into the holes and its contacts on the pads. Many models from a different
    library have an other zero point than the footprint of KiCad. A model with a flat underside
    (for example a module) stays at its own zero point: the tool cannot find its place.

    The answer has two pictures of the first component (from above and at an angle), and the
    comparison of the model with the pads and the holes, measured on the mesh that KiCad makes.
    The comparison does not find a wrong pin 1 of a symmetrical part, and it does not tell if the
    model is the correct part: compare the size with the datasheet.

    The change is for these components on the board, not for the footprint in the library: an
    update of the footprint from its library brings the old model back.

    Args:
        project: The project folder, or a file of the project.
        references: The components, for example ["J1"]. All must have the same footprint.
        model: The STEP file (.step, .stp, .stpz): a path in the project folder, or a path with a
            variable of KiCad, for example "${KICAD11_3DMODEL_DIR}/Crystal.3dshapes/name.step".
        offset: The offset [x, y, z] in mm, as in the footprint properties of KiCad: Y upwards,
            relative to the footprint with no rotation. Default: the tool finds it.
        rotation: The rotation [x, y, z] in degrees. Default: the tool finds it.
    """
    try:
        return await asyncio.to_thread(_set, project, references, model, offset, rotation)
    except Exception as error:
        return error_answer(error, "Error setting the 3D model")
