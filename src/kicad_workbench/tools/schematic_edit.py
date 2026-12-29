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
from ..utils.pin_swap import Swap
from ..utils.pin_swap import swap_pins as swap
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


@mcp.tool(output_schema=None)
async def set_symbol_fields(
    project: str, changes: dict[str, dict[str, str]], variant: str = ""
) -> str:
    """Write the fields of components in a schematic: Value, Footprint, MPN and all others.

    A new name makes a new hidden field; an empty text does not remove a field. The board gets the
    change with update_board_from_schematic. Write only what the user asked for or confirmed.

    The symbol keeps its pins. A part with an other pin order needs an other symbol, not only an
    other Footprint: compare get_component with get_library_symbol and the datasheet. To replace a
    symbol, call remove_schematic_items, then place_symbols with the same reference.

    Args:
        project: The project folder, or a file of the project.
        changes: For example {"U3": {"MPN": "TLV75533PDBVR", "MPN_Confirmed":
            "TLV75533PDBVR"}}.
        variant: Change only this variant. Default: the default variant.
    """
    try:
        result = await asyncio.to_thread(_write, project, changes, set_fields, variant)
        return _answer(result, "field", variant, _field_texts)
    except Exception as error:
        return error_answer(error, "Error changing the schematic")


@mcp.tool(output_schema=None)
async def set_symbol_attributes(
    project: str, changes: dict[str, dict[Attribute, bool]], variant: str = ""
) -> str:
    """Write the attributes of components: dnp, exclude_from_bom, exclude_from_board,
    exclude_from_position_files, exclude_from_simulation.

    A component with dnp stays in the BOM until exclude_from_bom is also true. The board gets the
    change with update_board_from_schematic. Write only what the user asked for or confirmed.

    Args:
        project: The project folder, or a file of the project.
        changes: For example {"R5": {"dnp": true, "exclude_from_bom": true}}.
        variant: Change only this variant. Default: the default variant.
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


@mcp.tool(output_schema=None)
async def add_variant(project: str, name: str, description: str = "") -> str:
    """Add a variant to a design, for example "Lite" for a product with fewer components.

    It is equal to the default variant. Then write its differences with set_symbol_attributes and
    set_symbol_fields.

    Args:
        project: The project folder, or a file of the project.
        name: The name of the variant.
        description: A short text for the user.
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


def _swap_pins(project: str, reference: str, pins: tuple[str, str]) -> tuple[Project, Swap, bool]:
    found = find_project(project)
    with edit_schematic(found) as opened:
        done = swap(opened.api, reference, pins)
        return found, done, save_files(found, opened)


@mcp.tool(output_schema=None)
async def swap_pins(project: str, reference: str, pin_1: str, pin_2: str) -> str:
    """Swap the nets of two pins of a component in the schematic, to remove a crossing on the
    board.

    The tool does not know if the pins have the same function (channels of a level shifter, GPIOs
    of an MCU): read the datasheet, and ask the user before the call. For an MCU, the firmware must
    change too. For a level shifter, swap the two sides. Then update_board_from_schematic and
    route_tracks. The same call again swaps back.

    Args:
        project: The project folder, or a file of the project.
        reference: For example "U3".
        pin_1: The number of the pin, not its name.
        pin_2: The number of the other pin.
    """
    try:
        found, done, saved = await asyncio.to_thread(_swap_pins, project, reference, (pin_1, pin_2))
        if saved:
            state = f"changed and saved: `{found.schematic}`"
        else:
            state = (
                "changed in the open window of KiCad, as one step of Ctrl+Z. The change is not "
                "saved: tell the user to save the schematic."
            )
        rows = [
            [f"{pin.reference}.{pin.number}", pin.name, pin.type, before, after]
            for pin, before, after in zip(done.pins, done.nets, done.new_nets, strict=True)
        ]
        return (
            f"# {found.name}\n\n✅ The nets of two pins {state}\n\n"
            f"{table(['Pin', 'Name', 'Type', 'Net before', 'Net now'], rows)}\n\n"
            "The board does not have this change: update_board_from_schematic brings it there."
        )
    except Exception as error:
        return error_answer(error, "Error changing the schematic")
