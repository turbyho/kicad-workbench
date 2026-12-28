"""The tools that change a schematic."""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from ..errors import InputError
from ..server import mcp
from ..utils.component_attributes import AttributeWrite, set_attributes
from ..utils.component_fields import FieldWrite, set_fields
from ..utils.counts import count_of
from ..utils.documents import Project, find_project
from ..utils.schematic_edit import edit_schematic, save_files
from ..utils.session import Source
from ..utils.tables import table
from ..utils.tool_errors import error_answer
from ..utils.variants import add_variant as add

Write = FieldWrite | AttributeWrite
Attribute = Literal[
    "dnp",
    "exclude_from_bom",
    "exclude_from_board",
    "exclude_from_position_files",
    "exclude_from_simulation",
]


@dataclass(frozen=True)
class Result:
    """The writes of a tool, and where they are now: in the files or in a window."""

    project: Project
    source: Source
    writes: list[Write]
    saved: bool


def _write(
    project: str,
    changes: dict[str, dict[str, Any]],
    change: Callable[..., list[Write]],
    variant: str,
) -> Result:
    if not changes or not all(changes.values()):
        raise InputError("Give one or more values for each reference in changes.")
    found = find_project(project)
    with edit_schematic(found) as opened:
        writes = change(opened.api, changes, variant)
        changed = any(write.before != write.after for write in writes)
        saved = changed and save_files(found, opened)
        return Result(found, opened.source, writes, saved)


def _state(result: Result, noun: str, variant: str) -> str:
    """What the tool did, and what the user must do."""
    count = sum(write.before != write.after for write in result.writes)
    place = f" of the variant {variant!r}" if variant else ""
    if not count:
        text = f"No change: each {noun}{place} already has its value."
    elif result.saved:
        text = f"✅ {count_of(count, noun)}{place} changed and saved: `{result.project.schematic}`"
    else:
        text = (
            f"✅ {count_of(count, noun)}{place} changed in the open window of KiCad, as one step "
            "of Ctrl+Z. The change is not saved: tell the user to save the schematic."
        )
        if result.source.variant != variant:
            shown = (
                f"variant {result.source.variant!r}" if result.source.variant else "default variant"
            )
            text += (
                f"\n\n⚠️ The window shows the {shown}. The tool changed the "
                f"{f'variant {variant!r}' if variant else 'default variant'}."
            )
    kept = defaultdict(list)
    for write in result.writes:
        for name in write.other_variants:
            kept[name].append(f"{write.reference} {write.name}")
    for name, items in sorted(kept.items()):
        more = f" and {len(items) - 10} more" if len(items) > 10 else ""
        text += (
            f"\n\n⚠️ The variant {name!r} keeps its own, different value: "
            f"{', '.join(items[:10])}{more}."
        )
    return text


def _answer(result: Result, noun: str, variant: str, texts: Callable[[Write], list[str]]) -> str:
    rows = [
        [w.reference, w.name, texts(w)[0], "(no change)" if w.before == w.after else texts(w)[1]]
        for w in result.writes
    ]
    titles = ["Reference", noun.capitalize(), "Before", "After"]
    return f"# {result.project.name}\n\n{_state(result, noun, variant)}\n\n{table(titles, rows)}"


def _field_texts(write: FieldWrite) -> list[str]:
    return ["(new field)" if write.before is None else write.before, write.after]


def _attribute_texts(write: AttributeWrite) -> list[str]:
    before = "(different in the units)" if write.before is None else _yes_no(write.before)
    return [before, _yes_no(write.after)]


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


@mcp.tool()
async def set_symbol_fields(
    project: str, changes: dict[str, dict[str, str]], variant: str = ""
) -> str:
    """Write the fields of components in a schematic: Value, Footprint, MPN and all others.

    The user can keep the window of the schematic open. When its API is on, the change goes into
    that window as one step of Ctrl+Z, and the user saves it. With no window, the tool saves the
    files. The tool checks all changes before the first write: an error changes nothing.

    The tool writes each field into all units of a component. A field that the component does not
    have becomes a new hidden field. An empty text makes a field empty and does not remove it.
    The board gets the change only with "Update PCB from Schematic".

    With a variant, the tool writes the text that the variant has in place of the text of the
    default variant. To remove the own text of a variant, write the text of the default variant.
    A change of the default variant does not change the own texts of the variants, and the answer
    names these variants.

    The tool refuses these changes:

    - A schematic in the format of KiCad 10 or older: a save converts it. Ask the user if the
      project moves to KiCad 11 (convert_project).
    - The reference, a component that is not annotated ("R?"), a duplicate reference.
    - A name that is different from a field only in upper case and lower case ("mpn" for "MPN").
    - One of two components that are one symbol, because the design uses their sheet file two
      times: give the same change for the two, or use a variant.
    - A variant that the design does not have, and a field in a variant that the component does
      not have: first write the field with no variant.
    - A field in a variant that uses an other symbol for the component.
    - A text with a reference to a field of an other symbol ("${R1:VALUE}").

    Change the fields only as the user asked or confirmed. For the messages of project_check of
    datasheet-lens, write the fields that it names after the user confirmed them.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        changes: The fields and their new texts for each reference, for example
            {"U3": {"MPN": "TLV75533PDBVR", "MPN_Confirmed": "TLV75533PDBVR"}}.
        variant: The name of a variant of the design. Empty: the default variant.

    Returns:
        The state of the change (saved, or in the window), and a table with each field before and
        after the change.
    """
    try:
        result = await asyncio.to_thread(_write, project, changes, set_fields, variant)
        return _answer(result, "field", variant, _field_texts)
    except Exception as error:
        return error_answer(error, "Error changing the schematic")


