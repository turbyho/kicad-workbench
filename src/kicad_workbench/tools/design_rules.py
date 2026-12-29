"""The tools for the design rules: the minimum rules, the net classes and their nets."""

import asyncio
from typing import TypedDict

from pydantic import ConfigDict, with_config

from ..errors import InputError
from ..server import mcp
from ..utils.board_comparison import cut_nets, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.board_reader import number
from ..utils.custom_rules import rules_error, rules_text
from ..utils.design_rules import (
    SIZES,
    DesignRules,
    RulesChange,
    apply_rules,
    read_rules,
    wrong_nets,
)
from ..utils.documents import Project, find_board, is_locked
from ..utils.routing import try_change
from ..utils.session import open_board
from ..utils.tables import table
from ..utils.tool_errors import error_answer

SHOWN_NETS = 12


@with_config(ConfigDict(extra="forbid"))
class MinimumsInput(TypedDict, total=False):
    """The minimum rules of the board in mm. A value that is not there does not change."""

    clearance: float
    track_width: float
    connection_width: float
    via_diameter: float
    via_annular_width: float
    drill: float
    copper_to_hole: float
    copper_to_edge: float
    hole_to_hole: float
    silk_clearance: float
    silk_text_height: float
    silk_line_width: float


@with_config(ConfigDict(extra="forbid"))
class NetClassInput(TypedDict, total=False):
    """The sizes of a net class in mm. A value that is not there does not change."""

    clearance: float
    track_width: float
    via_diameter: float
    via_drill: float
    diff_pair_width: float
    diff_pair_gap: float


def _nets(nets: tuple[str, ...]) -> str:
    text = ", ".join(nets[:SHOWN_NETS])
    return f"{len(nets)}: {text}{', …' if len(nets) > SHOWN_NETS else ''}" if nets else "0"


def _rules_text(rules: DesignRules) -> str:
    minimums = [[name, number(value)] for name, value in rules.minimums.items()]
    classes = [
        [
            item.name,
            *(number(item.sizes[name]) if name in item.sizes else "" for name in SIZES),
            _nets(item.nets),
        ]
        for item in sorted(rules.classes, key=lambda item: item.priority)
    ]
    parts = [
        "## Minimum rules of the board (mm)",
        table(["Rule", "Minimum"], minimums),
        "## Net classes (mm), the first one has priority",
        table(["Class", *SIZES, "Nets"], classes),
    ]
    if rows := [[pattern, name] for pattern, name in (*rules.patterns, *rules.exact)]:
        parts += ["## Assignment of the nets", table(["Net or pattern", "Class"], rows)]
    return "\n\n".join(parts)


@mcp.tool()
async def get_design_rules(project: str) -> str:
    """Give the minimum rules of a board, the net classes with their sizes and nets, and the custom
    rules.

    The tool reads the board through KiCad 11 and changes nothing (the source of the data: see
    get_board_info).

    The minimum rules are the limits of the manufacturer: the DRC gives an error for each smaller
    value. A net class gives the sizes for the nets of one kind: route_tracks uses them when a call
    has no width and no via. An empty size comes from the class Default.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.

    Returns:
        The minimum rules, the net classes with their nets, the patterns that give a net its class,
        and the text of the custom rules (change_custom_rules). A net can also have its class from a
        label in the schematic: the list of the patterns does not have it.
    """

    def read() -> str:
        found = find_board(project)
        with open_board(found) as opened:
            rules, source = read_rules(opened.api), opened.source.text()
            custom, wrong = rules_text(found), rules_error(opened.api)
        parts = [f"# {found.name}", source, _rules_text(rules)]
        if custom:
            parts.append(f"## Custom rules\n\n```\n{custom}\n```")
        if wrong:
            parts.append(f"⚠️ The custom rules have an error, and KiCad uses none of them: {wrong}")
        return "\n\n".join(parts)

    try:
        return await asyncio.to_thread(read)
    except Exception as error:
        return error_answer(error, "Error reading the design rules")


