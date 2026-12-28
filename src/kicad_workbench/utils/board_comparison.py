"""The comparison of a board before and after a change: the ratsnest and the DRC."""

from collections import Counter

from .counts import count_of
from .drc import UNCONNECTED, limited_rules
from .ratsnest import Ratsnest
from .tables import table
from .violations import CheckResult, Violation, violation_table


def _keys(result: CheckResult) -> dict[tuple, Violation]:
    """The violations without the ratsnest, by their rule and their items."""
    return {
        (violation.rule, frozenset(violation.ids)): violation
        for violation in result.violations
        if violation.rule != UNCONNECTED and violation.severity != "excluded"
    }


def new_violations(before: CheckResult, after: CheckResult, zones: bool) -> list[Violation]:
    """The violations that the change made.

    Args:
        before: The DRC before the change.
        after: The DRC after the change.
        zones: Count also the violations with a zone. False for a change with no new fill.
    """
    old = _keys(before)
    return [
        violation
        for key, violation in _keys(after).items()
        if key not in old
        and (zones or not any(item.startswith("Zone") for item in violation.items))
    ]


def violations_text(before: CheckResult, after: CheckResult, made: list[Violation]) -> str:
    """The numbers of the new and of the gone violations, and the table of the new ones."""
    new = _keys(after)
    gone = sum(key not in new for key in _keys(before))
    text = f"{count_of(len(made), 'new violation')} of the DRC, {gone} gone."
    if made:
        text = f"⚠️ {text}\n\n{violation_table(made)}"
    # A change of the placement or the tracks makes no violation of the library rules.
    limited = {
        rule
        for rule in (*limited_rules(before), *limited_rules(after))
        if not rule.startswith("lib_footprint")
    }
    if limited:
        text = (
            f"⚠️ KiCad stops to count the violations of one rule at a limit: "
            f"{', '.join(sorted(limited))}. A new violation of this rule can be missing here. "
            f"Repair the old ones first.\n\n{text}"
        )
    return text


def ratsnest_text(before: Ratsnest, after: Ratsnest) -> str:
    rows = [[name, *_numbers(value)] for name, value in (("Before", before), ("After", after))]
    return table(["Ratsnest", "Missing connections", "Length (mm)", "Crossings"], rows)


def cut_nets(before: Ratsnest, after: Ratsnest) -> dict[str, int]:
    """The nets that have more missing connections than before, with the difference."""
    old = Counter(connection.net for connection in before.connections)
    new = Counter(connection.net for connection in after.connections)
    return {net: count - old[net] for net, count in sorted(new.items()) if count > old[net]}


def _numbers(ratsnest: Ratsnest) -> list[str]:
    return [
        str(len(ratsnest.connections)),
        f"{ratsnest.length:.1f}",
        str(len(ratsnest.crossings())),
    ]
