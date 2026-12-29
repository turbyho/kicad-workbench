"""The tool that updates a board from its schematic."""

import asyncio
from collections import defaultdict

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import new_violations, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_update import (
    Changes,
    Differences,
    changes_between,
    differences,
    import_netlist,
    netlist_file,
    read_state,
)
from ..utils.counts import count_of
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
    return "\n\n".join(text)


def _update(project: str, test_only: bool, update_footprints: bool, delete_extra: bool) -> str:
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
        result = import_netlist(board, file, update_footprints, delete_extra)
        saved = not test_only and save_board(found, opened)
        check, state = check_board(board), read_state(board)
        ratsnest = ratsnest_text(old_ratsnest, read_ratsnest(board, check))
    made = new_violations(old_check, check, zones=False)  # The update does not fill the zones.
    parts = [
        f"# {found.board.name}",
        _state(found, test_only, saved),
        schematic.source.text(),
        _changes_text(changes_between(old_state, state)),
        "## The board and the schematic",
        _differences_text(differences(file.content, state)),
        f"KiCad gave {count_of(result.errors, 'error')} and {count_of(result.warnings, 'warning')} "
        "for this update.",
        "## The board before and after",
        ratsnest,
        violations_text(old_check, check, made),
    ]
    return "\n\n".join(parts)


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


def _state(project: Project, test_only: bool, saved: bool) -> str:
    if test_only:
        return "The test is complete. The board did not change: this is what the update does."
    if saved:
        return f"The board is updated and saved: `{project.board}`"
    return (
        "The board is updated in the open window of KiCad, as one step of Ctrl+Z. The change is not "
        "saved: tell the user to save the board."
    )


@mcp.tool()
async def update_board_from_schematic(
    project: str,
    test_only: bool = False,
    update_footprints: bool = True,
    delete_extra_footprints: bool = False,
) -> str:
    """Bring the changes of the schematic to the board: "Update PCB from Schematic" of KiCad.

    KiCad adds the footprints of new components, and writes the references, the values, the fields,
    the attributes and the nets. Then this tool compares the board with the schematic. Use it after
    each change of the schematic that the board needs, for example a new value or a swap of pins.

    On a board with work of the user, call it with test_only first, and tell the user what changes.

    The user can keep the windows open. The schematic comes from its window, also with the changes
    that are not saved. When a window has the board open and its API is on, the update goes into
    that window as one step of Ctrl+Z, and the user saves it. With no window, the tool saves the
    board.

    - New footprints are near the top left corner of the page, one next to the other, not on the
      board. Place them with place_footprints.
    - The tracks do not move. After a change of the nets, an old track can touch a pad with an other
      net: the new violations of the DRC show it ("shorting_items"). Repair it with route_tracks.
    - A net with a new name can lose its net class: the class has the name of the net. The answer
      gives these nets.
    - The zones keep their old fill until the user fills them (key B), or until route_tracks makes a
      change. The answer does not count violations with a zone.
    - A footprint with a different name than in the schematic changes to the footprint of the
      schematic, at the same place. A different library with the same footprint is also a different
      name.
    - A variant brings its values and its DNP mark. KiCad does not bring "not on the board" of a
      variant: the footprint stays on the board for all variants.
    - The groups of the schematic do not come to the board.

    The tool refuses a schematic with references that are not complete ("R?") or double, and a board
    in the format of KiCad 10 or older (ask the user if the project moves to KiCad 11:
    convert_project).

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the project
            folder.
        test_only: Make the update only in the memory, and tell what it changes. It needs a board
            with no changes that are not saved.
        update_footprints: Change the footprints that have a different name in the schematic. False:
            they stay, and the answer names them.
        delete_extra_footprints: Remove the footprints that have no component in the schematic. Ask
            the user first: they can be there on purpose.

    Returns:
        The state of the change (saved, in the window, or a test), the changed footprints and nets,
        the differences that stay between the board and the schematic, the ratsnest before and
        after, and the new violations of the DRC.
    """
    try:
        return await asyncio.to_thread(
            _update, project, test_only, update_footprints, delete_extra_footprints
        )
    except Exception as error:
        return error_answer(error, "Error updating the board from the schematic")
