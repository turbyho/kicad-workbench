"""Tests of the update of placed symbols from their library: the comparison of the connections."""

import pytest

from kicad_workbench.utils.symbol_update import pin_changes, wrong_groups

A, B, C = (0, 0), (10, 0), (20, 0)
OLD = {A: ["1"], B: ["2"]}


def nets(*groups):
    return {frozenset(tuple(pin.split(".")) for pin in group.split()) for group in groups}


@pytest.mark.parametrize(
    ("now", "numbers", "new"),
    [
        (OLD, {"1": "1", "2": "2"}, set()),
        ({A: ["2"], B: ["1"]}, {"1": "2", "2": "1"}, set()),
        ({A: ["9"], B: ["2"]}, {"1": "9", "2": "2"}, set()),
        ({A: ["1"], C: ["2"]}, {"1": "1", "2": None}, {"2"}),
        ({A: ["1"]}, {"1": "1", "2": None}, set()),
        ({A: ["1"], B: ["2"], C: ["3"]}, {"1": "1", "2": "2"}, {"3"}),
    ],
)
def test_a_pin_is_the_pin_at_the_same_place(now, numbers, new):
    pairs, more = pin_changes([("U1", OLD, now)])
    assert pairs == {("U1", a): b and ("U1", b) for a, b in numbers.items()}
    assert more == {("U1", number) for number in new}


def test_a_common_pin_of_two_units_is_one_pin():
    units = [("U1", {A: ["1"], B: ["7"]}, {A: ["1"]}), ("U1", {C: ["7"]}, {C: ["7"]})]
    assert pin_changes(units) == ({("U1", "1"): ("U1", "1"), ("U1", "7"): ("U1", "7")}, set())


def test_a_pin_with_more_pads_keeps_the_numbers_that_stay():
    pairs, new = pin_changes([("U1", {A: ["1", "2", "3"]}, {A: ["2", "3", "4", "5"]})])
    assert pairs == {("U1", "1"): ("U1", "4"), ("U1", "2"): ("U1", "2"), ("U1", "3"): ("U1", "3")}
    assert new == {("U1", "5")}


KEPT = {("U1", "1"): ("U1", "1"), ("U1", "2"): ("U1", "2")}


@pytest.mark.parametrize(
    ("after", "numbers", "new", "problem"),
    [
        (("U1.1 R1.1", "U1.2 R1.2"), KEPT, set(), ""),
        (("U1.2 R1.1", "U1.1 R1.2"), KEPT, set(), "R1.1, U1.2"),
        (("U1.9 R1.1", "U1.2 R1.2"), KEPT | {("U1", "1"): ("U1", "9")}, set(), ""),
        (("R1.1", "U1.2 R1.2"), KEPT | {("U1", "1"): None}, set(), ""),
        (("U1.1 U1.3 R1.1", "U1.2 R1.2"), KEPT, {("U1", "3")}, ""),
        (("U1.1 U1.3 R1.1 U1.2 R1.2",), KEPT, {("U1", "3")}, "R1.1, R1.2, U1.1, U1.2"),
        (("R1.1", "U1.2 R1.2"), KEPT | {("U1", "1"): ("U1", "9")}, set(), ""),
        (("U1.1", "R1.1", "U1.2 R1.2"), KEPT, set(), "R1.1"),
    ],
)
def test_the_connections_of_the_pins_at_their_old_places(after, numbers, new, problem):
    before = nets("U1.1 R1.1", "U1.2 R1.2")
    assert wrong_groups(before, nets(*after), numbers, new) == problem
