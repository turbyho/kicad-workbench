"""The tool that converts a project to the format of KiCad 11."""

import asyncio
from collections import Counter

from ..server import mcp
from ..utils import project_conversion
from ..utils.counts import count_of
from ..utils.documents import Project, find_project
from ..utils.project_conversion import Conversion
from ..utils.tool_errors import error_answer

NAMES = {
    ".kicad_sch": "sheet file",
    ".kicad_pcb": "board",
    ".kicad_sym": "symbol library",
    ".kicad_mod": "footprint",
}


def _convert(path: str) -> tuple[Project, Conversion]:
    project = find_project(path)
    return project, project_conversion.convert_project(project)


def _answer(project: Project, result: Conversion) -> str:
    left = ""
    if result.left:
        rows = "\n".join(f"- {text}" for text in result.left)
        left = f"\n\n⚠️ Libraries of the project tables that the tool did not convert:\n\n{rows}"
    if result.backup is None:
        return f"No change: the project has the format of KiCad 11 already.{left}"
    counts = Counter(file.suffix for file in result.converted)
    numbers = ", ".join(
        count_of(counts[end], name, "symbol libraries" if end == ".kicad_sym" else "")
        for end, name in NAMES.items()
        if counts[end]
    )
    text = (
        f"✅ The project has the format of KiCad 11: {numbers}. The components and the nets of "
        "the schematic are the same as before. KiCad 10 cannot open the project now.\n\n"
        f"The files from before: `{result.backup}`"
    )
    if counts[".kicad_pcb"]:
        text += (
            "\n\n⚠️ Tell the user to open the board in KiCad 11, to fill all zones again (key B) "
            "and to run the DRC. The tool did not run the DRC."
        )
    others = sorted(
        file.stem for file in project.folder.glob("*.kicad_pro") if file.stem != project.name
    )
    if others:
        text += (
            f"\n\n⚠️ The folder has also other projects, which the tool did not convert: "
            f"{', '.join(others)}. They use the same library tables, thus KiCad 10 cannot read "
            "the converted libraries for them."
        )
    return text + left


@mcp.tool()
async def convert_project(project: str) -> str:
    """Convert a project of KiCad 10 or older to the format of KiCad 11.

    KiCad 10 cannot open the project after that. Call this tool only when the user said that the
    project moves to KiCad 11. A user who needs the project in KiCad 10 and 11 makes a copy of the
    project folder first, and converts the copy.

    KiCad converts all sheet files of the schematic, the board, and the symbol and footprint
    libraries of the project tables that are in the project folder. It converts all of them or
    nothing: after an error, the project has its files from before. The tool puts the old files
    into a ZIP file in the project folder. To go back, the user unpacks it into the project folder.

    Before the call, ask the user to save the project and to close it in KiCad (the schematic, the
    board and the project manager). The tool checks this itself, and it refuses an open project
    each time, also when the user said that it is closed. Then ask the user again. Do not go
    around the check. The user can open the project again after the conversion.

    The tool refuses a project with sheet files outside its folder. It does not convert libraries outside the project folder,
    libraries with an old type (.lib, .mod), design blocks, and files that the project does not
    use. KiCad 11 reads the older libraries.

    The tool compares the components and the nets before and after. The board needs a new fill of
    its zones: KiCad 11 puts the pads of holes with no plating on all copper layers, and the DRC
    shows violations with the old fill.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.

    Returns:
        The number of the converted files, the path of the ZIP file with the old files, and the
        next steps for the user.
    """
    try:
        found, result = await asyncio.to_thread(_convert, project)
        return f"# {found.name}\n\n{_answer(found, result)}"
    except Exception as error:
        return error_answer(error, "Error converting the project")
