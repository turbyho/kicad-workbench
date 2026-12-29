"""The answer of a tool for an exception."""

import subprocess
import traceback

from ..errors import WorkbenchError

# The errors that the tools expect: a file that cannot be read or written
# (OSError: also a file that is not there), an error of the modules
# (WorkbenchError: an argument, a file or a program that the server or KiCad
# cannot use), and a kicad-cli that does not stop in time. A plain ValueError is
# a defect of the tool.
EXPECTED_ERRORS = (OSError, WorkbenchError, subprocess.TimeoutExpired)

EXTRUDED_BODY = (
    "A footprint of the board has a simple 3D body (an extruded body of KiCad 11). The Python "
    "package of KiCad cannot read it yet, thus the tools cannot read the footprints of this board. "
    "KiCad itself has no problem with it. Tell the user: to use the tools, remove the body in the "
    "footprint properties of KiCad (3D models), or use a STEP file in its place."
)


def error_answer(error: Exception, failure: str) -> str:
    """Return the answer of a tool for an exception.

    Call this function in the except block: the answer of an unexpected error
    has the traceback of the exception that the block handles.

    Args:
        error: The exception.
        failure: The text for an unexpected error, for example "Error parsing
            schematic".

    Returns:
        "❌ <message>" for an expected error, and for a board that kicad-python cannot read. For an other exception (a defect
        of the tool): "❌ <failure>: <message>" and the traceback.
    """
    if isinstance(error, EXPECTED_ERRORS):
        return f"❌ {error}"
    if isinstance(error, NotImplementedError) and "Body3D" in str(error):
        return f"❌ {EXTRUDED_BODY}"
    return f"❌ {failure}: {error}\n\n{traceback.format_exc()}"
