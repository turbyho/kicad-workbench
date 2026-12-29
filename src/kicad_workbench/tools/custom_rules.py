"""The tool for the custom rules of a board, for example of a differential pair."""

import asyncio
from typing import Literal, Required, TypedDict

from pydantic import ConfigDict, with_config

from ..server import mcp
from ..utils.board_comparison import cut_nets, ratsnest_text, violations_text
from ..utils.board_edit import edit_board, save_board
from ..utils.custom_rules import (
    CLEARANCE,
    CONSTRAINTS,
    CustomChange,
    Idle,
    NewRule,
    apply_custom_rules,
    check_change,
    examine_change,
    probe_distance,
    rules_file,
    rules_text,
)
from ..utils.documents import find_board
from ..utils.routing import try_change
from ..utils.tool_errors import error_answer


@with_config(ConfigDict(extra="forbid"))
class LimitsInput(TypedDict, total=False):
    """The limits of a value in mm. The DRC examines min and max; opt is for the router."""

    min: float
    opt: float
    max: float


@with_config(ConfigDict(extra="forbid"))
class CustomRuleInput(TypedDict, total=False):
    """A custom rule: its condition, and one limit or more."""

    condition: Required[str]
    diff_pair_gap: LimitsInput
    diff_pair_uncoupled: LimitsInput
    skew: LimitsInput
    length: LimitsInput
    track_width: LimitsInput
    clearance: LimitsInput
    within_pairs: bool
    severity: Literal["error", "warning"]


def _new_rule(rule: CustomRuleInput) -> NewRule:
    return NewRule(
        rule["condition"],
        {key: rule[key] for key in CONSTRAINTS if key in rule},
        rule.get("within_pairs", False),
        rule.get("severity", ""),
    )


def _idle_text(item: Idle, rule: NewRule) -> str:
    text = (
        f"⚠️ {', '.join(item.constraints)} of the rule {item.rule!r} finds nothing on the board, "
        "also with a limit that no item can obey. The board has no tracks for it yet, or the "
        "condition is wrong: compare the names with list_board_nets and get_design_rules."
    )
    if CLEARANCE in item.constraints:
        text += f" For clearance, the tool examined distances to {probe_distance(rule):g} mm."
    return text


def _change(project: str, change: CustomChange, test_only: bool) -> str:
    check_change(change)
    found = find_board(project)
    with edit_board(found) as opened:
        idle = examine_change(found, opened, change)
        trial = try_change(found, opened, lambda board: apply_custom_rules(board, change))
        if test_only:
            state = "✅ The test is complete. Nothing changed."
        else:
            apply_custom_rules(opened.api, change)
            state = f"✅ The rules are saved: `{rules_file(found)}`"
            if not save_board(found, opened):
                state += (
                    ". Ctrl+Z does not take them back. The zones in the open window have a new "
                    "fill: tell the user to save the board."
                )
    parts = [f"# {found.name}", state]
    parts += [_idle_text(item, change.rules[item.rule]) for item in idle]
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
        parts.append(f"## Custom rules\n\n```\n{rules_text(found) or 'No rules.'}\n```")
    return "\n\n".join(parts)


@mcp.tool()
async def change_custom_rules(
    project: str,
    rules: dict[str, CustomRuleInput] | None = None,
    remove: list[str] | None = None,
    test_only: bool = False,
) -> str:
    """Add, replace or remove custom rules of a board: the gap, the uncoupled length and the skew of
    differential pairs, and a length, a track width or a clearance for selected items.

    Use it for a requirement that the net classes cannot give. For a differential pair this is
    necessary: the DRC does not compare the gap of a pair with diff_pair_gap of its net class. With a
    custom rule it does, also in each later call of route_tracks.

    A differential pair of USB, with the class USB (change_design_rules) for the nets USB-D+ and
    USB-D-:
    {"USB pair": {"condition": "A.NetClass == 'USB'", "diff_pair_gap": {"min": 0.14, "max": 0.17},
    "diff_pair_uncoupled": {"max": 5}, "skew": {"max": 1}}}

    - Take the limits from the standard of the bus, the datasheet or the calculation of the
      impedance: do not guess them. At a connector and an ESD part, the pads move the tracks apart:
      this is the uncoupled length, and the largest gap must permit it.
    - KiCad finds a pair through its names: the two nets have the same name with + and -, or with
      P and N, at the end.
    - When the rule is there, route the two nets of a pair in one call of route_tracks. A net with no
      tracks has the length 0: with only one of the nets, the skew and the uncoupled length are
      errors, and route_tracks refuses the path.
    - Conditions: "A.NetClass == 'USB'", "A.inDiffPair('USB-D')", "A.NetName == 'CLK*'",
      "A.insideArea('name of a rule area')", and for a clearance also B: "A.NetClass == 'HV' &&
      B.NetClass != 'HV'". && is and, || is or.
    - skew compares all nets of the condition with the longest one. within_pairs compares only the
      two nets of each pair: use it for a class with more pairs.
    - A rule has priority over the net classes, and the last rule over the rules before it. Thus a
      clearance can also be smaller than the one of the class.
    - The tool examines each new rule on a copy of the board. It warns when the rule finds nothing,
      because KiCad accepts a name that is not there, and the DRC is then clean.
    - The rules of the user stay. KiCad cannot write some parts of a rule again (for example a comment
      outside of a rule, or "layer outer"): the tool then refuses the change, and gives the text of
      the new rule for the user.
    - KiCad writes the rules to the file at once, also with an open window. There is no Ctrl+Z.

    get_design_rules shows the rules.

    Args:
        project: The path of the board (.kicad_pcb), the project file (.kicad_pro), the schematic
            or the project folder.
        rules: The rules with their names. A rule with the name of an old rule replaces it. The
            limits are in mm: min and max for diff_pair_gap, length and track_width, only max for
            diff_pair_uncoupled and skew, only min for clearance. opt is the value that the router
            of KiCad prefers. severity: "error" or "warning". Without it, the severity of the
            project applies.
        remove: The names of the rules to remove.
        test_only: Examine the board with the rules, and do not change them.

    Returns:
        The state of the change, the rules that find nothing, the ratsnest before and after, the new
        violations of the DRC, and the text of all custom rules.
    """
    try:
        change = CustomChange(
            {name: _new_rule(rule) for name, rule in (rules or {}).items()}, tuple(remove or ())
        )
        return await asyncio.to_thread(_change, project, change, test_only)
    except Exception as error:
        return error_answer(error, "Error changing the custom rules")
