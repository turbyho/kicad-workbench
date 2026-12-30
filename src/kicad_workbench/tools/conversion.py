"""The tool that converts a project to the format of KiCad 11."""

import asyncio
from collections import Counter

from ..server import mcp
from ..utils import project_conversion
from ..utils.counts import count_of
from ..utils.documents import Project, find_any_project, one_change
from ..utils.project_conversion import Conversion
from ..utils.tool_errors import error_answer

NAMES = {
    ".kicad_sch": "sheet file",
    ".kicad_pcb": "board",
    ".kicad_sym": "symbol library",
    ".kicad_mod": "footprint",
}


def _convert(path: str, shared: list[str]) -> tuple[Project, Conversion]:
    project = find_any_project(path)
    with one_change(project):
        return project, project_conversion.convert_project(project, tuple(shared))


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
    same = ""
    if project.schematic.is_file():
        same = "The components and the nets of the schematic are the same as before. "
    text = (
        f"✅ The project has the format of KiCad 11: {numbers}. {same}KiCad 10 cannot open the "
        f"project now.\n\nThe files from before: `{result.backup}`"
    )
    if counts[".kicad_pcb"]:
        text += (
            "\n\n⚠️ The zones have the fill of the older KiCad: call fill_zones, then run_drc. This tool "
            "did not run the DRC."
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


@mcp.tool(output_schema=None)
async def convert_project(project: str, shared_libraries: list[str] | None = None) -> str:
    """Convert a full project of KiCad 10 or older to KiCad 11. KiCad 10 cannot open it after that.

    Call it only when the user said that the project moves to KiCad 11. Who needs the two versions
    converts a copy of the folder. The user must save and close the project first. The tool checks
    this: when it refuses, ask the user again. A ZIP file in the project folder keeps the old
    files.

    Args:
        project: The project folder, or a file of the project.
        shared_libraries: The names of libraries in a git submodule that move to KiCad 11 too.
            Ask the user: other projects can use them. Default: they keep their format.
    """
    try:
        found, result = await asyncio.to_thread(_convert, project, shared_libraries or [])
        return f"# {found.name}\n\n{_answer(found, result)}"
    except Exception as error:
        return error_answer(error, "Error converting the project")
