"""The violations of the ERC and the DRC of KiCad: the task of the API, and the text for an answer."""

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .counts import count_of
from .schematic_reader import natural_key
from .session import KicadError
from .tables import matches, page, table

TASK_POLL = 0.05

EXCLUDED = "excluded"
SEVERITIES = ("error", "warning", EXCLUDED)


SHORT = 30  # The violations of a change that an answer shows.


@dataclass(frozen=True)
class Violation:
    """A violation. The position is the position of its marker, in mm. The DRC has no sheet.
    The ids are the UUIDs of the items."""

    severity: str
    rule: str
    description: str
    sheet: str
    position: tuple[float, float]
    items: list[str]
    ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class CheckResult:
    """The violations, and the number of the checks that the project ignores.

    ignored: The names of these checks. The API gives them only for the DRC.
    """

    violations: list[Violation] = field(default_factory=list)
    ignored_count: int = 0
    ignored: tuple[str, ...] = ()


def run_task(client: Any, start: Any, name: str) -> Any:
    """Start a check as a task of KiCad, wait for its end, and return its token.

    Raises:
        KicadError: The check did not complete.
    """
    from kipy.proto.common import tasks_pb2 as tasks

    token = client.send(start, tasks.StartTaskResponse).token
    query = tasks.GetTaskStatus(token=token)
    while (status := client.send(query, tasks.TaskStatusResponse)).state == tasks.TS_RUNNING:
        time.sleep(TASK_POLL)
    if status.state != tasks.TS_COMPLETED:
        reason = status.error_message or f"its state is {tasks.TaskState.Name(status.state)}"
        raise KicadError(f"The {name} of KiCad did not complete: {reason}")
    return token


def severity_of(marker: Any) -> str:
    """The severity of a marker of the API."""
    from kipy.proto.common.types.base_types_pb2 import RS_ERROR, RS_WARNING

    if marker.excluded:
        return EXCLUDED
    return {RS_ERROR: "error", RS_WARNING: "warning"}.get(marker.severity, "other")


def _key(violation: Violation) -> tuple:
    """The errors first, then the warnings; the same order in each run."""
    rank = SEVERITIES.index(violation.severity) if violation.severity in SEVERITIES else 0
    place = (natural_key(violation.sheet), violation.position, violation.items)
    return (rank, violation.rule, *place)


def _numbers(result: CheckResult, setup: str) -> str:
    """The numbers of the violations and of the checks that did not count."""
    numbers = Counter(violation.severity for violation in result.violations)
    text = f"{count_of(numbers['error'], 'error')}, {count_of(numbers['warning'], 'warning')}, "
    text += f"{count_of(numbers['excluded'], 'excluded violation')}."
    other = len(result.violations) - sum(numbers[name] for name in SEVERITIES)
    if other:
        text += f" ⚠️ {count_of(other, 'violation')} with an unknown severity."
    if not numbers["error"] and not numbers["warning"] and not other:
        text = f"✅ {text}"
    if result.ignored_count:
        text += (
            f"\n\nThe project ignores {count_of(result.ignored_count, 'check')} "
            f"(severity Ignore in {setup})"
        )
        text += f": {', '.join(result.ignored)}." if result.ignored else "."
    return text


def violation_table(violations: list[Violation], match: str = "", start: int = 1) -> str:
    """The violations that match, the errors first, as one page of a table."""
    with_sheet = any(violation.sheet for violation in violations)
    rows = [
        [v.severity, v.rule, v.description]
        + ([v.sheet] if with_sheet else [])
        + ["{:g}, {:g}".format(*v.position), "; ".join(v.items)]
        for v in sorted(violations, key=_key)
        if matches(match, v.severity, v.rule, v.sheet, *v.items)
    ]
    titles = ["Severity", "Rule", "Description", *(["Sheet"] if with_sheet else [])]
    return page([*titles, "Position", "Items"], rows, len(violations), "violation", start)


def short_table(violations: list[Violation]) -> str:
    """The violations, the errors first. Of many violations: the number of each rule, and the first."""
    if len(violations) <= SHORT:
        return violation_table(violations)
    rules = Counter((v.severity, v.rule) for v in sorted(violations, key=_key))
    rows = [[severity, rule, str(count)] for (severity, rule), count in rules.items()]
    first = violation_table(sorted(violations, key=_key)[:SHORT]).partition("\n\n")[2]
    return f"{table(['Severity', 'Rule', 'Count'], rows)}\n\nThe first {SHORT}:\n\n{first}"


def report(result: CheckResult, setup: str, match: str, start: int) -> str:
    """The numbers, the numbers of each rule, and the violations that match."""
    text = _numbers(result, setup)
    if not result.violations:
        return text
    found = sorted(result.violations, key=_key)
    rules = Counter((violation.severity, violation.rule) for violation in found)
    numbers = [[severity, rule, str(count)] for (severity, rule), count in rules.items()]
    counted = table(["Severity", "Rule", "Count"], numbers)
    return f"{text}\n\n{counted}\n\n{violation_table(found, match, start)}"
