"""Tests of the custom rules (utils/custom_rules.py, tools/custom_rules.py)."""

import asyncio
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import custom_rules as tools
from kicad_workbench.utils import custom_rules
from kicad_workbench.utils.custom_rules import (
    CustomChange,
    NewRule,
    apply_custom_rules,
    check_change,
    examine_change,
    lost_parts,
    rules_error,
)
from kicad_workbench.utils.documents import Project

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.proto.board import board_commands_pb2 as commands  # noqa: E402
from kipy.proto.board import board_rules_pb2 as api  # noqa: E402

USB = "A.NetClass == 'USB'"
OLD = """(version 1)
(rule Old
  # why
  (severity warning)
  (constraint clearance (min 8mil)))
"""
WRITTEN = """(version 2)

(rule "Old"
	# why
	(constraint clearance (min 0.2032mm))
	(severity warning)
)
"""


def rule(name):
    from kipy.board_rules import CustomRule

    made = CustomRule()
    made.name = name
    return made


class FakeBoard:
    """A board that writes a fixed text for its rules, as a copy in a folder."""

    def __init__(self, folder, names=(), written=WRITTEN, error=""):
        self.document = SimpleNamespace(project=SimpleNamespace(path=str(folder)))
        self.file = Path(folder) / "demo.kicad_dru"
        self.rules = [rule(name) for name in names]
        self.written, self.error, self.writes = written, error, []

    def get_custom_design_rules(self):
        return SimpleNamespace(rules=self.rules, proto=commands.CustomRulesResponse(status=2))

    def set_custom_design_rules(self, rules):
        self.writes.append(rules)
        if self.error:
            return SimpleNamespace(
                proto=commands.CustomRulesResponse(status=3, error_text=self.error)
            )
        self.file.write_text(self.written, encoding="utf-8")
        return SimpleNamespace(proto=commands.CustomRulesResponse(status=2))

    def get_zones(self):
        return []


def usb(**limits):
    return NewRule(USB, limits or {"skew": {"max": 0.5}})


@pytest.fixture
def examine(monkeypatch, tmp_path):
    """Examine a change on a copy with the rules of a text. "found" are the rules of the DRC."""

    def run(change, text="", names=(), found=(), **values):
        board = FakeBoard(tmp_path, names, **values)
        if text:
            board.file.write_text(text, encoding="utf-8")

        @contextmanager
        def copy_of(project, opened):
            yield board

        violations = [
            SimpleNamespace(rule=name, description=f"(rule '{custom_rules.TEST_NAME}' …)")
            for name in found
        ]
        monkeypatch.setattr(custom_rules, "copy_of", copy_of)
        monkeypatch.setattr(
            custom_rules, "check_board", lambda board: SimpleNamespace(violations=violations)
        )
        return examine_change(Project(tmp_path, "demo"), None, change), board

    return run


def test_the_text_of_kicad_with_other_units_and_orders_has_no_loss():
    assert lost_parts(OLD, WRITTEN) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "(constraint disallow via)",
            "(constraint disallow through_via micro_via blind_via buried_via)",
        ),
        ("(constraint text_thickness (min 0.1mm))", "(constraint line_width (min 0.1mm))"),
        ("(constraint clearance (min 0.1234567mm))", "(constraint clearance (min 0.123457mm))"),
        ("(constraint skew (max 1in))", "(constraint skew (max 25.4mm))"),
    ],
)
def test_the_other_names_and_units_are_equal(old, new):
    assert lost_parts(f"(rule a {old})", f'(rule "a"\n\t{new}\n)') == []


@pytest.mark.parametrize(
    ("old", "new", "lost"),
    [
        ("(layer outer)", "", "(layer outer) of the rule 'a'"),
        (
            "(constraint solder_paste_rel_margin (opt -0.1))",
            "(constraint solder_paste_rel_margin (opt 0mm))",
            "(constraint solder_paste_rel_margin (opt -0.1)) of the rule 'a'",
        ),
        (
            "(constraint length (max 2500mm))",
            "(constraint length (max 2147.483647mm))",
            "(constraint length (max 2500mm)) of the rule 'a'",
        ),
        (
            "(constraint skew (max 1ps))",
            "(constraint skew (max 1mm))",
            "(constraint skew (max 1ps))",
        ),
        ("\n# one\n# two\n", "\n# one\n", "the comment 'two'"),
    ],
)
def test_a_loss_is_told(old, new, lost):
    (text,) = lost_parts(f"(rule a {old})", f'(rule "a" {new})')
    assert text.startswith(lost)


def test_a_bracket_or_a_sign_in_a_condition_is_text():
    text = "(rule a (condition \"A.NetName == '(#1' && B.Name != 'x\\\"y'\"))"
    assert lost_parts(text, text) == []


def test_a_comment_outside_of_the_rules_is_told_but_not_a_rule_that_the_change_names():
    text = '# Mine\n(rule "a"\n# in\n(layer outer))'
    assert lost_parts(text, "", ["a"]) == ["the comment 'Mine'"]


