"""The custom rules of a board (the file .kicad_dru): for example the gap, the uncoupled length and the
skew of a differential pair.

Traps of the API of KiCad 11:

- A write replaces all rules, and KiCad writes the file at once, not at the save of the board.
- A write loses the comments between the rules and the layer condition "outer" or "inner" (the rule
  then applies to all layers), and it changes some values: solder_paste_rel_margin becomes 0, and a
  length has a maximum of 2147 mm. KiCad cannot read its own text of min_resolved_spokes. Thus a
  copy of the board gets the old rules first, and a change that loses a part of them is refused.
- KiCad accepts a condition with the name of a class or a net that is not there. The rule then finds
  nothing, and the DRC is clean. Thus a copy of the board gets each new rule with limits that no
  item can obey. A maximum of 0 is not such a limit for the skew and the uncoupled length: a perfect
  pair has 0. The skew gets a very large minimum, and the uncoupled length a gap of 0. The DRC gets
  slow with a very large clearance (27 s in place of 1 s), thus the clearance gets NEAR.
"""

import math
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_edit import NM
from .design_rules import RulesDone
from .documents import Project
from .drc import check_board
from .routing import fill_zones
from .session import OpenDocument, copy_of

LIMITS = ("min", "opt", "max")
MOST = 2000  # mm: the API has 32 bits for a value in nm.
TEST_NAME = "kicad-workbench-test"


@dataclass(frozen=True)
class Constraint:
    """The name of the API, the only limit that the DRC examines (empty: min and max), the limit that
    no item can obey, and the rule of the DRC that finds it."""

    api: str
    only: str
    impossible: tuple[str, float]
    found_by: str


# The names are the ones of the file format.
GAP = "diff_pair_gap"
UNCOUPLED = "diff_pair_uncoupled"
CLEARANCE = "clearance"
FAR = 500  # mm
NEAR = 10  # mm
CONSTRAINTS = {
    GAP: Constraint("CRCT_DIFF_PAIR_GAP", "", ("max", 0), "diff_pair_gap_out_of_range"),
    UNCOUPLED: Constraint(
        "CRCT_MAX_UNCOUPLED", "max", ("max", 0), "diff_pair_uncoupled_length_too_long"
    ),
    "skew": Constraint("CRCT_SKEW", "max", ("min", FAR), "skew_out_of_range"),
    "length": Constraint("CRCT_LENGTH", "", ("max", 0), "length_out_of_range"),
    "track_width": Constraint("CRCT_TRACK_WIDTH", "", ("max", 0), "track_width"),
    CLEARANCE: Constraint("CRCT_CLEARANCE", "min", ("min", NEAR), "clearance"),
}
# The other names and units of the file format, and the names and units that KiCad writes.
ALIASES = {
    "text_thickness": "line_width",
    "mechanical_clearance": "physical_clearance",
    "mechanical_hole_clearance": "physical_hole_clearance",
}
VIAS = ("through_via", "micro_via", "blind_via", "buried_via")
UNITS = {"mil": ("mm", 0.0254), "in": ("mm", 25.4), "um": ("mm", 0.001), "fs": ("ps", 0.001)}
SAME = 2e-6  # KiCad writes six decimal places.


@dataclass(frozen=True)
class NewRule:
    """A rule with its limits in mm: {"skew": {"max": 0.5}}."""

    condition: str
    limits: Mapping[str, Mapping[str, float]]
    within_pairs: bool = False
    severity: str = ""


@dataclass(frozen=True)
class CustomChange:
    rules: Mapping[str, NewRule]
    remove: tuple[str, ...] = ()


@dataclass(frozen=True)
class Idle:
    """The constraints of a new rule that found no item of the board."""

    rule: str
    constraints: tuple[str, ...]


def rules_file(project: Project) -> Path:
    return project.board.with_suffix(".kicad_dru")


def rules_text(project: Project) -> str:
    """The text of the file of the rules, or nothing."""
    file = rules_file(project)
    return file.read_text(encoding="utf-8").strip() if file.is_file() else ""


def rules_error(board: Any) -> str:
    """The error in the custom rules: KiCad then uses none of them."""
    from kipy.proto.board.board_commands_pb2 import CRS_INVALID

    answer = board.get_custom_design_rules().proto
    return answer.error_text.strip() if answer.status == CRS_INVALID else ""


