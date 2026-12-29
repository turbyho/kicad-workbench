"""The tool that makes the files for the fabrication and the assembly of a board."""

import asyncio

from ..server import mcp
from ..utils.counts import count_of
from ..utils.documents import Project, find_project
from ..utils.fabrication import Fabrication, make_files
from ..utils.output_files import file_stem, output_folder, write_files
from ..utils.session import Source, open_board
from ..utils.tool_errors import error_answer


def _export(project: str, output: str, variant: str) -> tuple[Project, Source, Fabrication, str]:
    found = find_project(project)
    folder, name = output_folder(output, found), file_stem(found, variant)
    with open_board(found) as opened:
        source = opened.source
        made = make_files(found, opened, variant)
    files = {f"{name}-gerber.zip": made.archive(), f"{name}-positions.csv": made.positions}
    return found, source, made, write_files(folder, files)


def _state(made: Fabrication) -> str:
    """If the board is ready for the fabrication."""
    problems = []
    if made.unconnected:
        problems.append(count_of(made.unconnected, "missing connection"))
    if made.errors:
        rules = ", ".join(f"{rule}: {count}" for rule, count in made.errors.most_common())
        problems.append(f"{count_of(made.errors.total(), 'DRC error')} ({rules})")
    if problems:
        return (
            f"⚠️ Do not order this board before the user agrees: it has {' and '.join(problems)}. "
            "run_drc gives their places."
        )
    text = "✅ The files are ready. The DRC has no error and no missing connection."
    if made.ignored:
        text += f" The project ignores {count_of(made.ignored, 'check')} of the DRC."
    return text


@mcp.tool(output_schema=None)
async def export_fabrication(
    project: str, output_folder: str = "fabrication", variant: str = ""
) -> str:
    """Make the files to order a board: a ZIP file with the Gerber and drill files, and a CSV file
    with the positions of the components.

    The tool fills the zones and runs the DRC on a copy. First compare the board with the schematic
    (update_board_from_schematic with test_only). export_bom gives the BOM: use the same variant.

    Args:
        project: The project folder, or a file of the project.
        output_folder: A relative path starts at the project folder.
        variant: Default: the default variant.
    """
    try:
        found, source, made, written = await asyncio.to_thread(
            _export, project, output_folder, variant
        )
        placed = ", ".join(f"{made.placed[side]} {side}" for side in ("top", "bottom"))
        x, y = made.origin
        names = [f"- {name}" for name in made.files]
        return "\n\n".join(
            [
                f"# {found.name}: {f'variant {variant!r}' if variant else 'default variant'}",
                source.text(),
                _state(made),
                written,
                f"Placed components: {placed}. Zero point of all files: ({x:g}, {y:g}) mm on "
                "the board. In the files, Y goes upwards.",
                "\n".join([f"The ZIP file has {len(made.files)} files:", "", *names]),
            ]
        )
    except Exception as error:
        return error_answer(error, "Error making the fabrication files")
