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


@mcp.tool(output_schema=None)
async def export_step(
    project: str,
    output_folder: str = "export",
    variant: str = "",
    origin: list[float] | None = None,
    include_dnp: bool = False,
) -> str:
    """Make a STEP file of a board with its components, for the design of an enclosure.

    Read the list of the components that are not in the file: a missing connector makes a wrong
    enclosure (set_component_model gives a model).

    Args:
        project: The project folder, or a file of the project.
        output_folder: A relative path starts at the project folder.
        variant: Default: the default variant.
        origin: The zero point [x, y] on the board of KiCad. Default: the lower left corner
            of the board.
        include_dnp: Also the components with DNP.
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


@mcp.tool(output_schema=None)
async def export_schematic_pdf(
    project: str,
    output_folder: str = "export",
    variant: str = "",
    black_and_white: bool = False,
) -> str:
    """Make a PDF file of the full schematic, one page for each sheet.

    Args:
        project: The project folder, or a file of the project.
        output_folder: A relative path starts at the project folder.
        variant: Default: the default variant.
        black_and_white: For a printer.
    """
    try:
        return await asyncio.to_thread(_pdf, project, output_folder, variant, black_and_white)
    except Exception as error:
        return error_answer(error, "Error making the PDF file")
