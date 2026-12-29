"""The tools that make files for other persons and programs: the STEP file and the PDF file."""

import asyncio

from ..errors import InputError
from ..server import mcp
from ..utils.board_reader import number
from ..utils.counts import count_of
from ..utils.documents import find_board, find_project
from ..utils.exports import StepFile, make_pdf, make_step, shown_names
from ..utils.output_files import file_stem, output_folder, write_files
from ..utils.session import open_board, open_schematic
from ..utils.tool_errors import error_answer

SHOWN_MODELS = 30


def _title(name: str, variant: str) -> str:
    return f"# {name}: {f'variant {variant!r}' if variant else 'default variant'}"


def _place(made: StepFile) -> str:
    """The zero point, and the place of the board in the file."""
    x, y = made.origin
    text = f"Zero point: ({number(x)}, {number(y)}) mm on the board of KiCad."
    if box := made.outline:
        left, low = box.left - x, y - box.top - box.height
        text += (
            f" In the file, the board is at x {number(left)} to {number(left + box.width)}, "
            f"y {number(low)} to {number(low + box.height)} mm (Y upwards)."
        )
    return f"{text} Z = 0 is the bottom face of the board, and the front side is at the top."


def _components(made: StepFile) -> list[str]:
    parts = [f"{count_of(made.components, 'component')} with the 3D model."]
    if made.missing:
        rows = [
            f"- `{model}`: {shown_names(references)}"
            for model, references in sorted(made.missing.items())
        ]
        if len(rows) > SHOWN_MODELS:
            rows[SHOWN_MODELS:] = [f"- … ({len(rows)} models in all)"]
        total = len({name for references in made.missing.values() for name in references})
        parts[0] = (
            f"⚠️ The file is not complete: {count_of(total, 'component')} "
            f"{'has' if total == 1 else 'have'} no body or only a part of it, because KiCad does "
            "not find the file of a 3D model. Tell the user before the design of an enclosure. "
            f"{parts[0]}"
        )
        parts.append("\n".join(["The models that can be missing:", "", *rows]))
        parts.append(
            "The 3D models of KiCad can be a separate package. Their folder is in Preferences, "
            "Configure Paths. When the library has no model of a component, set_component_model "
            "gives it a STEP file from an other source."
        )
    if made.no_model:
        parts.append(
            f"The footprint has no 3D model, thus these are not in the file: "
            f"{shown_names(made.no_model)}."
        )
    if made.dnp:
        parts.append(f"Not in the file because of DNP: {shown_names(made.dnp)}.")
    return parts


def _step(
    project: str, folder: str, variant: str, origin: list[float] | None, include_dnp: bool
) -> str:
    if origin is not None and len(origin) != 2:
        raise InputError("The origin is [x, y] in mm on the board.")
    found = find_board(project)
    target, stem = output_folder(folder, found), file_stem(found, variant)
    with open_board(found) as opened:
        source = opened.source.text()
        made = make_step(opened.api, stem, variant, tuple(origin) if origin else None, include_dnp)
    files = write_files(target, {f"{stem}.step": made.data})
    return "\n\n".join(
        [_title(found.name, variant), source, files, _place(made), *_components(made)]
    )


@mcp.tool()
async def export_step(
    project: str,
    output_folder: str = "export",
    variant: str = "",
    origin: list[float] | None = None,
    include_dnp: bool = False,
) -> str:
    """Make a STEP file of a board with its components, for the design of an enclosure in a CAD
    program.

    KiCad makes the file, and the board does not change. When a window has the board open, the file
    also has its changes that are not saved: the line "Source" tells it. The file has the body of the
    board with its holes and cutouts, and the 3D models of the components. It has no copper and no
    silkscreen.

    KiCad gives no message when it does not find a 3D model: the component is then not in the file.
    The tool compares the file with the board and lists these components. Read this list: a
    connector or a module that is not there makes a wrong enclosure. The size of a body comes from
    the 3D model, not from the datasheet.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        output_folder: The folder for the file. The tool makes the last folder of the path, and it
            replaces its file of an earlier export. A relative path starts at the project folder.
        variant: The name of a variant of the board. Empty: the default variant.
        origin: The zero point of the file as a place [x, y] on the board, in mm from the top left
            corner of the page, Y downwards. Empty: the lower left corner of the board, thus all
            places on the board are positive in the CAD program.
        include_dnp: True: the file also has the components with DNP.

    Returns:
        The path of the file, the place of the board in it, the number of the components, and the
        components that are not in the file with the reason.
    """
    try:
        return await asyncio.to_thread(_step, project, output_folder, variant, origin, include_dnp)
    except Exception as error:
        return error_answer(error, "Error making the STEP file")


def _pdf(project: str, folder: str, variant: str, black_and_white: bool) -> str:
    found = find_project(project)
    target, stem = output_folder(folder, found), file_stem(found, variant)
    with open_schematic(found) as opened:
        source = opened.source.text()
        data, pages = make_pdf(opened.api, variant, black_and_white)
    files = write_files(target, {f"{stem}-schematic.pdf": data})
    return "\n\n".join(
        [
            _title(found.name, variant),
            source,
            files,
            f"The file has {count_of(pages, 'page')}.",
        ]
    )


@mcp.tool()
async def export_schematic_pdf(
    project: str,
    output_folder: str = "export",
    variant: str = "",
    black_and_white: bool = False,
) -> str:
    """Make a PDF file of the full schematic, to give it to an other person.

    KiCad makes the file, and the schematic does not change. When a window has the schematic open,
    the file also has its changes that are not saved: the line "Source" tells it. The file has one
    page for each sheet, in the size of the sheet, with the frame and the title block. A click on a
    sheet or a component opens its page or its fields, when the PDF program can do it.

    Before you give the file away, look at the title block (view_schematic) and run the ERC
    (run_erc): this tool does not examine them.

    Args:
        project: The path of the schematic, the project file (.kicad_pro) or the project folder.
        output_folder: The folder for the file. The tool makes the last folder of the path, and it
            replaces its file of an earlier export. A relative path starts at the project folder.
        variant: The name of a variant of the schematic. Empty: the default variant.
        black_and_white: True: no colors, for a printer.

    Returns:
        The path of the file and the number of its pages.
    """
    try:
        return await asyncio.to_thread(_pdf, project, output_folder, variant, black_and_white)
    except Exception as error:
        return error_answer(error, "Error making the PDF file")