def _check_schematic(project: Project) -> None:
    if is_locked(project.schematic):
        raise InputError(
            f"KiCad has {project.schematic.name} open, but not the board. The rules are in the "
            "project file, and that window writes over it at its next save. Ask the user to open "
            "the board in the same KiCad (with its API on), or to close the schematic. Nothing "
            "changed."
        )


def _change(project: str, change: RulesChange, test_only: bool) -> str:
    found = find_board(project)
    with edit_board(found) as opened:
        if not opened.source.in_window:
            _check_schematic(found)
        trial = try_change(found, opened, lambda board: apply_rules(board, change))
        if test_only:
            state = "✅ The test is complete. Nothing changed."
        else:
            apply_rules(opened.api, change)
            if save_board(found, opened):
                state = f"✅ The rules are saved: `{found.board.with_suffix('.kicad_pro')}`"
            else:
                state = (
                    "✅ The rules are in the open window of KiCad. Ctrl+Z does not take them back. "
                    "The change is not saved: tell the user to save the board."
                )
        rules = read_rules(opened.api)
    parts = [f"# {found.name}", state]
    if not test_only and (wrong := wrong_nets(rules, change)):
        parts.append(f"⚠️ No net has the class through: {', '.join(wrong)}.")
    if cut := cut_nets(trial.old_ratsnest, trial.new_ratsnest):
        nets = ", ".join(f"{net} ({count} more)" for net, count in cut.items())
        parts.append(
            f"⚠️ With the new fill of the zones, these nets have more missing connections: {nets}."
        )
    parts += [
        ratsnest_text(trial.old_ratsnest, trial.new_ratsnest),
        violations_text(trial.before, trial.after, trial.made),
    ]
    if not test_only:
        parts.append(_rules_text(rules))
    return "\n\n".join(parts)


@mcp.tool()
async def change_design_rules(
    project: str,
    minimums: MinimumsInput | None = None,
    net_classes: dict[str, NetClassInput] | None = None,
    nets: dict[str, str] | None = None,
    test_only: bool = False,
) -> str:
    """Set the minimum rules of a board, add or change net classes, and give the nets their class.

    Do this before the routing. Then the DRC examines each track with the correct limits, and
    route_tracks takes the width and the via from the class.

    - The minimum rules come from the manufacturer of the board. Read them there, or ask the user:
      do not guess them.
    - A net class is for the nets with one requirement, for example an RF track of 50 ohm (its width
      and its clearance come from the stackup), a supply (from its current) or a differential pair.
    - The DRC does not compare a pair with diff_pair_gap: add a rule with change_custom_rules.
    - The names of the nets are the names of list_board_nets. In the settings, a net with a slash in
      its name has a pattern with "?slash?".
    - The tracks that are there do not change. The answer gives the violations of the DRC that the
      new rules find: repair the board, or tell the user.
    - The tool fills all zones: a new clearance changes them.
    - A window that has the board open gets the rules, and the user saves the board. KiCad has no
      Ctrl+Z for rules. With no window, the tool saves them.

    The tool removes no net class: this function of KiCad loses sizes of the other classes. The user
    removes a class in the board setup. The tool refuses a board in the format of KiCad 10 or older.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        minimums: The minimum rules in mm, for example {"track_width": 0.127, "clearance": 0.127,
            "drill": 0.3, "copper_to_edge": 0.3}. 0: no limit.
        net_classes: The classes with their sizes in mm, for example {"RF": {"track_width": 0.37,
            "clearance": 0.25}}. A new class takes a size with no value from the class Default.
        nets: The class of each net or of each pattern of nets, for example {"/ANT-RF": "RF",
            "/USB_*": "USB"}. * is any text and ? is one character. An empty class removes the row
            of the net or the pattern.
        test_only: Examine the board with the new rules, and do not change them.

    Returns:
        The state of the change, the ratsnest before and after, the new violations of the DRC, and
        the rules of the project after the change.
    """
    try:
        change = RulesChange(minimums or {}, net_classes or {}, nets or {})
        if not (change.minimums or change.classes or change.nets):
            raise InputError("Give a rule, a net class or a net. Nothing changed.")
        return await asyncio.to_thread(_change, project, change, test_only)
    except Exception as error:
        return error_answer(error, "Error changing the design rules")
