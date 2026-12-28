"""The tool that exports the bill of materials (BOM) of a schematic."""

import asyncio
from pathlib import Path

from ..errors import InputError
from ..server import mcp
from ..utils.bom import Bom, empty_fields
from ..utils.bom import export_bom as export
from ..utils.documents import Project, find_project
from ..utils.session import Source, open_schematic
from ..utils.tables import page
from ..utils.tool_errors import error_answer

DEFAULT_FIELDS = ("Reference", "Value", "Footprint", "Datasheet", "QUANTITY", "DNP", "*")
CONFLICT_LIMIT = 20


def _output_file(output: str, project: Project) -> Path:
    """The path of the CSV file. A relative path starts at the project folder."""
    file = (project.folder / Path(output).expanduser()).resolve()
    if file.suffix.lower() != ".csv":
        raise InputError(f"The output must be a .csv file: {file}")
    if not file.parent.is_dir():
        raise InputError(f"The folder of the output does not exist: {file.parent}")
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
    file.write_bytes(bom.data)
    return found.name, source, bom, f"The CSV file is {state}: `{file}`"


@mcp.tool()
async def export_bom(
    project: str,
    output_path: str = "",
    fields: list[str] | None = None,
    group_by: list[str] | None = None,
    exclude_dnp: bool = False,
    variant: str = "",
    start: int = 1,
) -> str:
    """Give the bill of materials (BOM) of a full schematic, and write it as a CSV file.

    KiCad 11 makes the BOM (the source of the data: see get_schematic_info). It changes no file
    of KiCad. Without group_by, each reference is one row, and the units of one component are
    one row. Power symbols and the components that are excluded from the BOM are not in it.

    For project_check of datasheet-lens, give output_path and no group_by, and keep the default
    fields. Then give the path of the CSV file to project_check (argument bom). When the design
    has variants, make one file for each variant, and give project_check all files, the default
    variant first.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        output_path: The CSV file to write. The tool replaces an existing file. A relative path
            starts at the project folder. Empty: the tool writes no file.
        fields: The fields in their order. "*" adds all other fields. KiCad makes the fields
            QUANTITY, ITEM_NUMBER, DNP, EXCLUDE_FROM_BOM, EXCLUDE_FROM_BOARD and
            EXCLUDE_FROM_SIM. Default: Reference, Value, Footprint, Datasheet, QUANTITY, DNP
            and "*".
        group_by: The fields whose equal values put components into one row, for example
            ["Value", "Footprint"]. Each one must be in fields by its name. Then a cell of an
            other field has all different values, with commas between them.
        exclude_dnp: True to leave out the components with DNP.
        variant: The name of a variant. Empty: the default variant, also when the window shows
            an other variant.
        start: The first row of the answer. One answer has up to 200 rows. The CSV file always
            has all rows.

    Returns:
        The path of the CSV file, the warnings (the units of one component have different
        fields; a field has no value) and the table of the BOM.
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
        if bom.rows:
            lines.append(page(bom.header, bom.rows, len(bom.rows), "row", start))
        else:
            lines.append("The BOM has no rows.")
        return "\n\n".join(lines)
    except Exception as error:
        return error_answer(error, "Error exporting the BOM")