def test_a_change_keeps_the_other_rules_and_the_place(tmp_path):
    board = FakeBoard(tmp_path, ["One", "Two", "Three"])
    apply_custom_rules(board, CustomChange({"Two": usb(), "New": usb()}, ("One",)))

    (rules,) = board.writes
    assert [item.name for item in rules] == ["Two", "Three", "New"]
    assert rules[0].condition == USB


def test_the_limits_go_to_kicad_in_nanometers(tmp_path):
    board = FakeBoard(tmp_path)
    limits = {"diff_pair_gap": {"min": 0.14, "max": 0.17}, "skew": {"max": 0.5}}
    apply_custom_rules(board, CustomChange({"P": NewRule(USB, limits, True, "warning")}))

    ((made,),) = board.writes
    gap, skew = (item.proto for item in made.constraints)
    assert (gap.type, gap.numeric.min, gap.numeric.max) == (api.CRCT_DIFF_PAIR_GAP, 140000, 170000)
    assert not gap.numeric.HasField("opt")
    assert list(skew.options) == [api.CRCO_SKEW_WITHIN_DIFF_PAIRS]
    assert made.severity == 1


def test_a_name_that_is_not_there_is_refused(tmp_path):
    board = FakeBoard(tmp_path, ["One"])
    with pytest.raises(InputError, match="no custom rule Two"):
        apply_custom_rules(board, CustomChange({}, ("Two",)))
    assert not board.writes


def test_a_rule_that_finds_nothing_is_told(examine):
    change = CustomChange({"P": usb(diff_pair_gap={"max": 0.17}, skew={"max": 0.5})})
    idle, _ = examine(change, found=["skew_out_of_range"])
    assert [(item.rule, item.constraints) for item in idle] == [("P", ("diff_pair_gap",))]


def test_a_perfect_pair_is_found_by_its_gap(examine):
    idle, board = examine(
        CustomChange({"P": usb(diff_pair_uncoupled={"max": 3})}),
        found=["diff_pair_gap_out_of_range"],
    )
    assert not idle
    ((probe,),) = board.writes
    assert len(probe.constraints) == 2


def test_the_probe_of_a_clearance_is_not_smaller_than_the_rule(examine):
    _, board = examine(CustomChange({"HV": usb(clearance={"min": 14})}), found=["clearance"])
    ((probe,),) = board.writes
    assert probe.constraints[0].proto.numeric.min == 14_000_000


def test_a_loss_refuses_the_change_and_gives_the_text(examine):
    text = OLD.replace("(severity", "(layer outer)\n  (severity")
    with pytest.raises(InputError, match=r"(?s)\(layer outer\) of the rule 'Old'.*```\n\(rule"):
        examine(CustomChange({"P": usb()}), text, ["Old"])


def test_the_user_can_replace_a_rule_that_kicad_cannot_write(examine):
    text = OLD.replace("(severity", "(layer outer)\n  (severity")
    idle, _ = examine(CustomChange({"Old": usb()}), text, ["Old"], found=["skew_out_of_range"])
    assert not idle


def test_an_old_rule_that_kicad_cannot_read_again_is_told(examine):
    with pytest.raises(InputError, match="cannot read the text that it writes"):
        examine(CustomChange({}, ("Two",)), OLD, ["Old", "Two"], error="Unrecognized item")


def test_an_error_in_the_rules_is_given(tmp_path):
    answer = commands.CustomRulesResponse(status=3, error_text="ERROR: Missing ')'. ")
    board = SimpleNamespace(get_custom_design_rules=lambda: SimpleNamespace(proto=answer))
    assert rules_error(board) == "ERROR: Missing ')'."
    assert rules_error(FakeBoard(tmp_path)) == ""


@pytest.mark.parametrize(
    "change",
    [
        CustomChange({}),
        CustomChange({'a"b': usb()}),
        CustomChange({"P": NewRule(" ", {"skew": {"max": 1}})}),
        CustomChange({"P": NewRule(USB, {})}),
        CustomChange({"P": usb(skew={})}),
        CustomChange({"P": usb(skew={"min": 1})}),
        CustomChange({"P": usb(clearance={"max": 1})}),
        CustomChange({"P": usb(diff_pair_gap={"min": 0.2, "max": 0.1})}),
        CustomChange({"P": usb(length={"max": 2500})}),
        CustomChange({"P": usb(length={"max": float("nan")})}),
        CustomChange({"P": NewRule(USB, {"length": {"max": 1}}, within_pairs=True)}),
    ],
)
def test_a_wrong_change_is_refused(change):
    with pytest.raises(InputError, match=r"(?i)rule|limit|within_pairs"):
        check_change(change)


def test_a_call_with_no_change_is_refused():
    assert asyncio.run(tools.change_custom_rules("demo")).startswith("❌")
