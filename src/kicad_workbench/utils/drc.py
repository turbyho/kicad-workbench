"""The DRC of KiCad, as a task of the API.

The task gives the same violations as `kicad-cli pcb drc`, also for the changes of a window that
are not saved. It gives only the UUIDs of the items of a violation. Here, the items of the board
give their texts.
"""

from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from .documents import Project
from .net_names import shown_name
from .session import OpenDocument, copy_of
from .violations import CheckResult, Violation, run_task, severity_of

# KiCad stops to count the violations of one rule at this number.
RULE_LIMIT = 199
UNCONNECTED = "unconnected_items"
LIBRARY_RULES = "lib_footprint"
RULE_LIMITS = {UNCONNECTED: 499}

# The rules that have an other name in the API (DrcErrorType) than in the project file and in the
# report of kicad-cli. All other rules have the same name.
RULE_NAMES = {
    "allowed_items": "items_not_allowed",
    "text_on_edgecuts": "text_on_edge_cuts",
    "edge_clearance": "copper_edge_clearance",
    "dangling_via": "via_dangling",
    "dangling_track": "track_dangling",
    "drilled_holes_too_close": "hole_to_hole",
    "drilled_holes_colocated": "holes_co_located",
    "overlapping_footprints": "courtyards_overlap",
    "pth_in_courtyard": "pth_inside_courtyard",
    "npth_in_courtyard": "npth_inside_courtyard",
    "disabled_layer_item": "item_on_disabled_layer",
    "duplicate_footprint": "duplicate_footprints",
    "schematic_parity": "footprint_symbol_mismatch",
    "schematic_fields_parity": "footprint_symbol_field_mismatch",
    "footprint_filters": "footprint_filters_mismatch",
    "soldermask_bridge": "solder_mask_bridge",
    "silk_mask_clearance": "silk_over_copper",
    "silk_clearance": "silk_overlap",
    "net_chain_stub_too_long": "net_chain_stub_length",
    "net_chain_return_path_break": "net_chain_return_path",
    "via_count_out_of_range": "too_many_vias",
    "pad_th_with_no_hole": "through_hole_pad_without_hole",
    "tuning_profile_implicit_rules": "tuning_profile_track_geometries",
}


def load_footprint_libraries(kicad: Any) -> None:
    """Load the footprint libraries into a KiCad with no window.

    Without them, KiCad tells for each footprint that its library is not there.
    """
    from kipy.proto.common.types.library_types_pb2 import LibraryType

    kicad.load_all_libraries(LibraryType.LT_FOOTPRINT)
    kicad.wait_for_libraries(LibraryType.LT_FOOTPRINT, interval_ms=100)


def check_copy(project: Project, opened: OpenDocument) -> CheckResult:
    """The DRC of an open board as it is now, on a copy.

    The DRC of KiCad removes each exclusion of the user that finds no violation at its exact place,
    and the next save writes this. Thus a tool that only compares or shows the board must not run
    the DRC in the board itself. The IDs of the items are the same in the copy. The copy does not
    find the libraries of the project, thus the result has no violations of the library rules.

    Raises:
        KicadError: The DRC did not complete.
    """
    with copy_of(project, opened) as board:
        result = check_board(board)
    found = [item for item in result.violations if not item.rule.startswith(LIBRARY_RULES)]
    return replace(result, violations=found)


def check_board(board: Any) -> CheckResult:
    """Let KiCad run the DRC of an open board.

    A window shows the markers of this DRC, as after its own DRC. The exclusions that find no
    violation are gone after it: check_copy keeps them.

    Args:
        board: The board of kicad-python.

    Raises:
        KicadError: The DRC did not complete.
    """
    from kipy.proto.board import board_tasks_pb2 as drc

    client = board.client
    token = run_task(client, drc.StartDrcTask(board=board.document), "DRC")
    result = client.send(drc.GetDrcTaskResult(token=token), drc.DrcTaskResult)
    texts = dict(_item_texts(board)) if result.violations else {}
    return CheckResult(
        [_violation(marker, texts) for marker in result.violations],
        result.ignored_count,
        _ignored(board) if result.ignored_count else (),
    )


def _ignored(board: Any) -> tuple[str, ...]:
    from kipy.proto.common.types.base_types_pb2 import RS_IGNORE

    severities = board.get_design_rules().rules.severities
    return tuple(sorted(_rule(rule) for rule, value in severities.items() if value == RS_IGNORE))


def limited_rules(result: CheckResult) -> list[str]:
    """The rules with so many violations that KiCad can have stopped to count them."""
    counts = Counter(violation.rule for violation in result.violations)
    return sorted(rule for rule, n in counts.items() if n >= RULE_LIMITS.get(rule, RULE_LIMIT))


def _violation(marker: Any, texts: dict[str, str]) -> Violation:
    return Violation(
        severity=severity_of(marker),
        rule=_rule(marker.error_type),
        description=marker.description,
        sheet="",
        position=(marker.position.x_nm / 1e6, marker.position.y_nm / 1e6),
        items=[texts.get(item.value, f"Item {item.value}") for item in marker.items],
        ids=tuple(item.value for item in marker.items),
    )


def _rule(number: int) -> str:
    """The name of a rule in the project file. A later KiCad can have a rule with no name here."""
    from kipy.proto.board.board_rules_pb2 import DrcErrorType

    value = DrcErrorType.DESCRIPTOR.values_by_number.get(number)
    if value is None:
        return f"rule {number}"
    name = value.name.removeprefix("DRCET_").lower()
    return RULE_NAMES.get(name, name)


def _item_texts(board: Any) -> Iterator[tuple[str, str]]:
    """The UUID and the text of each item of a board."""
    from kipy import board_types as types

    layers = {layer: board.get_layer_name(layer) for layer in board.get_enabled_layers()}

    def layer_name(layer: Any) -> str:
        return layers.get(layer, "a disabled layer")

    def net(item: Any) -> str:
        return f" [{shown_name(item.net.name)}]" if item.net and item.net.name else ""

    references = {}
    for footprint in board.get_footprints():
        reference = references[footprint.id.value] = footprint.reference_field.text.value
        yield footprint.id.value, f"Footprint {reference}"
        for item in (*footprint.definition.items, *footprint.texts_and_fields):
            if isinstance(item, types.Field):
                yield item.text.id.value, f"Field {item.name} of {reference}"
            elif isinstance(item, types.BoardText | types.BoardTextBox):
                yield item.id.value, f"Text '{item.value}' of {reference}"
            elif isinstance(item, types.BoardShape):
                yield item.id.value, f"Graphic item of {reference} on {layer_name(item.layer)}"
    for pad in board.get_pads():
        reference = references.get(pad.parent.value if pad.parent else "", "?")
        name = f"Pad {reference}.{pad.number}" if pad.number else f"Pad of {reference}"
        yield pad.id.value, name + net(pad)
    for track in board.get_tracks():
        yield track.id.value, f"Track{net(track)} on {layer_name(track.layer)}"
    for via in board.get_vias():
        yield via.id.value, f"Via{net(via)}"
    for zone in board.get_zones():
        names = ", ".join(name for layer, name in layers.items() if layer in zone.layers)
        if zone.is_rule_area():
            name = f" '{zone.name}'" if zone.name else ""
            yield zone.id.value, f"Rule area{name} on {names}"
        else:
            yield zone.id.value, f"Zone{net(zone)} on {names}"
    for shape in board.get_shapes():
        yield shape.id.value, f"Graphic item on {layer_name(shape.layer)}"
    for text in board.get_text():
        yield text.id.value, f"Text '{text.value}' on {layer_name(text.layer)}"
