"""The ERC of KiCad, as a task of the API.

The task runs the same checks as `kicad-cli sch erc`, with two differences. It also checks the
changes of a window that are not saved. And it writes no file: `kicad-cli sch erc` makes the
local settings file of the project (.kicad_prl), or converts it to the format of KiCad 11.

The task gives only the UUIDs of the items of a violation. Here, the items of the schematic
give their texts.
"""

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from .session import KicadError

TASK_POLL = 0.05

EXCLUDED = "excluded"
SEVERITIES = ("error", "warning", EXCLUDED)

# The rules that have an other name in the API (ErcErrorType) than in the project file and in
# the report of kicad-cli. All other rules have the same name.
RULE_NAMES = {
    "duplicate_sheet_name": "duplicate_sheet_names",
    "powerpin_not_driven": "power_pin_not_driven",
    "hierarchical_label": "hier_label_mismatch",
    "noconnect_connected": "no_connect_connected",
    "noconnect_not_connected": "no_connect_dangling",
    "label_not_connected": "label_dangling",
    "different_unit_fp": "different_unit_footprint",
    "missing_power_input_pin": "missing_power_pin",
    "bus_alias_conflict": "bus_definition_conflict",
    "driver_conflict": "multiple_net_names",
    "bus_entry_conflict": "net_not_bus_member",
    "label_single_pin": "isolated_pin_label",
    "simulation_model": "simulation_model_issue",
    "footprint_filters": "footprint_filter",
    "different_unit_value": "unit_value_mismatch",
    "stacked_pin_syntax": "stacked_pin_name",
    "duplicate_pin_error": "duplicate_pins",
    "pin_to_pin_warning": "pin_to_pin",
    "pin_to_pin_error": "pin_to_pin",
    "generic_warning": "generic-warning",
    "generic_error": "generic-error",
}


@dataclass(frozen=True)
class Violation:
    """A violation of the ERC. The position is the position of its marker on the sheet, in mm."""

    severity: str
    rule: str
    description: str
    sheet: str
    position: tuple[float, float]
    items: list[str]


@dataclass(frozen=True)
class ErcResult:
    """The violations, and the number of the checks that the project ignores."""

    violations: list[Violation] = field(default_factory=list)
    ignored_count: int = 0


def check_schematic(schematic: Any) -> ErcResult:
    """Let KiCad run the ERC of an open schematic.

    A window shows the markers of this ERC, as after its own ERC.

    Args:
        schematic: The schematic of kicad-python.

    Raises:
        KicadError: The ERC did not complete.
    """
    from kipy.proto.common import tasks_pb2 as tasks
    from kipy.proto.schematic import schematic_tasks_pb2 as erc

    send = schematic.client.send
    start = erc.StartErcTask(document=schematic.document)
    token = send(start, tasks.StartTaskResponse).token
    query = tasks.GetTaskStatus(token=token)
    while (status := send(query, tasks.TaskStatusResponse)).state == tasks.TS_RUNNING:
        time.sleep(TASK_POLL)
    if status.state != tasks.TS_COMPLETED:
        reason = status.error_message or f"its state is {tasks.TaskState.Name(status.state)}"
        raise KicadError(f"The ERC of KiCad did not complete: {reason}")
    result = send(erc.GetErcTaskResult(token=token), erc.ErcTaskResult)
    texts = _item_texts(schematic) if result.violations else {}
    return ErcResult(
        [_violation(marker, texts) for marker in result.violations], result.ignored_count
    )


def _violation(marker: Any, texts: dict[tuple[str, str], str]) -> Violation:
    from kipy.proto.common.types.base_types_pb2 import RS_ERROR, RS_WARNING

    paths = [marker.main_item_sheet_path, marker.aux_item_sheet_path]
    default = marker.main_item_sheet_path
    if not default.path:
        default = marker.sheet_specific_path
    items = []
    for number, item in enumerate(marker.items):
        path = paths[number] if number < len(paths) and paths[number].path else default
        text = texts.get((_path_key(path), item.value)) or texts.get(("", item.value))
        items.append(text or f"Item {item.value}")
    if marker.excluded:
        severity = EXCLUDED
    else:
        severity = {RS_ERROR: "error", RS_WARNING: "warning"}.get(marker.severity, "other")
    return Violation(
        severity=severity,
        rule=_rule(marker.error_type),
        description=marker.description,
        sheet=default.path_human_readable or "/",
        position=(marker.position.x_nm / 1e6, marker.position.y_nm / 1e6),
        items=items,
    )


def _rule(number: int) -> str:
    """The name of a rule in the project file. A later KiCad can have a rule with no name here."""
    from kipy.proto.schematic.schematic_rules_pb2 import ErcErrorType

    value = ErcErrorType.DESCRIPTOR.values_by_number.get(number)
    if value is None:
        return f"rule {number}"
    name = value.name.removeprefix("ERCET_").lower()
    return RULE_NAMES.get(name, name)


def _path_key(path: Any) -> str:
    return "/".join(part.value for part in path.path)


def _item_texts(schematic: Any) -> dict[tuple[str, str], str]:
    """The text of each item, by its sheet path and its UUID.

    A sheet file that the design uses two times gives the same UUIDs with other references.
    The key with an empty path is for a marker that has no sheet path.
    """
    texts: dict[tuple[str, str], str] = {}
    for sheet in schematic.iter_sheets():
        key = _path_key(sheet.path)
        for item in schematic.get_items(sheet_path=sheet):
            for uuid, text in _texts_of(item):
                texts[key, uuid] = text
                texts.setdefault(("", uuid), text)
    return texts


def _texts_of(item: Any) -> Iterator[tuple[str, str]]:
    """The UUID and the text of an item and of its pins."""
    from kipy import schematic_types as types

    kinds = {
        types.LocalLabel: "Label",
        types.GlobalLabel: "Global label",
        types.HierarchicalLabel: "Hierarchical label",
        types.DirectiveLabel: "Directive label",
        types.NoConnectMarker: "No-connect flag",
        types.BusEntry: "Bus entry",
        types.Junction: "Junction",
    }
    if isinstance(item, types.SchematicSymbolInstance):
        yield item.id.value, f"Symbol {item.reference} [{item.value}]"
        for pin in item.definition.pins:
            name = f" [{pin.name}]" if pin.name and pin.name != "~" else ""
            yield pin.id.value, f"Symbol {item.reference} pin {pin.number}{name}"
    elif isinstance(item, types.SheetSymbol):
        name = item.name_field.text.value
        yield item.id.value, f"Sheet {name}"
        for pin in item.pins:
            yield pin.id.value, f"Sheet {name} pin '{pin.text.value}'"
    elif isinstance(item, types.SchematicLine):
        names = {types.SchematicLineType.SLT_WIRE: "Wire", types.SchematicLineType.SLT_BUS: "Bus"}
        yield item.id.value, names.get(item.type, "Line")
    elif type(item) in kinds:
        text = f" '{item.text.value}'" if isinstance(item, types.BaseLabel) else ""
        yield item.id.value, kinds[type(item)] + text
