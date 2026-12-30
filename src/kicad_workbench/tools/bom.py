"""The tool that exports the bill of materials (BOM) of a schematic."""

import asyncio
from pathlib import Path

from ..errors import InputError
from ..server import mcp
from ..utils.bom import Bom, empty_fields
from ..utils.bom import export_bom as export
from ..utils.documents import Project, find_project
from ..utils.output_files import output_folder
from ..utils.session import Source, open_schematic
from ..utils.tables import page, table
from ..utils.tool_errors import error_answer

DEFAULT_FIELDS = ("Reference", "Value", "Footprint", "Datasheet", "QUANTITY", "DNP", "*")
CONFLICT_LIMIT = 20
FILE_ROWS = 10  # The rows in an answer when the file has all of them.


def _output_file(output: str, project: Project) -> Path:
    """The path of the CSV file. A relative path starts at the project folder."""
    file = (project.folder / Path(output).expanduser()).resolve()
    if file.suffix.lower() != ".csv":
        raise InputError(f"The output must be a .csv file: {file}")
    output_folder(str(file.parent), project)
    return file


def _export(
    project: str,
    output_path: str,
    fields: list[str],
    group_by: list[str],
    exclude_dnp: bool,
    variant: str,
) -> tuple[str, Source, Bom, str]:
    found = find_project(project)
    file = _output_file(output_path, found) if output_path else None
    with open_schematic(found) as opened:
        source = opened.source
        bom = export(opened.api, fields, group_by, exclude_dnp, variant)
    if file is None:
        return found.name, source, bom, "No file is written: give output_path for a CSV file."
    state = "replaced" if file.exists() else "written"
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(bom.data)
    return found.name, source, bom, f"The CSV file is {state}: `{file}`"


@mcp.tool(output_schema=None)
async def export_bom(
    project: str,
    output_path: str = "",
    fields: list[str] | None = None,
    group_by: list[str] | None = None,
    exclude_dnp: bool = False,
    variant: str = "",
    start: int = 1,
) -> str:
    """Give the bill of materials (BOM) of a schematic, or write it as a CSV file (output_path).

    For project_check of datasheet-lens: give output_path, no group_by and the default fields, one
    file for each variant.

    Args:
        project: The project folder, or a file of the project.
        output_path: The CSV file; a relative path starts at the project folder. The answer then
            has only the first 10 rows. Default: no file.
        fields: The fields in their order; "*" adds all others. Default: Reference, Value,
            Footprint, Datasheet, QUANTITY, DNP, "*".
        group_by: Fields whose equal values make one row, for example ["Value",
            "Footprint"].
        exclude_dnp: Leave out the components with DNP.
        variant: Default: the default variant.
        start: The first row; one answer has up to 200.
    """
    try:
        columns = list(fields or DEFAULT_FIELDS)
        name, source, bom, written = await asyncio.to_thread(
            _export, project, output_path, columns, group_by or [], exclude_dnp, variant
        )
        lines = [f"# BOM of {name}", source.text(), written]
        if bom.variants:
            lines.append(
                f"This is the {f'variant {variant!r}' if variant else 'default variant'}. "
                f"The variants of the design: {', '.join(bom.variants)}."
            )
        if bom.message:
            lines.append(f"⚠️ KiCad tells about this BOM: {bom.message}")
        if bom.unit_conflicts:
            shown = bom.unit_conflicts[:CONFLICT_LIMIT]
            if len(bom.unit_conflicts) > len(shown):
                shown.append(f"and {len(bom.unit_conflicts) - len(shown)} more")
            lines.append(
                "⚠️ The units of these components have different fields. KiCad joins the values "
                "in one cell, and a joined MPN looks like a part and its alternative. Tell the "
                "user to correct the schematic:\n" + "\n".join(f"- {line}" for line in shown)
            )
        if fields and (empty := empty_fields(bom, columns)):
            lines.append(
                f"⚠️ No row has a value in {', '.join(empty)}. Make sure that the "
                f"{'names are the names' if len(empty) > 1 else 'name is the name'} of a field."
            )
        if output_path and len(bom.rows) > FILE_ROWS:
            lines.append(
                f"{len(bom.rows)} rows. The file has all of them, this answer the first {FILE_ROWS}."
                f"\n\n{table(bom.header, bom.rows[:FILE_ROWS])}"
            )
        elif bom.rows:
            lines.append(page(bom.header, bom.rows, len(bom.rows), "row", start))
        else:
            lines.append("The BOM has no rows.")
        return "\n\n".join(lines)
    except Exception as error:
        return error_answer(error, "Error exporting the BOM")
