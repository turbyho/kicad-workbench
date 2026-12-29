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


@mcp.tool(output_schema=None)
async def change_custom_rules(
    project: str,
    rules: dict[str, CustomRuleInput] | None = None,
    remove: list[str] | None = None,
    test_only: bool = False,
) -> str:
    """Add, replace or remove custom rules of the DRC: for differential pairs (gap, uncoupled
    length, skew), or a length, a track width or a clearance of selected items.

    A differential pair needs a rule: the DRC does not compare it with its net class. Example for
    the class USB: {"USB pair": {"condition": "A.NetClass == 'USB'", "diff_pair_gap": {"min": 0.14,
    "max": 0.17}, "diff_pair_uncoupled": {"max": 5}, "skew": {"max": 1}}}. The names of the two
    nets must end with + and -, or P and N. Then route the two nets in one call. The change has no
    Ctrl+Z.

    Args:
        project: The project folder, or a file of the project.
        rules: The rules by name; an equal name replaces a rule. Limits in mm: min and max
            for diff_pair_gap, length and track_width; max for diff_pair_uncoupled and skew;
            min for clearance. Conditions: "A.NetName == 'CLK*'", "A.NetClass == 'HV' &&
            B.NetClass != 'HV'".
        remove: The names of rules.
        test_only: Examine the board with the rules, and do not save them.
    """
    try:
        change = CustomChange(
            {name: _new_rule(rule) for name, rule in (rules or {}).items()}, tuple(remove or ())
        )
        return await asyncio.to_thread(_change, project, change, test_only)
    except Exception as error:
        return error_answer(error, "Error changing the custom rules")
