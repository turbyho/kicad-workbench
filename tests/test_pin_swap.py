"""Tests of the swap of two pins (utils/pin_swap.py) and of its tool."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from kipy.proto.common.types import base_types_pb2 as base
from kipy.proto.schematic import schematic_types_pb2 as types
from kipy.schematic_types import (
    BusEntry,
    DirectiveLabel,
    LocalLabel,
    NoConnectMarker,
    SchematicLine,
    SchematicSymbolInstance,
)

from kicad_workbench.errors import InputError
from kicad_workbench.tools import schematic_edit as tools
from kicad_workbench.utils import pin_swap, sheet_items
from kicad_workbench.utils.component_edit import Placed
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.schematic_reader import Net, Netlist, Pin
from kicad_workbench.utils.session import OpenDocument, Source

RIGHT, UP, LEFT, DOWN = (
    types.SLSS_RIGHT,
    types.SLSS_UP,
    types.SLSS_LEFT,
    types.SLSS_BOTTOM,
)


def label(text, x, y, spin=RIGHT, kind=LocalLabel):
    item = kind()
    item.proto.text.text = text
    item.proto.spin_style = spin
    for place in (item.proto.position, item.proto.text.position):
        place.x_nm, place.y_nm = x, y
    return item


def wire(*ends, kind=types.SLT_WIRE):
    line = SchematicLine()
    line.proto.type = kind
    (line.proto.start.x_nm, line.proto.start.y_nm), (line.proto.end.x_nm, line.proto.end.y_nm) = (
        ends
    )
    return line


def flag(x, y):
    item = NoConnectMarker()
    item.proto.position.x_nm, item.proto.position.y_nm = x, y
    return item


def entry(x, y):
    """A bus entry from the end of a wire to a bus that is 10 more to the left."""
    item = BusEntry()
    item.proto.position.x_nm, item.proto.position.y_nm = x, y
    item.proto.size.x_nm, item.proto.size.y_nm = -10, 10
    return item


def symbol(reference, pins, symbol_id="", unit=1):
    """A symbol at (0, 0). A pin: its place, its direction to the symbol, its type, and its unit
    (0 or nothing: a pin of all units)."""
    item = SchematicSymbolInstance()
    item.proto.id.value = symbol_id or reference
    item.proto.unit.unit = unit
    item.reference = reference
    for number, (place, side, kind, *of_unit) in pins.items():
        pin = types.SchematicPin(number=number, name=f"N{number}", orientation=side)
        pin.electrical_type = kind
        pin.position.x_nm, pin.position.y_nm = place
        child = item.proto.definition.items.add()
        child.item.Pack(pin)
        child.unit.unit = of_unit[0] if of_unit else 0
    return item


def sheet_of(name):
    proto = SimpleNamespace(path=[SimpleNamespace(value=name)])
    return SimpleNamespace(path=SimpleNamespace(proto=proto))


INPUT = base.EPT_INPUT
IC = {
    "1": ((0, 0), types.SPO_RIGHT, INPUT),
    "2": ((0, 100), types.SPO_RIGHT, INPUT),
    "3": ((500, 300), types.SPO_DOWN, INPUT),
    "4": ((0, 200), types.SPO_RIGHT, base.EPT_NO_CONNECT),
}


class FakeSchematic:
    """One or more sheets. The netlists are the answers of KiCad, one after the other."""

    def __init__(self):
        self.sheets = {"top": sheet_of("top")}
        self.symbols = {"top": [symbol("U1", IC)]}
        self.lines, self.labels, self.flags, self.entries = [], [], [], []
        self.updates, self.steps = [], []
        self.saves = 0

    def iter_sheets(self):
        return iter(self.sheets.values())

    def get_symbols(self, sheet_path):
        return self.symbols[sheet_items.path_of(sheet_path)[0]]

    def get_lines(self, sheet_path):
        return self.lines

    def get_labels(self, sheet_path):
        return self.labels

    def get_no_connects(self, sheet_path):
        return self.flags

    def get_sheet_symbols(self, sheet_path):
        return []

    def get_bus_entries(self, sheet_path):
        return self.entries

    def for_sheet(self, sheet):
        return SimpleNamespace(update_items=self.updates.append)

    def begin_commit(self):
        return "token"

    def push_commit(self, token, title):
        self.steps.append(title)

    def save(self):
        self.saves += 1


def netlist(**nets):
    """The nets by their name: "U1.1 R1.2"."""
    return Netlist(
        nets=[
            Net(name, "", [Pin(*pin.split("."), "", "") for pin in pins.split()])
            for name, pins in nets.items()
        ]
    )


@pytest.fixture
def schematic(monkeypatch):
    found = FakeSchematic()
    found.netlists = [
        netlist(A="U1.1 R1.1", B="U1.2 R2.1", C="U1.3"),
        netlist(A="U1.2 R1.1", B="U1.1 R2.1", C="U1.3"),
    ]
    monkeypatch.setattr(pin_swap, "read_netlist", lambda schematic: schematic.netlists.pop(0))
    return found


def place(item):
    return item.position.x, item.position.y


def test_two_labels_change_their_places_and_the_wires_stay(schematic):
    first, second = label("A", -50, 0, LEFT), label("B", 0, 100, RIGHT)
    line = wire((0, 0), (-50, 0))
    schematic.labels, schematic.lines = [first, second], [line]
    done = pin_swap.swap_pins(schematic, "U1", ("1", "2"))
    assert (place(first), first.proto.spin_style) == ((0, 100), RIGHT)
    assert (place(second), second.proto.spin_style) == ((-50, 0), LEFT)
    assert (second.proto.text.position.x_nm, second.proto.text.position.y_nm) == (-50, 0)
    assert (line.proto.end.x_nm, line.proto.end.y_nm) == (-50, 0)
    assert (done.nets, done.new_nets) == (("A", "B"), ("B", "A"))
    assert [pin.type for pin in done.pins] == ["input", "input"]
    assert schematic.steps == ["Swap U1.1 and U1.2"]


def test_a_label_with_its_wire_turns_to_the_side_of_the_other_pin(schematic):
    schematic.netlists = [
        netlist(A="U1.1 R1.1", N="U1.3"),
        netlist(A="U1.3 R1.1", N="U1.1"),
    ]
    text, line, cross = label("A", -50, 0, LEFT), wire((0, 0), (-50, 0)), flag(500, 300)
    schematic.labels, schematic.lines, schematic.flags = [text], [line], [cross]
    pin_swap.swap_pins(schematic, "U1", ("1", "3"))
    # Pin 3 goes to the symbol downwards: its wire goes upwards.
    assert (place(text), text.proto.spin_style) == ((500, 250), UP)
    assert (line.proto.end.x_nm, line.proto.end.y_nm) == (500, 250)
    assert place(cross) == (0, 0)


@pytest.mark.parametrize("turns", range(4))
def test_a_turn_and_the_turn_back_give_the_first_place(turns):
    assert pin_swap._turned(pin_swap._turned((3, 5), turns), -turns % 4) == (3, 5)


@pytest.mark.parametrize(
    ("items", "pins", "message"),
    [
        ({}, ("1", "9"), "no pin with the number '9'"),
        ({}, ("1", "4"), "has the type 'no connect'"),
        ({}, ("1", "2"), "have no net to swap"),
        ({"lines": [wire((0, 0), (0, 100))]}, ("1", "2"), r"U1.1 is connected to U1.2"),
        ({"lines": [wire((0, 0), (-50, 0))]}, ("1", "2"), "has a wire with no label"),
        (
            {
                "lines": [wire((0, 0), (-50, 0))],
                "labels": [label("A", 0, 0), label("B", -50, 0)],
            },
            ("1", "2"),
            r"more than one label \(A, B\)",
        ),
        (
            {"labels": [label("A", 0, 0), label("", 0, 0, kind=DirectiveLabel)]},
            ("1", "2"),
            "a directive label",
        ),
        (
            # The wire of pin 1 has no place at pin 2: an other wire is there.
            {
                "labels": [label("A", -50, 0)],
                "lines": [wire((0, 0), (-50, 0)), wire((-30, 100), (-30, 170))],
            },
            ("1", "2"),
            "At U1.2 is no free place for the wire and the label A",
        ),
    ],
)
def test_a_pin_that_the_tool_cannot_swap_is_refused(schematic, items, pins, message):
    schematic.netlists[0] = netlist(A="U1.1 R1.1", N="U1.2")
    for name, value in items.items():
        setattr(schematic, name, value)
    with pytest.raises(InputError, match=message) as error:
        pin_swap.swap_pins(schematic, "U1", pins)
    assert "Nothing changed" in str(error.value)
    assert not schematic.updates and not schematic.steps


def test_a_wire_that_only_crosses_is_not_connected(schematic):
    schematic.labels = [label("A", -50, 0), label("B", 0, 100)]
    schematic.lines = [wire((0, 0), (-50, 0)), wire((-20, -40), (-20, 40))]
    pin_swap.swap_pins(schematic, "U1", ("1", "2"))
    assert len(schematic.updates[0]) == 3


def with_buses(schematic, *buses):
    """The pins 1 and 2 have a label and a wire to a bus entry."""
    schematic.labels = [label("A", -20, 0), label("B", -20, 100)]
    schematic.lines = [wire((0, 0), (-50, 0)), wire((0, 100), (-50, 100)), *buses]
    schematic.entries = [entry(-50, 0), entry(-50, 100)]
    for number, line in enumerate(schematic.lines):
        line.proto.id.value = str(number)


def test_the_labels_of_two_wires_to_one_bus_change_their_places(schematic):
    # The bus has two lines.
    buses = (
        wire((-60, 0), (-60, 60), kind=types.SLT_BUS),
        wire((-60, 60), (-60, 200), kind=types.SLT_BUS),
    )
    with_buses(schematic, *buses)
    pin_swap.swap_pins(schematic, "U1", ("1", "2"))
    assert [place(item) for item in schematic.labels] == [(-20, 100), (-20, 0)]


def test_two_wires_to_two_buses_are_refused(schematic):
    buses = (
        wire((-60, 0), (-60, 60), kind=types.SLT_BUS),
        wire((-60, 100), (-60, 200), kind=types.SLT_BUS),
    )
    with_buses(schematic, *buses)
    with pytest.raises(InputError, match="do not go to the same bus"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))
    assert not schematic.steps


def test_a_free_pin_cannot_get_a_wire_of_a_bus(schematic):
    with_buses(schematic, wire((-60, 0), (-60, 60), kind=types.SLT_BUS))
    schematic.labels.pop()
    del schematic.lines[1]
    schematic.entries.pop()
    with pytest.raises(InputError, match="do not go to the same bus"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))


def test_a_hidden_power_pin_is_refused(schematic):
    schematic.netlists[0] = netlist(A="U1.1 R1.1", VCC="U1.2 C1.1")
    schematic.labels = [label("A", 0, 0)]
    with pytest.raises(InputError, match=r"U1.2 is on the net VCC with no label"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))
    assert not schematic.steps


def test_two_pins_on_one_net_are_refused(schematic):
    schematic.netlists[0] = netlist(A="U1.1 U1.2")
    schematic.labels = [label("A", 0, 0), label("A", 0, 100)]
    with pytest.raises(InputError, match="The two pins are on the net A"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))


def test_a_pin_that_is_not_in_the_netlist_is_refused(schematic):
    schematic.netlists[0] = netlist(A="U1.1")
    schematic.labels = [label("A", 0, 0)]
    with pytest.raises(InputError, match=r"U1.2 is not in the netlist"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))


def test_a_sheet_file_that_the_design_uses_two_times_is_refused(schematic):
    schematic.sheets["second"] = sheet_of("second")
    schematic.symbols["second"] = [symbol("U2", IC, symbol_id="U1")]
    with pytest.raises(InputError, match="U1 and U2 are one symbol"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))


def test_the_pins_of_the_other_units_do_not_count(schematic):
    pins = {
        "1": ((0, 0), types.SPO_RIGHT, INPUT, 1),
        "2": ((0, 100), types.SPO_RIGHT, INPUT, 1),
        "5": ((0, 0), types.SPO_RIGHT, INPUT, 2),
    }
    schematic.symbols["top"] = [symbol("U1", pins), symbol("U1", pins, "other", unit=2)]
    placed = [Placed(schematic.sheets["top"], item) for item in schematic.symbols["top"]]
    assert pin_swap._find_pin(placed, "U1", "1").place == (0, 0)
    assert pin_swap._find_pin(placed, "U1", "5").name == "N5"


def test_two_units_on_two_sheets_are_refused(schematic):
    schematic.sheets["second"] = sheet_of("second")
    schematic.symbols["second"] = [symbol("U1", {"7": IC["1"]}, symbol_id="unit B")]
    with pytest.raises(InputError, match="are on two sheets"):
        pin_swap.swap_pins(schematic, "U1", ("1", "7"))


def test_a_swap_that_changes_an_other_pin_goes_back(schematic):
    schematic.netlists[1] = netlist(A="U1.2 R1.1 R9.1", B="U1.1 R2.1", C="U1.3")
    schematic.labels = [label("A", 0, 0), label("B", 0, 100)]
    with pytest.raises(InputError, match=r"also changes the connection of R1.1, R9.1, U1.2"):
        pin_swap.swap_pins(schematic, "U1", ("1", "2"))
    assert [place(item) for item in schematic.updates[-1]] == [(0, 0), (0, 100)]
    assert schematic.steps == ["Swap U1.1 and U1.2", "Bring back the pins"]


@pytest.mark.parametrize(
    ("in_window", "state"),
    [(False, "changed and saved: "), (True, "The change is not saved: tell the user to save")],
)
async def test_the_answer_of_the_tool(schematic, monkeypatch, tmp_path, in_window, state):
    @contextmanager
    def edit_schematic(project):
        yield OpenDocument(schematic, Source(in_window))

    monkeypatch.setattr(tools, "edit_schematic", edit_schematic)
    monkeypatch.setattr(tools, "find_project", lambda path: Project(tmp_path, "demo"))
    schematic.labels = [label("A", 0, 0), label("B", 0, 100)]
    text = await tools.swap_pins(str(tmp_path), "U1", "1", "2")
    assert "✅" in text and state in text
    assert "| U1.1 | N1 | input | A | B |" in text and "| U1.2 | N2 | input | B | A |" in text
    assert schematic.saves == (not in_window)
