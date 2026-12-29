"""The tool that updates a board from its schematic."""

import asyncio
from collections import defaultdict
from functools import partial

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import new_violations, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_update import (
    Changes,
    Differences,
    Reloaded,
    changes_between,
    differences,
    import_netlist,
    load_again,
    netlist_file,
    pins_to_compare,
    read_state,
)
from ..utils.counts import count_of, some_of
from ..utils.documents import Project, find_board, find_project
from ..utils.drc import check_board, load_footprint_libraries
from ..utils.ratsnest import read_ratsnest
from ..utils.schematic_edit import check_lock
from ..utils.session import open_board, open_schematic
from ..utils.tables import ROW_LIMIT, table
from ..utils.tool_errors import error_answer


def _limited(titles: list[str], rows: list[list[str]]) -> str:
    text = table(titles, rows[:ROW_LIMIT])
    if len(rows) > ROW_LIMIT:
        text += f"\n\n⚠️ The table shows {ROW_LIMIT} of {count_of(len(rows), 'row')}."
    return text


def _changes_text(changes: Changes) -> str:
    if not changes:
        return "The update changed no footprint, no value, no field and no net."
    text = []
    if changes.footprints:
        rows = [[reference, "; ".join(lines)] for reference, lines in changes.footprints]
        text.append(f"{count_of(len(rows), 'changed footprint')}.")
        text.append(_limited(["Reference", "Change"], rows))
    if changes.nets:
        rows = [[old, new, ", ".join(pads)] for (old, new), pads in changes.nets.items()]
        text.append(f"{count_of(sum(map(len, changes.nets.values())), 'pad')} with a new net.")
        text.append(_limited(["Net before", "Net after", "Pads"], rows))
    if changes.classes:
        text.append(
            "⚠️ These nets have a new name, and with it a different net class. The assignment of a "
            "class has the name of the net: correct it with change_design_rules (the nets)."
        )
        text.append(
            _limited(
                ["Net before", "Net after", "Class before", "Class after"],
                [list(row) for row in changes.classes],
            )
        )
    if changes.copper:
        text.append(
            f"{count_of(changes.copper, 'item')} of copper (tracks, vias, zones) got a new net."
        )
    return "\n\n".join(text)


def _reloaded_text(done: Reloaded) -> str:
    text = []
    if done.done:
        text.append(f"Loaded again from the library: {some_of(done.done, 30)}.")
    if done.models:
        text.append(
            f"{some_of(done.models, 30)}: the 3D model of the board stays. The library has an other "
            "one: set_component_model can change it."
        )
    if done.locked:
        text.append(f"⚠️ Locked, thus not loaded again: {some_of(done.locked, 30)}.")
    if done.failed:
        text.append(
            f"⚠️ KiCad did not load the footprint again: {some_of(done.failed, 30)}. These footprints "
            "are as before."
        )
    return "\n\n".join(text)


def _differences_text(found: Differences) -> str:
    text = []
    if found.pins:
        text.append(
            f"⚠️ {count_of(len(found.pins), 'pin')} with no pad or with a different net on the board:"
        )
        text.append(_limited(["Pin", "Net of the schematic", "On the board"], found.pins))
    else:
        text.append(f"✅ {count_of(found.checked, 'pin')} compared: each pad has its net.")
    if found.left_out:
        text.append(
            f"⚠️ These pins of the symbols are not in the netlist of KiCad: {', '.join(found.left_out)}. "
            "The footprint has no pad with this number, a pin map gives the pin a different pad, or "
            "the unit is not in the schematic."
        )
    if found.missing:
        parts = ", ".join(
            f"{name} ({part or 'no footprint'})" for name, part in found.missing.items()
        )
        text.append(
            f"⚠️ Not on the board: {parts}. KiCad did not find the footprint, or the symbol has none."
        )
    if found.other_footprint:
        groups = defaultdict(list)
        for name, names in found.other_footprint.items():
            groups[names].append(name)
        rows = [[*names, ", ".join(references)] for names, references in groups.items()]
        text.append("⚠️ The board has a different footprint than the schematic:")
        text.append(_limited(["Schematic", "Board", "References"], rows))
    if found.extra:
        text.append(
            f"⚠️ On the board, but not in the schematic: {', '.join(found.extra)}. They stay on the "
            "board. delete_extra_footprints removes them (not the locked ones): ask the user first."
        )
    if found.double:
        text.append(
            f"⚠️ More than one footprint on the board has the reference {', '.join(found.double)}. "
            'KiCad adds one more footprint at each update when a footprint has the mark "Not in '
            'schematic". Tell the user to remove the mark in the properties of the footprint and in '
            "the library."
        )
    if found.replaced:
        text.append(
            f"⚠️ Two footprints on the board have the reference {', '.join(found.replaced)}: one of an "
            "old symbol, and one of the new symbol that has its reference now. "
            "delete_extra_footprints removes the old one, and each footprint that is not in the "
            "schematic (not the locked ones)."
        )
    if found.no_pin:
        text.append(
            f"Pads with no net, because the symbol has no such pin: {some_of(found.no_pin, 20)}."
        )
    return "\n\n".join(text)


