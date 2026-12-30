"""Tests of an other library symbol for a component (utils/symbol_replacement.py)."""

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils import symbol_replacement as module
from kicad_workbench.utils.schematic_reader import Net, Netlist, Pin
from kicad_workbench.utils.symbol_placement import GRID, PlacedPin
from kicad_workbench.utils.symbol_replacement import (
    Shape,
    Surroundings,
    find_place,
    pair_pins,
    wrong_connections,
)

G = GRID


def pins(**names):
    """Pins by their number (n1="IN"), all at one place."""
    return {
        key[1:]: PlacedPin(key[1:], name, "passive", (0, 0), "left") for key, name in names.items()
    }


def at(number, x, y, side):
    return PlacedPin(number, f"N{number}", "passive", (x * G, y * G), side)


REGULATOR = pins(n1="VI", n2="GND", n3="VO")


def test_pins_with_the_same_name_belong_together():
    new = pins(n1="GND", n2="VO", n3="vi")
    assert pair_pins(REGULATOR, new, {}, {"1", "2", "3"}) == {"1": "3", "2": "1", "3": "2"}


def test_pins_with_no_name_belong_together_by_their_number():
    assert pair_pins(pins(n1="~", n2=""), pins(n1="", n2="~"), {}, {"1", "2"}) == {
        "1": "1",
        "2": "2",
    }


def test_two_pins_with_one_name_need_the_same_number():
    old, new = pins(n1="GND", n2="GND"), pins(n1="GND", n5="GND")
    with pytest.raises(InputError, match="these pins: 2"):
        pair_pins(old, new, {}, {"1", "2"})


def test_a_similar_name_is_no_guess_and_the_error_gives_the_pins():
    new = pins(n1="VIN", n2="OUT", n3="GND")
    with pytest.raises(InputError) as error:
        pair_pins(REGULATOR, new, {}, {"1", "2", "3"})
    assert "these pins: 1, 3" in str(error.value)
    assert "Old pins in use: 1 = VI, 2 = GND, 3 = VO" in str(error.value)
    assert "New pins: 1 = VIN, 2 = OUT, 3 = GND" in str(error.value)
    assert "each number has the same function" not in str(error.value)  # 3 is GND already.
    given = {"1": "1", "3": "2"}
    assert pair_pins(REGULATOR, new, given, {"1", "2", "3"}) == {"1": "1", "2": "3", "3": "2"}


def test_the_error_offers_equal_numbers():
    new = pins(n1="VIN", n2="GND", n3="OUT")
    with pytest.raises(
        InputError, match='each number has the same function .*{"1": "1", "3": "3"}'
    ):
        pair_pins(REGULATOR, new, {}, {"1", "2", "3"})


def test_a_pin_that_is_not_in_use_needs_no_partner():
    assert pair_pins(REGULATOR, pins(n1="VI"), {}, {"1"}) == {"1": "1"}


@pytest.mark.parametrize(
    ("given", "text"),
    [
        ({"9": "1"}, "old symbol has no pin 9"),
        ({"1": "9"}, "new symbol has no pin 9"),
        ({"1": "2", "3": "2"}, "the same new pin"),
    ],
)
def test_wrong_pins_are_refused(given, text):
    with pytest.raises(InputError, match=text):
        pair_pins(REGULATOR, REGULATOR, given, set())


# The old part: pin 1 at (0, 0) on the left, pin 2 at (12, 0) on the right, with a wire at each one.
OLD = {"1": at("1", 0, 0, "left"), "2": at("2", 12, 0, "right")}
WIRES = [((-6 * G, 0), (0, 0)), ((12 * G, 0), (18 * G, 0))]
PAIRS = {"1": "1", "2": "2"}


def shape(width):
    """A symbol with a pin on each side."""
    return Shape(
        None,
        {"1": at("1", 0, 0, "left"), "2": at("2", width, 0, "right")},
        (2 * G, -2 * G, (width - 2) * G, 2 * G),
    )


