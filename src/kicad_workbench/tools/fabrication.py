"""The tool that makes the files for the fabrication and the assembly of a board."""

import asyncio
import re
from pathlib import Path

from ..errors import InputError
from ..server import mcp
from ..utils.counts import count_of
from ..utils.documents import Project, find_project
from ..utils.fabrication import Fabrication, make_files
from ..utils.session import Source, open_board
from ..utils.tool_errors import error_answer


def _output_folder(output: str, project: Project) -> Path:
    """The folder of the files. A relative path starts at the project folder."""
    folder = (project.folder / Path(output).expanduser()).resolve()
    if folder.exists() and not folder.is_dir():
        raise InputError(f"The output is a file, not a folder: {folder}")
    if not folder.parent.is_dir():
        raise InputError(f"The folder of the output does not exist: {folder.parent}")
    return folder


def _export(
    project: str, output: str, variant: str
) -> tuple[Project, Source, Fabrication, list[tuple[str, Path]]]:
    found = find_project(project)
    folder = _output_folder(output, found)
    with open_board(found) as opened:
        source = opened.source
        made = make_files(found, opened, variant)
    # A variant name can have characters that a file name cannot have.
    name = found.name + (f"-{re.sub(r'[^\w.-]+', '_', variant)}" if variant else "")
    folder.mkdir(exist_ok=True)
    written = []
    for file, data in (
        (folder / f"{name}-gerber.zip", made.archive()),
        (folder / f"{name}-positions.csv", made.positions),
    ):
        state = "replaced" if file.exists() else "written"
        file.write_bytes(data)
        written.append((state, file))
    return found, source, made, written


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


@mcp.tool()
async def export_fabrication(
    project: str, output_folder: str = "fabrication", variant: str = ""
) -> str:
    """Make the files to order a board: the Gerber and drill files as one ZIP file, and the
    positions of the components for the assembly as a CSV file.

    KiCad makes the files. The tool uses a copy of the board with a new fill of all zones, and runs
    the DRC on it. The window and the file of the user do not change. When a window has the board
    open, the files also have its changes that are not saved: the line "Source" tells it. Ask the
    user to save the board before an order, so that the project keeps the ordered state.

    Before the export, compare the board with the schematic (update_board_from_schematic with
    test_only): this tool does not do it. For the assembly, export_bom makes the BOM. Give the two
    tools the same variant.

    The ZIP file has one Gerber file for each copper layer, for the solder mask, the solder paste
    and the silkscreen of the two sides, and for the outline, the job file (.gbrjob), and the drill
    files (Excellon, mm, the plated and the other holes in two files). The tool does not use the
    plot settings that the board keeps: these can leave out the outline or the solder mask with no
    message. A layer with text for the manufacturer (for example User.Comments) is not in the ZIP
    file: tell the user when the board has such notes.

    The zero point of all files is the drill and place origin of the board. The CSV file has the
    columns of KiCad (Ref, Val, Package, PosX, PosY, Rot, Side) in mm, seen from the top also for
    the bottom side. It leaves out the components with DNP and those with "exclude from position
    files". Some manufacturers want other names for the columns, or an other rotation for some
    parts: tell the user to look at the picture of the assembly in the order.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        output_folder: The folder for the files. The tool makes the last folder of the path, and it
            replaces its two files of an earlier export. A relative path starts at the project
            folder.
        variant: The name of a variant of the board. Empty: the default variant.

    Returns:
        The state of the board (the DRC errors and the missing connections), the paths of the
        files, the list of the files in the ZIP file, and the number of the placed components.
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
                "\n".join(f"- File {state}: `{file}`" for state, file in written),
                f"Placed components: {placed}. Zero point: ({x:g}, {y:g}) mm.",
                "\n".join([f"The ZIP file has {len(made.files)} files:", "", *names]),
            ]
        )
    except Exception as error:
        return error_answer(error, "Error making the fabrication files")