@mcp.tool()
async def set_symbol_attributes(
    project: str, changes: dict[str, dict[Attribute, bool]], variant: str = ""
) -> str:
    """Write the attributes of components in a schematic, for example "Do not populate" (DNP).

    The user can keep the window of the schematic open. When its API is on, the change goes into
    that window as one step of Ctrl+Z, and the user saves it. With no window, the tool saves the
    files. The tool checks all changes before the first write: an error changes nothing.

    The tool writes each attribute into all units of a component. KiCad keeps the attributes
    apart: a component with dnp stays in the BOM until exclude_from_bom is also true. The board
    gets the change only with "Update PCB from Schematic".

    A variant with an own record for a component has its own value for all five attributes. A
    change of the default variant does not change it, and the answer names these variants. The
    BOM of KiCad shows exclude_from_board only for the default variant.

    The tool refuses a schematic in the format of KiCad 10 or older (ask the user if the project
    moves to KiCad 11: convert_project), a component that is not annotated ("R?"), a duplicate
    reference, and a variant that the design does not have. When the design uses a sheet file two
    times, two components are one symbol: give the same change for the two, or use a variant.

    Change the attributes only as the user asked or confirmed.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        changes: The attributes and their new values for each reference, for example
            {"R5": {"dnp": true, "exclude_from_bom": true}}.
        variant: The name of a variant of the design. Empty: the default variant.

    Returns:
        The state of the change (saved, or in the window), and a table with each attribute before
        and after the change.
    """
    try:
        result = await asyncio.to_thread(_write, project, changes, set_attributes, variant)
        return _answer(result, "attribute", variant, _attribute_texts)
    except Exception as error:
        return error_answer(error, "Error changing the schematic")


def _add_variant(project: str, name: str, description: str) -> tuple[Project, dict[str, str], bool]:
    found = find_project(project)
    with edit_schematic(found) as opened:
        variants = add(opened.api, name, description)
        return found, variants, save_files(found, opened)


@mcp.tool()
async def add_variant(project: str, name: str, description: str = "") -> str:
    """Add a variant to a design, for example "Lite" for a product with fewer components.

    The new variant is equal to the default variant. Then write its differences with
    set_symbol_attributes (for example dnp) and set_symbol_fields (for example MPN), with the name
    of the variant.

    The user can keep the window of the schematic open. When its API is on, the change goes into
    that window as one step of Ctrl+Z, and the user saves it. The window shows the same variant as
    before. With no window, the tool saves the schematic. The variant is in the project file. KiCad
    can also remove old data from the schematic files at the first save after a conversion.

    The tool refuses a name that a variant of the design has (the case of the letters makes no
    different name), and a schematic in the format of KiCad 10 or older (ask the user if the
    project moves to KiCad 11: convert_project). The board has its own list of variants: this tool
    does not change it.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        name: The name of the new variant.
        description: A short text about the variant for the user. It can be empty.

    Returns:
        The state of the change (saved, or in the window), and all variants of the design.
    """
    try:
        found, variants, saved = await asyncio.to_thread(_add_variant, project, name, description)
        if saved:
            state = f"added and saved: `{found.folder / found.name}.kicad_pro`"
        else:
            state = (
                "added in the open window of KiCad, as one step of Ctrl+Z. The change is not "
                "saved: tell the user to save the schematic."
            )
        rows = [[variant, text] for variant, text in variants.items()]
        return (
            f"# {found.name}\n\n✅ Variant {name!r} {state}\n\n"
            f"{table(['Variant', 'Description'], rows)}"
        )
    except Exception as error:
        return error_answer(error, "Error changing the schematic")
