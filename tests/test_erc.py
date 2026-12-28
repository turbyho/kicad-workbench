"""Tests of the ERC as a task of the API of KiCad 11 (utils/erc.py)."""

import pytest

from kicad_workbench.utils import erc
from kicad_workbench.utils.session import KicadError
from kicad_workbench.utils.violations import CheckResult, Violation

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")


def path(name, *ids):
    from kipy.proto.common.types.base_types_pb2 import KIID, SheetPath

    return SheetPath(path=[KIID(value=i) for i in ids], path_human_readable=name)


def marker(**values):
    from kipy.proto.schematic.schematic_rules_pb2 import ErcMarker

    items = values.pop("items", [])
    found = ErcMarker(description="Pin not connected", **values)
    for item in items:
        found.items.add(value=item)
    return found


class FakeSchematic:
    """A schematic with one symbol on a sheet file that the design uses two times."""

    def __init__(self, markers=(), state="TS_COMPLETED", message=""):
        from kipy.proto.common.types.base_types_pb2 import DocumentSpecifier

        self.document = DocumentSpecifier()
        self.client = self
        self.markers, self.state, self.message = markers, state, message
        self.polls = 0

    def send(self, command, response):
        from kipy.proto.common import tasks_pb2 as tasks

        if response is tasks.StartTaskResponse:
            return tasks.StartTaskResponse(token=tasks.TaskToken(value="t"))
        assert command.token.value == "t"
        if response is tasks.TaskStatusResponse:
            self.polls += 1
            state = "TS_RUNNING" if self.polls == 1 else self.state
            return response(state=tasks.TaskState.Value(state), error_message=self.message)
        return response(violations=self.markers, ignored_count=2)

    def iter_sheets(self):
        from kipy.schematic_types import SheetInstance

        for name, ids in (("/a/", ("r", "a")), ("/b/", ("r", "b"))):
            sheet = SheetInstance()
            sheet._proto.path.CopyFrom(path(name, *ids))
            yield sheet

    def get_items(self, sheet_path):
        from kipy.schematic_types import SchematicPin, SchematicSymbolInstance

        symbol = SchematicSymbolInstance()
        symbol._proto.id.value = "s"
        symbol.reference_field.text.value = "U1" if sheet_path.path.path[-1].value == "a" else "U2"
        symbol.value_field.text.value = "LM1"
        pin = SchematicPin()
        pin._proto.id.value = "p"
        pin.number, pin.name = "3", "OUT"
        symbol.definition.add_item(pin)
        return [symbol]


def test_the_items_have_the_names_of_their_sheet():
    from kipy.proto.common.types.base_types_pb2 import RS_ERROR

    found = marker(error_type=3, severity=RS_ERROR, items=["p", "s", "x"])
    found.position.x_nm, found.position.y_nm = 1_270_000, 25_400_000
    found.main_item_sheet_path.CopyFrom(path("/b/", "r", "b"))
    found.aux_item_sheet_path.CopyFrom(path("/a/", "r", "a"))
    result = erc.check_schematic(FakeSchematic([found]))
    assert result == CheckResult(
        [
            Violation(
                severity="error",
                rule="pin_not_connected",
                description="Pin not connected",
                sheet="/b/",
                position=(1.27, 25.4),
                items=["Symbol U2 pin 3 [OUT]", "Symbol U1 [LM1]", "Item x"],
            )
        ],
        ignored_count=2,
    )


def test_an_excluded_violation_and_a_rule_with_an_other_name():
    found = marker(error_type=9, excluded=True, items=["s"])
    found.sheet_specific_path.CopyFrom(path("/b/", "r", "b"))
    (violation,) = erc.check_schematic(FakeSchematic([found])).violations
    assert (violation.severity, violation.rule) == ("excluded", "label_dangling")
    assert (violation.sheet, violation.items) == ("/b/", ["Symbol U2 [LM1]"])


def test_a_rule_and_a_severity_of_a_later_kicad():
    (violation,) = erc.check_schematic(FakeSchematic([marker(error_type=9999)])).violations
    assert (violation.severity, violation.rule, violation.sheet) == ("other", "rule 9999", "/")


@pytest.mark.parametrize(
    ("state", "message", "text"),
    [("TS_FAILED", "no memory", "no memory"), ("TS_CANCELLED", "", "TS_CANCELLED")],
)
def test_a_task_that_does_not_complete(state, message, text):
    with pytest.raises(KicadError, match=text):
        erc.check_schematic(FakeSchematic(state=state, message=message))


def test_each_name_of_a_rule_is_in_the_api():
    from kipy.proto.schematic.schematic_rules_pb2 import ErcErrorType

    names = {name.removeprefix("ERCET_").lower() for name in ErcErrorType.keys()}
    assert names >= erc.RULE_NAMES.keys()
