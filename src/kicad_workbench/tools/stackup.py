"""The tool for the stackup of a board."""

import asyncio
from typing import Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from ..server import mcp
from ..utils.board_reader import number
from ..utils.documents import find_board, one_change
from ..utils.stackup import Dielectric, Stackup
from ..utils.stackup import change_stackup as write_stackup
from ..utils.tables import table
from ..utils.tool_errors import error_answer


@with_config(ConfigDict(extra="forbid"))
class DielectricInput(TypedDict, total=False):
    """A dielectric layer. The thickness is in mm."""

    type: Required[Literal["core", "prepreg"]]
    thickness: Required[float]
    epsilon_r: Required[float]
    loss_tangent: float
    material: str


def _rows(stackup: Stackup) -> list[list[str]]:
    rows = []
    for index, copper in enumerate(stackup.copper):
        rows.append([f"copper {index + 1}", number(copper), "", "", ""])
        if index < len(stackup.dielectrics):
            item = stackup.dielectrics[index]
            rows.append(
                [
                    item.type,
                    number(item.thickness),
                    number(item.epsilon_r),
                    number(item.loss_tangent),
                    item.material,
                ]
            )
    return rows


def _settings(stackup: Stackup) -> str:
    control = "yes" if stackup.impedance_control else "no"
    return f"finish: {stackup.finish or 'none'}, controlled impedance: {control}"


@mcp.tool(output_schema=None)
async def change_stackup(
    project: str,
    copper: list[float],
    dielectrics: list[DielectricInput],
    finish: str = "",
    impedance_control: bool | None = None,
    test_only: bool = False,
) -> str:
    """Set the stackup of a board: the thickness of the copper, and the dielectric layers.

    Take all values from the stackup of the manufacturer. Then calculate the width of RF tracks and
    the gap of differential pairs again (the tool does not), and set them with change_design_rules.
    The board must be closed in KiCad.

    Args:
        project: The project folder, or a file of the project.
        copper: The thickness of each copper layer in mm, from the top.
        dielectrics: From the top, for example {"type": "prepreg", "thickness": 0.2104,
            "epsilon_r": 4.4, "material": "7628"}. Give two sheets of prepreg as their sum.
        finish: For example "ENIG" or "HAL lead-free".
        impedance_control: True writes epsilon r and the loss tangent into the job file for
            the manufacturer.
        test_only: Examine the change, and do not make it.
    """

    def change() -> str:
        found = find_board(project)
        new = Stackup(
            tuple(copper),
            tuple(Dielectric(**item) for item in dielectrics),
            finish,
            impedance_control,
        )
        with one_change(found):
            old, result = write_stackup(found, new, test_only)
        state = (
            "✅ The test is complete. Nothing changed."
            if test_only
            else f"✅ The new stackup is saved: `{found.board}`"
        )
        titles = ["Layer", "Thickness (mm)", "Epsilon r", "Loss tangent", "Material"]
        return "\n\n".join(
            [
                f"# {found.board.name}",
                state,
                f"## Old stackup, {_settings(old)}",
                table(titles, _rows(old)),
                f"## New stackup, {_settings(result)}",
                table(titles, _rows(result)),
            ]
        )

    try:
        return await asyncio.to_thread(change)
    except Exception as error:
        return error_answer(error, "Error changing the stackup")