def check_change(change: CustomChange) -> None:
    """
    Raises:
        InputError: A rule has no condition, no limit, or a limit that is not possible.
    """
    if not (change.rules or change.remove):
        raise InputError("Give a rule, or a name to remove. Nothing changed.")
    for name, rule in change.rules.items():
        if not name.strip() or re.search(r'["\\\n]', name):
            raise InputError("A rule needs a name on one line with no quote. Nothing changed.")
        if not rule.condition.strip() or "\n" in rule.condition:
            raise InputError(f"The rule {name!r} needs a condition on one line. Nothing changed.")
        if not rule.limits:
            raise InputError(
                f"The rule {name!r} has no limit: give one of {', '.join(CONSTRAINTS)}. "
                "Nothing changed."
            )
        if rule.within_pairs and "skew" not in rule.limits:
            raise InputError(f"within_pairs of {name!r} is for skew only. Nothing changed.")
        for key, limits in rule.limits.items():
            values = [limits[limit] for limit in LIMITS if limit in limits]
            if (
                not values
                or not all(math.isfinite(value) and 0 <= value <= MOST for value in values)
                or values != sorted(values)
            ):
                raise InputError(
                    f"The limits of {key} in {name!r} are not possible (mm). Nothing changed."
                )
            if (only := CONSTRAINTS[key].only) and set(limits) != {only}:
                raise InputError(f"{key} in {name!r} has only the limit {only!r}. Nothing changed.")


def examine_change(project: Project, opened: OpenDocument, change: CustomChange) -> list[Idle]:
    """Find on a copy of the board what the change loses, and the new rules that find nothing.

    Raises:
        InputError: The change is not possible: an error in the old or the new rules, a name that is
            not there, or a part of an old rule that KiCad loses.
    """
    with copy_of(project, opened) as board:
        if error := rules_error(board):
            raise InputError(
                f"The custom rules of the board have an error, and KiCad uses none of them: {error} "
                "The user must repair them in the board setup first. Nothing changed."
            )
        file = rules_file(Project(Path(board.document.project.path), project.name))
        old = file.read_text(encoding="utf-8") if file.is_file() else ""
        rules = list(board.get_custom_design_rules().rules)
        _changed(rules, change)  # It refuses a name that is not there.
        named = {*change.rules, *change.remove}
        if lost := _lost_by_write(
            board, file, old, [rule for rule in rules if rule.name not in named], named
        ):
            raise InputError(_refusal(board, file, change, lost))
        idle = []
        for name, rule in change.rules.items():
            if missing := _finds_nothing(board, rule):
                idle.append(Idle(name, missing))
        return idle


def _lost_by_write(
    board: Any, file: Path, old: str, rules: list[Any], named: Collection[str]
) -> list[str]:
    """What the board loses when KiCad writes the rules that the change keeps."""
    if not rules:
        return lost_parts(old, "", named)
    if error := _write(board, rules):
        return [f"KiCad cannot read the text that it writes ({error})"]
    return lost_parts(old, file.read_text(encoding="utf-8"), named)


def probe_distance(rule: NewRule) -> float:
    """The clearance in mm that shows if the condition of a rule finds items."""
    return max(NEAR, rule.limits[CLEARANCE]["min"])


def _finds_nothing(board: Any, rule: NewRule) -> tuple[str, ...]:
    """The constraints of a new rule that find no item, also with a limit that no item can obey."""
    keys = [*rule.limits] + ([GAP] if UNCOUPLED in rule.limits and GAP not in rule.limits else [])
    limits = {key: dict([CONSTRAINTS[key].impossible]) for key in keys}
    if CLEARANCE in limits:
        limits[CLEARANCE] = {"min": probe_distance(rule)}
    probe = NewRule(rule.condition, limits, rule.within_pairs, "error")
    _write_or_refuse(board, [_kicad_rule(TEST_NAME, probe)])
    rules = {
        violation.rule
        for violation in check_board(board).violations
        if TEST_NAME in violation.description
    }
    found = {key for key in keys if CONSTRAINTS[key].found_by in rules}
    if GAP in found:
        found.add(UNCOUPLED)
    return tuple(key for key in rule.limits if key not in found)


def apply_custom_rules(board: Any, change: CustomChange) -> RulesDone:
    """Write the rules, then fill the zones: their clearance can be different now."""
    _write_or_refuse(board, _changed(list(board.get_custom_design_rules().rules), change))
    fill_zones(board)
    return RulesDone()


def _changed(rules: list[Any], change: CustomChange) -> list[Any]:
    """The old rules with the change. A new rule gets the place of the old rule with its name."""
    names = {rule.name for rule in rules}
    if unknown := [name for name in change.remove if name not in names]:
        raise InputError(f"There is no custom rule {', '.join(unknown)}. Nothing changed.")
    new = {name: _kicad_rule(name, rule) for name, rule in change.rules.items()}
    made = []
    for rule in rules:
        if rule.name in change.rules:
            made += [new.pop(rule.name)] if rule.name in new else []
        elif rule.name not in change.remove:
            made.append(rule)
    return made + list(new.values())


