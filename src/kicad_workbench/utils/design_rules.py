"""The design rules of a project: the minimum rules of the board, the net classes, and the nets of
each class.

Traps of the API of KiCad 11:

- A write of the design rules replaces all of them. A message with only the minimum rules removes
  the severities and the exclusions of the user. Thus a change reads and writes all of them.
- The replacement of the list of the net classes loses the sizes of the microvias. Thus a change
  merges its classes into the list, and it removes no class.
- KiCad gives the path of the project with no separator at its end, but the commands for the project
  compare it with a path that has one.
- The direct assignments of nets belong to the labels of the schematic, and the schematic editor
  writes them again. Thus a change writes patterns: the user sees them in the board setup.
"""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .board_edit import NM
from .net_names import pattern_of, shown_name
from .routing import fill_zones

DEFAULT = "Default"

# The names of the tools for the minimum rules, and the names of the API.
MINIMUMS = {
    "clearance": "min_clearance",
    "track_width": "min_track_width",
    "connection_width": "min_connection_width",
    "via_diameter": "min_via_size",
    "via_annular_width": "min_via_annular_width",
    "drill": "min_through_drill",
    "copper_to_hole": "hole_clearance",
    "copper_to_edge": "copper_edge_clearance",
    "hole_to_hole": "hole_to_hole_min",
    "silk_clearance": "silk_clearance",
    "silk_text_height": "min_silk_text_height",
    "silk_line_width": "min_silk_text_thickness",
}
# The names of the tools for the sizes of a net class, and the names of kicad-python.
SIZES = {
    "clearance": "clearance",
    "track_width": "track_width",
    "via_diameter": "via_diameter",
    "via_drill": "via_drill",
    "diff_pair_width": "diff_pair_track_width",
    "diff_pair_gap": "diff_pair_gap",
}


@dataclass(frozen=True)
class NetClass:
    """A net class of the project. A size that is not there comes from the class Default."""

    name: str
    priority: int
    sizes: dict[str, float]
    nets: tuple[str, ...]


@dataclass(frozen=True)
class DesignRules:
    minimums: dict[str, float]
    classes: tuple[NetClass, ...]
    patterns: tuple[tuple[str, str], ...]
    exact: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class RulesChange:
    """The new rules. A net or a pattern with an empty class loses its row in the list."""

    minimums: Mapping[str, float]
    classes: Mapping[str, Mapping[str, float]]
    nets: Mapping[str, str]


@dataclass(frozen=True)
class RulesDone:
    items: tuple[Any, ...] = ()  # No track and no via for a picture of the errors.


def _project_of(board: Any) -> Any:
    from kipy.errors import ApiError
    from kipy.project import Project

    project = board.get_project()
    try:
        project.get_net_classes()
        return project
    except ApiError:
        document = type(board.document)()
        document.CopyFrom(board.document)
        document.project.path += os.sep
        return Project(board.client, document)


def read_rules(board: Any) -> DesignRules:
    """The rules of an open board."""
    project = _project_of(board)
    limits = board.get_design_rules().rules.constraints.proto
    nets = [net for net in board.get_nets() if net.name]
    effective = board.get_netclass_for_nets(nets) if nets else {}
    members: dict[str, list[str]] = {}
    for net in nets:
        net_class = effective[net.name]
        names = list(net_class.constituents or [net_class.name])
        # KiCad adds the class Default to each net, for the sizes that its class does not have.
        for name in [name for name in names if name != DEFAULT] or names:
            members.setdefault(name, []).append(shown_name(net.name))
    assignments = project.get_net_class_assignments()
    return DesignRules(
        {name: getattr(limits, key).value_nm / NM for name, key in MINIMUMS.items()},
        tuple(
            NetClass(
                item.name,
                item.priority,
                {
                    name: value / NM
                    for name, key in SIZES.items()
                    if (value := getattr(item, key)) is not None
                },
                tuple(members.get(item.name, ())),
            )
            for item in project.get_net_classes()
        ),
        tuple((item.pattern, item.netclass) for item in assignments.pattern_assignments),
        tuple(
            (shown_name(item.net), name)
            for item in assignments.assignments
            for name in item.netclasses
        ),
    )


