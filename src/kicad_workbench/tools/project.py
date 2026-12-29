"""The tool for a new project."""

import asyncio

from ..server import mcp
from ..utils.new_project import create_project as make_project
from ..utils.tool_errors import error_answer


@mcp.tool(output_schema=None)
async def create_project(folder: str, name: str) -> str:
    """Make a new KiCad project with an empty schematic.

    Next: set_page_format (the default is A4), set_title_block, place_symbols, connect_pins.
    create_board makes the board later.

    Args:
        folder: The full path of the project folder. The folder above it must exist.
        name: The name of the project and of its files.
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
