"""Tests of the DRC as a task of the API of KiCad 11 (utils/drc.py, tool run_drc)."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.tools import board as tools
from kicad_workbench.utils import drc
from kicad_workbench.utils.session import OpenDocument, Source
from kicad_workbench.utils.violations import CheckResult, Violation

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")


def violation(severity="error", rule="clearance", *items):
    return Violation(severity, rule, "Too near", "", (1.5, 2), list(items))


class FakeBoard:
    """A board with one footprint, one pad with no number, and one track."""

    def __init__(self, *markers):
        from kipy.proto.common.types.base_types_pb2 import DocumentSpecifier

        self.document = DocumentSpecifier()
        self.client = self
        self.markers = markers

    def send(self, command, response):
        from kipy.proto.common import tasks_pb2 as tasks

        if response is tasks.StartTaskResponse:
            return response(token=tasks.TaskToken(value="t"))
        if response is tasks.TaskStatusResponse:
            return response(state=tasks.TS_COMPLETED)
        return response(violations=self.markers, ignored_count=1)

    def get_design_rules(self):
        from kipy.proto.board.board_rules_pb2 import DrcErrorType
        from kipy.proto.common.types.base_types_pb2 import RS_ERROR, RS_IGNORE

        severities = {
            DrcErrorType.DRCET_SILK_CLEARANCE: RS_IGNORE,
            DrcErrorType.DRCET_CLEARANCE: RS_ERROR,
        }
        return SimpleNamespace(rules=SimpleNamespace(severities=severities))

    def get_enabled_layers(self):
        from kipy.proto.board.board_types_pb2 import BoardLayer

        return [BoardLayer.BL_F_Cu]

    def get_layer_name(self, layer):
        return "F.Cu"

    def get_footprints(self):
        from kipy.board_types import FootprintInstance

        item = FootprintInstance()
        item.proto.id.value = "f"
        item.proto.reference_field.name = "Reference"
        item.proto.reference_field.text.id.value = "field"
        item.proto.reference_field.text.text.text = "J1"
        return [item]

    def get_pads(self):
        from kipy.board_types import Pad

        pads = [Pad(), Pad()]
        for pad, key, number in zip(pads, ("p", "hole"), ("3", ""), strict=True):
            pad.proto.id.value, pad.proto.parent.value, pad.proto.number = key, "f", number
        pads[0].proto.net.name = "/A{slash}B"
        return pads

    def get_tracks(self):
        from kipy.board_types import Track
        from kipy.proto.board.board_types_pb2 import BoardLayer

        track = Track()
        track.proto.id.value, track.proto.layer = "t", BoardLayer.BL_F_Cu
        return [track]

    def get_vias(self):
        return []

    get_zones = get_shapes = get_text = get_vias


def test_the_items_have_a_text_and_the_rule_has_the_name_of_the_project_file():
    from kipy.proto.board.board_rules_pb2 import DrcErrorType, DrcMarker
    from kipy.proto.common.types.base_types_pb2 import RS_WARNING

    marker = DrcMarker(
        error_type=DrcErrorType.DRCET_OVERLAPPING_FOOTPRINTS,
        severity=RS_WARNING,
        description="Too near",
    )
    marker.position.x_nm = 1_500_000
    for key in ("f", "field", "p", "hole", "t", "other"):
        marker.items.add(value=key)
    result = drc.check_board(FakeBoard(marker))
    (found,) = result.violations
    assert (found.severity, found.rule, found.position) == (
        "warning",
        "courtyards_overlap",
        (1.5, 0),
    )
    assert found.items == [
        "Footprint J1",
        "Field Reference of J1",
        "Pad J1.3 [/A/B]",
        "Pad of J1",
        "Track on F.Cu",
        "Item other",
    ]
    assert result.ignored_count == 1 and result.ignored == ("silk_overlap",)


def test_a_comparing_drc_runs_on_a_copy_and_knows_no_libraries(monkeypatch):
    found = [violation("error", "clearance"), violation("warning", "lib_footprint_mismatch")]

    @contextmanager
    def copy_of(project, opened):
        yield f"copy of {opened}"

    monkeypatch.setattr(drc, "copy_of", copy_of)
    monkeypatch.setattr(
        drc, "check_board", lambda board: CheckResult(found if board == "copy of board" else [], 3)
    )
    assert drc.check_copy(None, "board") == CheckResult(found[:1], 3)


def test_each_name_of_a_rule_is_a_rule_of_the_api():
    from kipy.proto.board.board_rules_pb2 import DrcErrorType

    names = {name.removeprefix("DRCET_").lower() for name in DrcErrorType.keys()}
    assert set(drc.RULE_NAMES) <= names


def test_a_rule_at_the_limit_of_kicad_is_named():
    many = [violation(rule="silk_overlap")] * 199 + [violation(rule="unconnected_items")] * 199
    assert drc.limited_rules(CheckResult(many)) == ["silk_overlap"]


@pytest.fixture
def opened(monkeypatch):
    state = SimpleNamespace(result=CheckResult(), in_window=False, loads=0, fills=(0, 2))

    @contextmanager
    def open_board(found):
        yield OpenDocument(None, Source(state.in_window, document="board"))

    def load(kicad):
        state.loads += 1

    monkeypatch.setattr(
        tools, "find_board", lambda p: SimpleNamespace(board=SimpleNamespace(name=p))
    )
    monkeypatch.setattr(tools, "open_board", open_board)
    monkeypatch.setattr(tools, "check_board", lambda api: state.result)
    monkeypatch.setattr(tools, "load_footprint_libraries", load)
    monkeypatch.setattr(tools, "old_fills", lambda project, opened: state.fills)
    return state


async def test_only_a_kicad_with_no_window_loads_the_libraries(opened):
    assert "✅ 0 errors, 0 warnings" in await tools.run_drc("x.kicad_pcb")
    opened.in_window = True
    await tools.run_drc("x.kicad_pcb")
    assert opened.loads == 1


async def test_the_report_has_no_sheet_and_tells_the_limit(opened):
    opened.result = CheckResult([violation("warning", "silk_overlap", "Pad J1.3")] * 199)
    text = await tools.run_drc("x", match="*J1*")
    assert "| Severity | Rule | Description | Position | Items |" in text
    assert "⚠️ KiCad stops to count the violations of one rule at a limit: silk_overlap can" in text


async def test_an_old_fill_gives_a_warning_and_no_check_mark(opened):
    opened.fills = (1, 2)
    text = await tools.run_drc("x")
    assert "⚠️ The fill of 1 of 2 copper zones is old" in text and "fill_zones" in text
    assert "0 errors, 0 warnings" in text and "✅" not in text