def _pins_text(parts: dict[str, list]) -> str:
    if not parts:
        return ""
    lines = [
        f"- {name}: "
        + some_of([f"{number} = {title or 'no name'} ({net})" for number, title, net in pins], 20)
        for name, pins in parts.items()
    ]
    return "\n".join(
        [
            "⚠️ These components have an other footprint. KiCad compares only the numbers of the pins "
            "and the pads, not their functions. Compare the pins of the symbol with the datasheet "
            "of the new part. If they are different, the component needs an other symbol:",
            "",
            *lines,
        ]
    )


def _update(
    project: str,
    test_only: bool,
    update_footprints: bool,
    delete_extra: bool,
    reload_footprints: list[str],
) -> str:
    if reload_footprints and not update_footprints:
        raise InputError("reload_footprints needs update_footprints. Nothing changed.")
    found = find_board(project)
    find_project(str(found.board))
    if test_only:
        _check_saved(found)
    opening = open_board(found, window=False) if test_only else edit_board(found)
    with (
        open_schematic(found) as schematic,
        netlist_file(schematic.api) as file,
        opening as opened,
    ):
        board = opened.api
        if not opened.source.in_window:
            load_footprint_libraries(opened.kicad)
        old_check, old_state = check_board(board), read_state(board)
        old_ratsnest = read_ratsnest(board, old_check)
        run = partial(import_netlist, board, file, update_footprints, delete_extra)
        reloaded = Reloaded()
        if reload_footprints:
            result, reloaded = load_again(board, file.content, reload_footprints, run)
        else:
            result = run()
        saved = not test_only and save_board(found, opened)
        check, state = check_board(board), read_state(board)
        ratsnest = ratsnest_text(old_ratsnest, read_ratsnest(board, check))
    made = new_violations(old_check, check, zones=False)  # The update does not fill the zones.
    parts = [
        f"# {found.board.name}",
        _state(found, test_only, saved, 3 if reload_footprints else 1),
        schematic.source.text(),
        _reloaded_text(reloaded),
        _changes_text(changes_between(old_state, state)),
        "## The board and the schematic",
        _differences_text(differences(file.content, state)),
        _pins_text(pins_to_compare(file.content, old_state, state)),
        f"KiCad gave {count_of(result.errors, 'error')} and {count_of(result.warnings, 'warning')} "
        "for this update.",
        "## The board before and after",
        ratsnest,
        violations_text(old_check, check, made),
    ]
    return "\n\n".join(part for part in parts if part)


def _check_saved(project: Project) -> None:
    """Refuse a test when the window of the board has more than the file, or can have more."""
    with open_board(project) as opened:
        if not opened.source.in_window:
            check_lock(project.board)
        if opened.source.in_window and opened.source.modified:
            raise InputError(
                "The test uses the file of the board, but the open window has changes that are not "
                "saved. Tell the user to save the board, then try again. Or call the tool with no "
                "test_only: the update is one step of Ctrl+Z in the window."
            )


def _state(project: Project, test_only: bool, saved: bool, steps: int) -> str:
    if test_only:
        return "The test is complete. The board did not change: this is what the update does."
    if saved:
        return f"The board is updated and saved: `{project.board}`"
    return (
        f"The board is updated in the open window of KiCad, as {count_of(steps, 'step')} of Ctrl+Z. "
        "The change is not saved: tell the user to save the board."
    )


@mcp.tool(output_schema=None)
async def update_board_from_schematic(
    project: str,
    test_only: bool = False,
    update_footprints: bool = True,
    delete_extra_footprints: bool = False,
    reload_footprints: list[str] | None = None,
) -> str:
    """Bring the changes of the schematic to the board, as "Update PCB from Schematic" of KiCad,
    and compare the net of each pin with its pad.

    On a board with work of the user, call it with test_only first, and tell the user the changes.
    New footprints are near the top left corner of the page: place them. Old tracks stay, and can
    then touch a pad of an other net: the answer gives these violations. When a new symbol has the
    reference of a removed one, the old footprint stays until delete_extra_footprints.

    Args:
        project: The project folder, or a file of the project.
        test_only: Tell the changes, and do not make them. The board must be saved.
        update_footprints: Change the footprints that have an other name in the schematic.
        delete_extra_footprints: Remove the footprints that are not in the schematic. Ask
            the user first.
        reload_footprints: Library IDs of footprints that changed in their library, for example
            ["own:QFN-16"]. KiCad loads them again; their places, nets and texts stay.
    """
    try:
        return await asyncio.to_thread(
            _update,
            project,
            test_only,
            update_footprints,
            delete_extra_footprints,
            list(reload_footprints or ()),
        )
    except Exception as error:
        return error_answer(error, "Error updating the board from the schematic")