def _kicad_rule(name: str, rule: NewRule) -> Any:
    from kipy.board_rules import CustomRule, CustomRuleConstraint
    from kipy.proto.board import board_rules_pb2 as api
    from kipy.proto.common.types import base_types_pb2 as types

    made = CustomRule()
    made.name, made.condition = name, rule.condition
    if rule.severity:
        made.severity = {"error": types.RS_ERROR, "warning": types.RS_WARNING}[rule.severity]
    constraints = []
    for key, limits in rule.limits.items():
        kind = api.CustomRuleConstraintType.Value(CONSTRAINTS[key].api)
        constraint = CustomRuleConstraint.from_type(kind)
        values = {limit: round(value * NM) for limit, value in limits.items()}
        constraint.numeric = types.MinOptMax(**values)
        if key == "skew" and rule.within_pairs:
            constraint.options = [api.CRCO_SKEW_WITHIN_DIFF_PAIRS]
        constraints.append(constraint)
    made.constraints = constraints
    return made


def _write(board: Any, rules: list[Any]) -> str:
    """Write the rules, and give the error of KiCad. The old rules stay when there is one."""
    from kipy.proto.board.board_commands_pb2 import CRS_INVALID

    answer = board.set_custom_design_rules(rules).proto
    return answer.error_text.strip() if answer.status == CRS_INVALID else ""


def _write_or_refuse(board: Any, rules: list[Any]) -> None:
    if error := _write(board, rules):
        raise InputError(f"KiCad refuses the rules: {error} Nothing changed.")


def _refusal(board: Any, file: Path, change: CustomChange, lost: list[str]) -> str:
    text = (
        "KiCad cannot write the custom rules that are there again with no loss: "
        f"{'; '.join(lost)}. Nothing changed."
    )
    if change.rules:
        _write_or_refuse(board, [_kicad_rule(name, rule) for name, rule in change.rules.items()])
        rules = file.read_text(encoding="utf-8").split("\n", 1)[1].strip()
        text += (
            " The user can add this text in the board setup of KiCad (Design Rules, Custom Rules):"
            f"\n\n```\n{rules}\n```"
        )
    return text


def lost_parts(old: str, new: str, named: Collection[str] = ()) -> list[str]:
    """The comments and the parts of the rules in the old text that the new text does not have.

    Args:
        old: The text of the user.
        new: The text of KiCad: other units (8mil, 0.2032mm), names and orders of the parts.
        named: The rules that the change replaces or removes: they are not compared.
    """
    left = _parts(new)
    lost = []
    for rule, part in _parts(old):
        if rule in named:
            continue
        same = next((item for item in left if item[0] == rule and _same(part, item[1])), None)
        if same:
            left.remove(same)
        elif isinstance(part, str):
            lost.append(f"the comment {part!r}")
        else:
            lost.append(f"{_text(part)} of the rule {rule!r}")
    return lost


def _parts(text: str) -> list[tuple[str, Any]]:
    """The name of the rule and each of its parts. A part is a list, or the text of a comment."""
    top: list[Any] = []
    stack = [top]
    for match in re.finditer(r'(?m)^[ \t]*#(.*)$|"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)', text):
        comment, quoted, bracket, word = match.groups()
        if comment is not None:
            if comment := comment.strip("# \t\r"):
                stack[-1].append(("#", comment))
        elif bracket == "(":
            stack[-1].append([])
            stack.append(stack[-1][-1])
        elif bracket == ")":
            stack.pop()
        else:
            stack[-1].append(quoted if word is None else word)
    parts = []
    for item in top:
        if isinstance(item, tuple):
            parts.append(("", item[1]))
        elif item[:1] == ["rule"]:
            name = item[1]
            parts += [
                (name, part[1] if isinstance(part, tuple) else _normal(part)) for part in item[2:]
            ]
    return parts


def _normal(part: Any) -> Any:
    """A part with the names that KiCad writes."""
    if part[:1] != ["constraint"] or len(part) < 2:
        return part
    kind = ALIASES.get(part[1], part[1])
    values = part[2:]
    if kind == "disallow":
        values = sorted({name for item in values for name in (VIAS if item == "via" else [item])})
    return ["constraint", kind, *values]


def _same(one: Any, two: Any) -> bool:
    if isinstance(one, list) and isinstance(two, list):
        return len(one) == len(two) and all(map(_same, one, two))
    if one == two or not (isinstance(one, str) and isinstance(two, str)):
        return one == two
    first, second = _value(one), _value(two)
    return bool(first and second) and first[1] == second[1] and abs(first[0] - second[0]) <= SAME


def _value(text: str) -> tuple[float, str] | None:
    match = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+))([a-z]*)", text)
    if not match:
        return None
    unit, factor = UNITS.get(match[2], (match[2], 1))
    return float(match[1]) * factor, unit


def _text(part: Any) -> str:
    return f"({' '.join(map(_text, part))})" if isinstance(part, list) else part