def apply_rules(board: Any, change: RulesChange) -> RulesDone:
    """Write the new rules, then fill the zones: their clearance can be different now.

    KiCad has no Ctrl+Z for the rules.

    Raises:
        InputError: A class or a net is not there, or a value is not possible.
    """
    from kipy.project_types import NetClass as KicadClass
    from kipy.project_types import NetClassAssignments, NetClassPatternAssignment

    project = _project_of(board)
    old = {item.name: item for item in project.get_net_classes()}
    _check(change, old)
    patterns = _patterns(board, project, change.nets)
    if change.classes:
        # KiCad uses the class with the lowest number first. A new class goes after the others.
        last = max((item.priority for name, item in old.items() if name != DEFAULT), default=-1)
        classes = []
        for name, sizes in change.classes.items():
            item = old.get(name)
            if item is None:
                item, last = KicadClass(None), last + 1
                item.name, item.priority = name, last
            for size, value in sizes.items():
                setattr(item, SIZES[size], round(value * NM))
            if item.via_diameter and item.via_drill and item.via_drill >= item.via_diameter:
                raise InputError(f"The via of the class {name} has no copper. Nothing changed.")
            classes.append(item)
        project.set_net_classes(classes)
    if change.nets:
        rows = []
        for pattern, name in patterns.items():
            rows.append(NetClassPatternAssignment())
            rows[-1].pattern, rows[-1].netclass = pattern, name
        project.set_net_class_assignments(NetClassAssignments([], rows))
    if change.minimums:
        rules = board.get_design_rules().rules
        for name, value in change.minimums.items():
            getattr(rules.constraints.proto, MINIMUMS[name]).value_nm = round(value * NM)
        board.set_design_rules(rules)
    fill_zones(board)
    return RulesDone()


def _patterns(board: Any, project: Any, nets: Mapping[str, str]) -> dict[str, str]:
    """The rows of the settings: a net gets the pattern that only its name matches."""
    names = {shown_name(net.name): net.name for net in board.get_nets() if net.name}
    rows = {item.pattern for item in project.get_net_class_assignments().pattern_assignments}
    patterns = {}
    for net, name in nets.items():
        pattern = net if net in rows else pattern_of(names.get(net, net))
        if name and not _is_pattern(net) and net not in names and net not in names.values():
            raise InputError(f"The board has no net {net!r}. Nothing changed.")
        if not name and pattern not in rows:
            raise InputError(f"The settings have no row for {net!r} to remove. Nothing changed.")
        patterns[pattern] = name
    return patterns


def _is_pattern(net: str) -> bool:
    return "*" in net or "?" in net


def _check(change: RulesChange, old: Mapping[str, Any]) -> None:
    values = [*change.minimums.values()]
    values += [value for sizes in change.classes.values() for value in sizes.values()]
    if not all(math.isfinite(value) and 0 <= value < 1000 for value in values) or any(
        sizes.get(name) == 0
        for sizes in change.classes.values()
        for name in ("track_width", "via_diameter", "via_drill")
    ):
        raise InputError("A size of a rule is not possible (mm). Nothing changed.")
    if any(not name.strip() or "," in name for name in change.classes):
        raise InputError("A net class needs a name with no comma. Nothing changed.")
    for pattern, name in change.nets.items():
        if name and name not in old and name not in change.classes:
            raise InputError(
                f"The project has no net class {name!r}: add it with net_classes. Nothing changed."
            )
        if not pattern.strip():
            raise InputError("A net has no name. Nothing changed.")


def wrong_nets(rules: DesignRules, change: RulesChange) -> list[str]:
    """The nets and the patterns of a change that did not give a net the class."""
    members = {item.name: item.nets for item in rules.classes}
    return [
        net
        for net, name in change.nets.items()
        if name
        and (
            not members.get(name)
            if _is_pattern(net)
            else shown_name(net) not in members.get(name, ())
        )
    ]
