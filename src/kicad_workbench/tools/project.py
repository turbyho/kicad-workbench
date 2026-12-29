"""The tool for a new project."""

import asyncio

from ..server import mcp
from ..utils.new_project import create_project as make_project
from ..utils.tool_errors import error_answer


@mcp.tool()
async def create_project(folder: str, name: str) -> str:
    """Make a new KiCad project: the project file and an empty schematic.

    KiCad makes the files with its default settings, as "New Project" of its project manager. The
    project has no board: create_board makes it, when the schematic is ready.

    The next steps: set_page_format (a new schematic has A4) and set_title_block, then
    place_symbols and connect_pins.

    The tool refuses a folder that has files of KiCad. Other files in the folder stay as they are.

    Args:
        folder: The full path of the project folder. The tool makes the folder when it is not
            there. The folder above it must exist.
        name: The name of the project. All its files get this name.

    Returns:
        The path of the new project.
    """
    try:
        project = await asyncio.to_thread(make_project, folder, name)
    except Exception as error:
        return error_answer(error, "Error making the project")
    return (
        f"# {project.name}\n\n✅ New project, saved: `{project.folder}`\n\n"
        f"- Schematic (empty, A4): `{project.schematic.name}`\n"
        "- Board: none. create_board makes it later."
    )