def ends(fit):
    x, y = fit.position
    return {n: (p.place[0] + x, p.place[1] + y) for n, p in fit.shape.pins.items()}


def test_a_symbol_of_the_same_size_needs_no_wire():
    fit = find_place(OLD, [shape(12)], PAIRS, Surroundings(WIRES, set(), []))
    assert (fit.position, fit.new, fit.shorter) == ((0, 0), [], {})


def test_a_smaller_symbol_gets_a_short_wire():
    fit = find_place(OLD, [shape(8)], PAIRS, Surroundings(WIRES, set(), []))
    places = ends(fit)
    assert places["1"][1] == places["2"][1] == 0 and fit.new and not fit.shorter
    for start, end in fit.new:
        assert {start, end} in ({(0, 0), places["1"]}, {(12 * G, 0), places["2"]})


def test_a_larger_symbol_makes_the_old_wires_shorter():
    fit = find_place(OLD, [shape(16)], PAIRS, Surroundings(WIRES, set(), []))
    places = ends(fit)
    assert not fit.new and fit.shorter
    assert all(
        set(line) in ({WIRES[0][0], places["1"]}, {places["2"], WIRES[1][1]})
        for line in fit.shorter.values()
    )


def test_a_shorter_wire_does_not_end_on_a_wire_that_crosses_it():
    crossing = ((14 * G, -9 * G), (14 * G, 9 * G))
    goal = (14 * G, 0)
    assert module._shorter((12 * G, 0), goal, WIRES, set()) is not None
    assert module._shorter((12 * G, 0), goal, [*WIRES, crossing], set()) is None


def test_a_wire_with_a_branch_or_a_pin_in_the_lost_part_stays():
    branch = ((13 * G, 0), (13 * G, 9 * G))
    goal = (15 * G, 0)
    assert module._shorter((12 * G, 0), goal, [*WIRES, branch], set()) is None
    assert module._shorter((12 * G, 0), goal, WIRES, {(13 * G, 0)}) is None


def test_a_new_pin_touches_no_other_item():
    around = Surroundings(WIRES, {(4 * G, y * G) for y in range(-9, 10)}, [])
    fit = find_place(OLD, [shape(8)], PAIRS, around)
    assert not set(ends(fit).values()) & around.places
    assert not any(module.is_on(p, *line) for p in around.places for line in fit.new)


def test_there_is_no_place_when_all_is_full():
    full = {(x * G, y * G) for x in range(-30, 40) for y in range(-30, 30)}
    assert find_place(OLD, [shape(8)], PAIRS, Surroundings(WIRES, full, [])) is None


def netlist(*nets):
    return Netlist(
        nets=[
            Net(name, "", [Pin(*pin.split("."), "", "passive") for pin in names.split()])
            for name, names in nets
        ],
    )


NEW = pins(n1="GND", n2="VO", n3="VI", n4="EN")
MOVED = {"1": "3", "2": "1", "3": "2"}
BEFORE = netlist(("IN", "J1.1 U1.1"), ("GND", "J1.2 U1.2"), ("OUT", "J2.1 U1.3"))


def test_the_new_pins_have_the_nets_of_the_old_pins():
    after = netlist(("IN", "J1.1 U1.3"), ("GND", "J1.2 U1.1"), ("OUT", "J2.1 U1.2"), ("", "U1.4"))
    assert wrong_connections("U1", MOVED, REGULATOR, NEW, BEFORE, after) == ""


def test_a_pin_on_a_wrong_net_is_found():
    after = netlist(("IN", "J1.1 U1.1"), ("GND", "J1.2 U1.3"), ("OUT", "J2.1 U1.2"))
    assert "would change at" in wrong_connections("U1", MOVED, REGULATOR, NEW, BEFORE, after)


def test_a_new_pin_on_a_net_is_found():
    after = netlist(("IN", "J1.1 U1.3 U1.4"), ("GND", "J1.2 U1.1"), ("OUT", "J2.1 U1.2"))
    assert "U1.4 would connect" in wrong_connections("U1", MOVED, REGULATOR, NEW, BEFORE, after)
