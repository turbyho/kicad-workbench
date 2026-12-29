"""The tool for the stackup of a board."""

import asyncio
from typing import Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from ..server import mcp
from ..utils.board_reader import number
from ..utils.documents import find_board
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


@mcp.tool()
async def change_stackup(
    project: str,
    copper: list[float],
    dielectrics: list[DielectricInput],
    finish: str = "",
    impedance_control: bool | None = None,
    test_only: bool = False,
) -> str:
    """Set the stackup of a board: the thickness of the copper, and the layers between the copper.

    The stackup and the width of a track give its impedance. Take all values from the stackup of
    the manufacturer that makes the board: do not guess them. Then calculate the width and the gap
    of the RF tracks and of the differential pairs again, and set them with change_design_rules.
    The tool calculates no impedance.

    - The tool sets all copper and dielectric layers in one call. The number of the copper layers
      does not change. The silkscreen, the solder mask and its color stay.
    - The thickness of the board becomes the sum of the stackup, with the solder mask.
    - The API of KiCad 11 cannot change a stackup. Thus the tool writes the board file, in the
      documented format. KiCad reads and saves a copy first, and all other data must stay the same.
    - The board must be closed: the tool refuses a board that a window has open.

    The tool refuses a board in the format of KiCad 10 or older.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        copper: The thickness of each copper layer in mm, from the top to the bottom, for example
            [0.035, 0.0152, 0.0152, 0.035].
        dielectrics: The layers between the copper layers, from the top to the bottom, for example
            {"type": "prepreg", "thickness": 0.2104, "epsilon_r": 4.4, "material": "7628"}. The
            default of loss_tangent is 0.02, and of material "FR4". For two sheets of prepreg
            between two copper layers, give the sum of their thickness.
        finish: The copper finish, for example "ENIG" or "HAL lead-free". Empty: no change.
        impedance_control: True for a board that needs a controlled impedance: only then the job
            file of the Gerber export tells the manufacturer the epsilon r and the loss tangent.
            Empty: no change.
        test_only: Examine the change, and do not change the board.

    Returns:
        The state of the change, and the old and the new stackup.
    """

    def change() -> str:
        found = find_board(project)
        new = Stackup(
            tuple(copper),
            tuple(Dielectric(**item) for item in dielectrics),
            finish,
            impedance_control,
        )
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
