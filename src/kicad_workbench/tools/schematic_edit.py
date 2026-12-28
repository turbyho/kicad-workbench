"""The tools that change a schematic."""

import asyncio

from ..errors import InputError
from ..server import mcp
from ..utils.component_fields import FieldWrite, set_fields
from ..utils.counts import count_of
from ..utils.documents import Project, find_project
from ..utils.schematic_edit import edit_schematic, save_files
from ..utils.session import Source
from ..utils.tables import table
from ..utils.tool_errors import error_answer


def _write(
    project: str, changes: dict[str, dict[str, str]]
) -> tuple[Project, Source, list[FieldWrite], bool]:
    found = find_project(project)
    with edit_schematic(found) as opened:
        writes = set_fields(opened.api, changes)
        changed = any(write.before != write.after for write in writes)
        saved = changed and save_files(found, opened)
        return found, opened.source, writes, saved


def _state(project: Project, source: Source, count: int, saved: bool) -> str:
    """What the tool did, and what the user must do."""
    if not count:
        return "No change: each field already has its text."
    if saved:
        return f"✅ {count_of(count, 'field')} changed and saved: `{project.schematic}`"
    text = (
        f"✅ {count_of(count, 'field')} changed in the open window of KiCad, as one step of "
        "Ctrl+Z. The change is not saved: tell the user to save the schematic."
    )
    if source.variant:
        text += (
            f"\n\n⚠️ The window shows the variant {source.variant!r}. The tool changed the fields "
            "of the default variant: a variant with an own text for a field keeps it."
        )
    return text


@mcp.tool()
async def set_component_fields(project: str, changes: dict[str, dict[str, str]]) -> str:
    """Write the fields of components in a schematic: Value, Footprint, MPN and all others.

    The user can keep the window of the schematic open. When its API is on, the change goes into
    that window as one step of Ctrl+Z, and the user saves it. With no window, the tool saves the
    files. The tool checks all changes before the first write: an error changes nothing.

    The tool writes each field into all units of a component. A field that the component does not
    have becomes a new hidden field. An empty text makes a field empty and does not remove it.
    The board gets the change only with "Update PCB from Schematic".

    The tool refuses these changes:

    - A schematic in the format of KiCad 10 or older: a save converts it. Ask the user if the
      project moves to KiCad 11 (convert_project).
    - The reference, a component that is not annotated ("R?"), a duplicate reference.
    - A name that is different from a field only in upper case and lower case ("mpn" for "MPN").
    - One of two components that are one symbol, because the design uses their sheet file two
      times: give the same change for the two.
    - A text with a reference to a field of an other symbol ("${R1:VALUE}").

    Change the fields only as the user asked or confirmed. For the messages of project_check of
    datasheet-lens, write the fields that it names after the user confirmed them.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        changes: The fields and their new texts for each reference, for example
            {"U3": {"MPN": "TLV75533PDBVR", "MPN_Confirmed": "TLV75533PDBVR"}}.

    Returns:
        The state of the change (saved, or in the window), and a table with each field before and
        after the change.
    """
    try:
        if not changes or not all(changes.values()):
            raise InputError("Give one or more fields for each reference in changes.")
        found, source, writes, saved = await asyncio.to_thread(_write, project, changes)
        rows = []
        for write in writes:
            before = "(new field)" if write.before is None else write.before
            after = "(no change)" if write.before == write.after else write.after
            rows.append([write.reference, write.name, before, after])
        count = sum(write.before != write.after for write in writes)
        titles = ["Reference", "Field", "Before", "After"]
        return f"# {found.name}\n\n{_state(found, source, count, saved)}\n\n{table(titles, rows)}"
    except Exception as error:
        return error_answer(error, "Error changing the schematic")
