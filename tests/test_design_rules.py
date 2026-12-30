"""Tests of the design rules (utils/design_rules.py, tools/design_rules.py)."""

import asyncio
import os
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import design_rules as tools
from kicad_workbench.utils import design_rules
from kicad_workbench.utils.design_rules import RulesChange, apply_rules, read_rules, wrong_nets
from kicad_workbench.utils.net_names import pattern_of

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import Net  # noqa: E402
from kipy.project_types import NetClass as KicadClass  # noqa: E402
from kipy.project_types import NetClassAssignments, NetClassPatternAssignment  # noqa: E402
from kipy.proto.board.board_rules_pb2 import MinimumConstraints  # noqa: E402

NM = 1_000_000


def kicad_class(name, priority, **sizes):
    item = KicadClass(None)
    item.name, item.priority = name, priority
    for key, value in sizes.items():
        setattr(item, key, round(value * NM))
    return item


class FakeProject:
    def __init__(self):
        self.classes = {
            "Default": kicad_class("Default", 2147483647, track_width=0.2, clearance=0.2),
            "HV": kicad_class("HV", 0, clearance=1, via_diameter=0.6, via_drill=0.3),
        }
        self.rows = {"/HV*": "HV"}

    def get_net_classes(self):
        return list(self.classes.values())

    def set_net_classes(self, classes):
        self.classes.update({item.name: item for item in classes})

    def get_net_class_assignments(self):
        rows = []
        for pattern, name in self.rows.items():
            rows.append(NetClassPatternAssignment())
            rows[-1].pattern, rows[-1].netclass = pattern, name
        return NetClassAssignments([], rows)

    def set_net_class_assignments(self, assignments):
        assert not assignments.assignments
        for row in assignments.pattern_assignments:
            self.rows[row.pattern] = row.netclass
        self.rows = {pattern: name for pattern, name in self.rows.items() if name}


class FakeBoard:
    def __init__(self):
        self.project = FakeProject()
        proto = MinimumConstraints()
        proto.min_track_width.value_nm = 200_000
        constraints = SimpleNamespace(proto=proto)
        self.rules = SimpleNamespace(constraints=constraints, severities="of the user")
        self.written = None

    def get_project(self):
        return self.project

    def get_design_rules(self):
        return SimpleNamespace(rules=self.rules)

    def set_design_rules(self, rules):
        self.written = rules

    def get_nets(self):
        nets = []
        for name in ("GND", "/HV1", "/VPP{slash}MCLR", ""):
            nets.append(Net())
            nets[-1].proto.name = name
        return nets

    def get_netclass_for_nets(self, nets):
        return {
            net.name: SimpleNamespace(
                name="", constituents=["HV", "Default"] if "HV" in net.name else ["Default"]
            )
            for net in nets
        }

    def get_zones(self):
        return []


def change(minimums=None, classes=None, nets=None):
    return RulesChange(minimums or {}, classes or {}, nets or {})


def test_the_rules_have_the_classes_with_their_nets():
    rules = read_rules(FakeBoard())

    assert rules.minimums["track_width"] == 0.2
    assert rules.minimums["clearance"] == 0
    default, high = rules.classes
    assert default.nets == ("GND", "/VPP/MCLR")
    assert high.sizes == {"clearance": 1, "via_diameter": 0.6, "via_drill": 0.3}
    assert high.nets == ("/HV1",)
    assert rules.patterns == (("/HV*", "HV"),)


def test_a_change_keeps_the_other_rules():
    board = FakeBoard()

    apply_rules(board, change({"track_width": 0.127}, {"HV": {"clearance": 2}}))

    assert board.written.constraints.proto.min_track_width.value_nm == 127_000
    assert board.written.severities == "of the user"
    assert board.project.classes["HV"].clearance == 2 * NM
    assert board.project.classes["HV"].via_drill == 300_000


def test_a_new_class_goes_after_the_others():
    board = FakeBoard()

    apply_rules(board, change(None, {"RF": {"track_width": 0.37}, "USB": {"track_width": 0.2}}))

    classes = board.project.classes
    assert (classes["RF"].priority, classes["USB"].priority) == (1, 2)
    assert classes["RF"].clearance is None
    assert board.written is None


def test_a_net_with_a_slash_gets_a_pattern_with_no_braces():
    board = FakeBoard()

    apply_rules(board, change(nets={"/VPP/MCLR": "HV", "GND": "HV"}))
    assert board.project.rows == {"/HV*": "HV", "/VPP?slash?MCLR": "HV", "GND": "HV"}

    apply_rules(board, change(nets={"/VPP/MCLR": "", "/HV*": ""}))
    assert board.project.rows == {"GND": "HV"}


def test_the_line_above_a_name_is_not_a_character():
    assert pattern_of("Net-(J1-~{LED}{slash}A)") == "Net-(J1-~{LED}?slash?A)"


@pytest.mark.parametrize(
    "wrong",
    [
        change({"clearance": -1}),
        change({"clearance": float("nan")}),
        change(None, {"HV": {"track_width": 0}}),
        change(None, {"HV": {"via_drill": 0.6}}),
        change(None, {"A,B": {"track_width": 1}}),
        change(None, {" ": {"track_width": 1}}),
        change(nets={"GND": "NONE"}),
        change(nets={"/NONE": "HV"}),
        change(nets={"GND": ""}),
        change(nets={" ": "HV"}),
    ],
)
def test_a_wrong_change_changes_nothing(wrong):
    board = FakeBoard()

    with pytest.raises(InputError, match="Nothing changed"):
        apply_rules(board, wrong)

    assert board.written is None
    assert set(board.project.classes) == {"Default", "HV"}
    assert board.project.rows == {"/HV*": "HV"}


def test_a_wrong_net_stops_a_change_that_also_has_a_class():
    board = FakeBoard()

    with pytest.raises(InputError, match="no net"):
        apply_rules(board, change({"clearance": 1}, {"RF": {}}, {"/NONE": "RF"}))

    assert "RF" not in board.project.classes


def test_a_pattern_with_no_net_is_told():
    rules = read_rules(FakeBoard())

    assert wrong_nets(rules, change(nets={"/HV1": "HV", "/HV*": "HV", "GND": ""})) == []
    assert wrong_nets(rules, change(nets={"GND": "HV", "/X*": "RF"})) == ["GND", "/X*"]


def test_the_path_of_the_project_gets_a_separator(monkeypatch):
    from kipy.errors import ApiError
    from kipy.proto.common.types import DocumentSpecifier

    made = []

    class Refusing:
        def get_net_classes(self):
            raise ApiError("the requested project is not open at path /a")

    document = DocumentSpecifier()
    document.project.path = "/a"
    board = SimpleNamespace(get_project=Refusing, document=document, client="client")
    monkeypatch.setattr("kipy.project.Project", lambda client, doc: made.append((client, doc)))

    design_rules._project_of(board)

    assert made[0][0] == "client"
    assert made[0][1].project.path == f"/a{os.sep}"
    assert document.project.path == "/a"


def test_a_call_with_no_change_is_refused():
    text = asyncio.run(tools.change_design_rules("x.kicad_pcb"))

    assert text.startswith("❌")
    assert "Nothing changed" in text
